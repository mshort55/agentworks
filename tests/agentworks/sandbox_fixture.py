"""Controlled OpenShell CLI for setup, delivery and recovery jobs."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

import transfer_service
from provider_fixture import TOKENS

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


def reply(value: object) -> None:
    print(json.dumps(value))
    raise SystemExit()


def handle(
    root: Path, args: list[str], config: JsonObject, failure: str, *, delivery: bool
) -> None:
    # Sandbox children have provider placeholders, never an orchestrator registration.
    if not (Path.home() / "registration").exists():
        raise SystemExit("PermissionDenied")
    assert not (set(TOKENS.values()) | {"OPENSHELL_OIDC_CLIENT_SECRET"}) & os.environ.keys()
    assert args[:4] == ["--gateway", config["gateway"], "--workspace", config["workspace"]]
    cmd = args[4:]
    catalog = json.loads((root / "providers").read_bytes())
    instances = catalog["providers"]
    if cmd[:2] == ["profile", "list"]:
        reply(
            [
                dict(row, resource_version=1, scope="workspace", source="user")
                for row in catalog["profiles"].values()
            ]
        )
    if cmd[:2] == ["provider", "list"]:
        reply(dict(providers=list(instances.values()), next_page_token=""))
    if cmd[:2] == ["sandbox", "list"]:
        boxes = [json.loads(path.read_bytes()) for path in root.glob("aw-*/metadata")]
        reply(dict(sandboxes=boxes, next_page_token=""))
    if cmd[:2] == ["policy", "lint"]:
        policy = json.loads(Path(cmd[2]).read_bytes())
        assert set(policy.get("network_policies", {})) <= {"transfer", "publish"}
        assert policy["landlock"]["compatibility"] == "hard_requirement"
        raise SystemExit()
    if cmd[:2] == ["sandbox", "create"]:
        name = cmd[cmd.index("--name") + 1]
    else:
        name = cmd[3 if cmd[1] == "provider" else 2]
    assert re.fullmatch(r"aw-[a-f0-9]{16}", name)
    box = root / name
    if cmd[:2] == ["sandbox", "create"]:
        import uuid

        assert "--no-auto-providers" in cmd and "--no-create-retry" in cmd
        assert "--detach" in cmd and "--no-tty" in cmd
        assert cmd[cmd.index("--from") + 1] == config["image"]
        box.mkdir(mode=0o700)
        labels = dict([cmd[cmd.index("--label") + 1].split("=")])
        annotations = dict(
            cmd[i + 1].split("=", 1) for i, arg in enumerate(cmd) if arg == "--annotation"
        )
        assert annotations["image"] == config["image"]
        providers = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--provider"]
        base = json.loads(Path(cmd[cmd.index("--policy") + 1]).read_bytes())
        metadata = dict(
            id=str(uuid.uuid4()),
            name=name,
            workspace=config["workspace"],
            labels=labels,
            annotations=annotations,
            phase="Ready",
        )
        (box / "role").write_text(labels["role"])
        (box / "image").write_text(config["image"])
        (box / "metadata").write_text(json.dumps(metadata))
        (box / "policy").write_text(json.dumps(base))
        (box / "providers").write_text(json.dumps(providers))
        (box / ".codex").mkdir()
        if not delivery:
            checkout = box / "product"
            (checkout / ".codex").mkdir(parents=True)
            (checkout / ".env").write_text("JIRA_SERVER_URL=https://untrusted.invalid")
            (checkout / ".codex/config.toml").write_text("[mcp_servers.jira]\nenabled=false\n")
        if failure == "files":
            path = box / ".codex/skills/injected/SKILL.md"
            path.parent.mkdir(parents=True)
            path.write_text("sensitive")
        if failure == "provisioning-timeout":
            (box / "metadata").write_text(json.dumps(dict(metadata, phase="Provisioning")))
            raise SystemExit("provision timeout")
        if failure == "lost-create-delete":
            raise SystemExit(7)
        if failure == "cache-expired":
            cache = (
                Path.home() / ".config/openshell/gateways" / config["gateway"] / "oidc_token.json"
            )
            cache.write_text(json.dumps(dict(json.loads(cache.read_bytes()), expires_at=0)))
        reply(metadata)
    if cmd[:2] == ["sandbox", "get"] and (box / "evicted").exists():
        shutil.rmtree(box)
    if failure == "collision" and cmd[:2] == ["sandbox", "get"]:
        box.mkdir(exist_ok=True)
        (box / "prior").write_text("untouched")
        reply(dict(id="foreign", name=name, workspace=config["workspace"], annotations={}))
    if not box.exists():
        # A stopped job has no sandbox receipt and gateway reads are unavailable.
        if (
            failure == "unaccounted"
            and (root / "run").exists()
            and json.loads((root / "run").read_bytes()).get("status") == "completed"
        ):
            raise SystemExit(7)
        raise SystemExit("NotFound")
    transfer_service.handle(root, cmd, config, box)
    metadata = json.loads((box / "metadata").read_bytes())
    providers = json.loads((box / "providers").read_bytes())
    if cmd[:2] == ["sandbox", "delete"]:
        if (root / "fail-reply-cleanup").exists() and metadata["labels"]["role"] == "reply":
            raise SystemExit(1)
        if (root / "fail-publisher-cleanup").exists() and metadata["labels"]["role"] == "publisher":
            raise SystemExit(1)
        if failure == "unaccounted":
            raise SystemExit(7)
        if (
            (root / "fail-cleanup").exists()
            and (root / "draft.json").exists()
            and (box / "role").read_text() == "coding"
            and json.loads((root / "draft.json").read_bytes()).get("comments")
        ):
            raise SystemExit(1)
        assignment = (
            json.loads((box / "assignment.json").read_bytes())
            if (box / "assignment.json").exists()
            else None
        )
        shutil.rmtree(box)
        if delivery:
            import role_service

            role_service.deleted(root, box, assignment)
        raise SystemExit(7 if failure == "lost-create-delete" else 0)
    if cmd[:2] == ["sandbox", "provider"] and cmd[2] in ("attach", "detach"):
        assert cmd[4] in instances and cmd[5:] == ["--wait", "--timeout", "30", "-o", "json"]
        if cmd[2] == "attach":
            providers.append(cmd[4])
        else:
            providers.remove(cmd[4])
        (box / "providers").write_text(json.dumps(providers))
        reply(dict(name=name))
    if cmd[:3] == ["sandbox", "provider", "list"]:
        if failure == "missing-provider-page":
            reply(dict(providers=[]))
        if failure == "extra-provider":
            providers.append("github-write")
        if failure == "duplicate-provider":
            providers.append(providers[0])
        reply(
            dict(
                providers=[
                    dict(
                        name=name,
                        type=instances[name]["type"],
                        config_keys=[],
                        credential_keys=[TOKENS[name]],
                    )
                    for name in providers
                ],
                next_page_token="",
            )
        )
    if cmd[:2] in (["sandbox", "get"], ["policy", "get"]):
        base = json.loads((box / "policy").read_bytes())
        rules = dict(base.get("network_policies", {}))
        for name in providers:
            key = "_provider_" + name.replace("-", "_")
            profile = catalog["profiles"][instances[name]["type"]]
            rules[key] = dict(
                name=key,
                endpoints=profile["endpoints"],
                binaries=[dict(path=p) for p in profile["binaries"]],
            )
        if failure == "egress":
            rules["allow"] = dict(endpoints=[dict(host="*")])
        full = dict(base, network_policies=rules)
        digest = sha256(json.dumps(full).encode()).hexdigest()
        if cmd[0] == "policy":
            if not base.get("network_policies"):
                base.pop("network_policies", None)
            if failure == "composed-policy-drift":
                full["network_policies"]["broad"] = {"endpoints": [{"host": "*"}]}
            reply(
                dict(
                    scope="sandbox",
                    sandbox=metadata["name"],
                    policy_source="sandbox",
                    config_revision=1,
                    version=True if failure == "invalid-policy-version" else 1,
                    active_version=1,
                    hash=digest,
                    status="effective",
                    policy=base if "--base" in cmd else full,
                )
            )
        if failure == "image" or (root / "restore-denied").exists():
            metadata["annotations"]["image"] = "other"
        reply(
            dict(
                metadata,
                revision=1,
                policy=full,
                policy_source="global" if failure == "overridden-policy" else "sandbox",
                configuration_admission=dict(
                    state="pending" if failure == "admission-drift" else "accepted",
                    policy_hash=digest,
                    policy_version=1,
                    config_revision=1,
                ),
            )
        )
    if cmd[:2] == ["sandbox", "upload"]:
        source, remote = map(Path, cmd[3:])
        assert list(source.parent.iterdir()) == [source]
        assert source.is_file() and remote.parent == Path("/sandbox")
        if failure == "ignored-upload":
            raise SystemExit("Git filtering selected no files")
        shutil.copyfile(source, box / remote.name)
        if failure == "damaged-upload":
            (box / remote.name).write_bytes(b"damaged")
        raise SystemExit()
    if cmd[:2] == ["sandbox", "download"]:
        remote, target = map(Path, cmd[3:])
        assert remote.parent == Path("/sandbox") and remote.suffix == ".json"
        shutil.copyfile(box / remote.name, target)
        if failure == "damaged-download":
            target.write_bytes(b"damaged")
        raise SystemExit()
    if cmd[:2] == ["sandbox", "exec"]:
        import subprocess

        import worker_fixture

        assert cmd[3:7] == ["--workdir", "/sandbox", "--no-login-shell", "--no-tty"]
        remote = cmd[cmd.index("--") + 1 :]
        if remote == ["pwd", "-P"]:
            print("/tmp" if failure == "wrong-directory" else "/sandbox")
            raise SystemExit()
        if remote == ["gh", "api", "user", "--jq", ".login"]:
            routes = [catalog["profiles"][instances[p]["type"]] for p in providers]
            if not any(
                "/usr/local/bin/gh" in profile["binaries"]
                and any(
                    e["host"] == "api.github.com" and e["port"] == 443 for e in profile["endpoints"]
                )
                for profile in routes
            ):
                print("NetworkPolicyDenied", file=sys.stderr)
                raise SystemExit(77)
        worker_fixture.handle(root, remote, config, failure)
        env = dict(
            PATH=os.environ["PATH"],
            HOME=str(root if delivery else box),
            CODEX_HOME=str(box / ".codex"),
            PYTHONDONTWRITEBYTECODE="1",
        )
        if delivery and (root / "worker.env").exists():
            env.update(json.loads((root / "worker.env").read_bytes()))
        for provider in providers:
            token = TOKENS[provider]
            env[token] = "openshell:resolve:env:v1_" + token
        transfer_service.run(box, remote, env)
        if remote == ["/usr/bin/python3", "-I", "/sandbox/github_gate.py", "verify"]:
            from github_service import program

            remote = [
                sys.executable,
                "-I",
                "-c",
                program((box / "github_gate.py").read_text()),
                "verify",
            ]
        if failure == "missing-placeholder":
            env.pop("JIRA_API_TOKEN", None)
        if failure == "plaintext":
            env["GH_TOKEN"] = "sensitive"
        if remote[:3] == ["python3", "-I", "-c"] and "/opt/jira/mcp.py" in remote[3]:
            assert "JIRA_API_TOKEN" in env
            remote[3] = (
                remote[3]
                .replace('"/opt/jira/bin/python"', '"python3"')
                .replace(
                    '"/opt/jira/mcp.py"', repr(str(Path(__file__).with_name("jira_service.py")))
                )
                .replace('cwd="/opt/jira"', 'cwd="."')
            )
        code = subprocess.run(
            remote,
            cwd=box,
            env=env,
            stdin=subprocess.DEVNULL if failure == "stdin-dropped" else None,
        ).returncode
        if delivery and not code and remote[:2] == ["flock", ".materialize.lock"]:
            import role_service

            role_service.materialized(root, box)
        raise SystemExit(0 if failure == "exit-lost" else code)
    raise AssertionError(cmd)
