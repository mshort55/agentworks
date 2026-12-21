"""Disposable OpenShell workspace. All token values are synthetic."""

import json
import os
from hashlib import sha256
from pathlib import Path
from typing import TypedDict

BINARIES = {
    "jira": "/opt/jira/bin/python",
    "github": "/usr/local/bin/gh",
    "openai": "/usr/bin/codex",
}
TOKENS = {
    "github-read": "GH_TOKEN",
    "github-write": "GH_TOKEN",
    "jira-read": "JIRA_API_TOKEN",
    "jira-write": "JIRA_API_TOKEN",
    "openai": "OPENAI_API_KEY",
}


class Provider(TypedDict):
    type: str
    id: str
    name: str
    workspace: str
    labels: dict[str, str]
    resource_version: int
    credential_keys: list[str]


def register(home: Path, env: dict[str, str], installation: str) -> dict[str, dict[str, str | int]]:
    profiles: dict[str, dict[str, object]] = {}
    for name, key in TOKENS.items():
        service = name.split("-")[0]
        profiles[service] = dict(
            id="aw-" + service,
            display_name=service,
            description="Test",
            category="other",
            inference_capable=False,
            binaries=[BINARIES[service]],
            endpoints=[
                dict(
                    host="api.github.com" if service == "github" else service + ".invalid",
                    port=443,
                    protocol="rest",
                    access="read-only",
                    enforcement="enforce",
                )
            ],
            credentials=[
                dict(
                    name="api_token",
                    description="Test",
                    required=True,
                    env_vars=[key],
                    auth_style="bearer",
                    header_name="authorization",
                    query_param="",
                )
            ],
        )
        env["AGENTWORKS_" + name.upper().replace("-", "_") + "_TOKEN"] = "sensitive-" + name
    path = home / "profiles.json"
    path.write_text(json.dumps(profiles))
    env.update(
        AGENTWORKS_PROVIDER_PROFILES=str(path),
        AGENTWORKS_PROVIDER_SHA256=sha256(path.read_bytes()).hexdigest(),
    )
    for profile in profiles.values():
        profile["annotations"] = {"agentworks": installation}
    instances = {
        name: provider(name, "agentworks", {"agentworks": installation}) for name in TOKENS
    }
    (home / "providers").write_text(
        json.dumps({"profiles": {p["id"]: p for p in profiles.values()}, "providers": instances})
    )
    return {
        name: dict(
            id="id-" + name,
            version=1,
            profile=instance["type"],
            profile_version=1,
            digest=sha256(
                json.dumps(profiles[name.split("-")[0]], sort_keys=True).encode()
            ).hexdigest(),
        )
        for name, instance in instances.items()
    }


def absent(home: Path) -> None:
    (home / "providers").write_text('{"providers": {}, "profiles": {}}')


def provider(name: str, workspace: str, labels: dict[str, str]) -> Provider:
    return Provider(
        type="aw-" + name.split("-")[0],
        id="id-" + name,
        name=name,
        workspace=workspace,
        labels=labels,
        resource_version=1,
        credential_keys=[TOKENS.get(name, "OTHER")],
    )


def handle(root: Path, config: dict[str, str], cmd: list[str], failure: str) -> None:
    file = root / "providers"
    data = json.loads(file.read_bytes())
    if os.environ["OPENSHELL_OIDC_CLIENT_SECRET"] == "sensitive-worker":
        assert cmd[:2] in (["profile", "update"], ["provider", "update"])
        assert cmd[2] in data[cmd[0] + "s"]
        raise SystemExit("PermissionDenied")
    if failure in ("lost-import", "lost-provider") and (root / failure).exists():
        raise SystemExit("readback unavailable")
    profiles, instances = data["profiles"], data["providers"]
    assert not any(
        name.startswith("AGENTWORKS_") and name.endswith("_TOKEN") for name in os.environ
    )
    supplied = set(TOKENS.values()) & os.environ.keys()
    if cmd[:2] == ["provider", "create"]:
        name = cmd[cmd.index("--name") + 1]
        key = TOKENS[name]
        assert supplied == {key} and os.getenv(key) == "sensitive-" + name
        assert name not in instances and cmd[cmd.index("--credential") + 1] == key
        label, value = cmd[cmd.index("--label") + 1].split("=")
        labels = {label: value}
        item = provider(name, config["workspace"], labels)
        assert cmd[cmd.index("--type") + 1] == item["type"] and item["type"] in profiles
        instances[name] = item
        if failure == "drift-during-create":
            profiles[item["type"]]["description"] = "unexpected change"
    else:
        assert not supplied
        if cmd[:2] in (["profile", "lint"], ["profile", "import"]):
            assert cmd[2] == "-f"
            profile = json.loads(Path(cmd[3]).read_bytes())
            if cmd[1] == "lint":
                if failure == "bad-lint" and profile["id"] == "aw-jira":
                    raise SystemExit("sensitive lint error")
                return
            assert profile["id"] not in profiles
            profiles[profile["id"]] = profile
        elif cmd == ["profile", "list", "--type", "provider", "-o", "json"]:
            if failure == "changed-profile":
                profiles["aw-jira"]["description"] = "sensitive"
            print(
                json.dumps(
                    [
                        dict(p, resource_version=1, scope="workspace", source="user")
                        for p in profiles.values()
                    ]
                )
            )
            return
        elif cmd[:2] == ["provider", "list"]:
            rows = list(instances.values())
            if failure == "changed-credential":
                rows[0]["resource_version"] = 2
            if failure == "wrong-key":
                rows[0]["credential_keys"] = ["OTHER"]
            if failure == "invalid-version":
                rows[0]["resource_version"] = True
            if failure == "changed-provider":
                rows[0]["id"] = "replacement"
            if failure == "wrong-owner":
                rows[0]["labels"] = {"agentworks": "different"}
            if failure == "unrelated-provider" and "--page-token" in cmd:
                rows = [provider("other", config["workspace"], {})]
            elif failure == "unrelated-provider":
                print(json.dumps(dict(providers=rows, next_page_token="more")))
                return
            print(json.dumps(dict(providers=rows, next_page_token="")))
            return
        else:
            raise AssertionError(cmd)
    file.write_text(json.dumps(data))
    if failure == ("lost-import" if cmd[0] == "profile" else "lost-provider"):
        (root / failure).touch()
        raise SystemExit("sensitive lost receipt")
