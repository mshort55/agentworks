"""Simulated managed gateway, with separate administrator and worker registrations."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


def reply(data: object) -> None:
    print(json.dumps(data))
    sys.exit()


def handle(root: Path, home: Path, args: list[str], config: JsonObject, failure: str) -> None:
    assert home != root and os.getenv("XDG_CONFIG_HOME") == str(home / ".config")
    assert "AGENTWORKS_WORKER_CLIENT_SECRET" not in os.environ
    if args[4:6] != ["provider", "create"]:
        assert "GH_TOKEN" not in os.environ
    if os.getenv("OPENSHELL_OIDC_CLIENT_SECRET") == (
        "sensitive-rotated" if failure == "rotated" else "sensitive-worker"
    ):
        if args[:2] == ["gateway", "add"]:
            assert args == [
                "gateway",
                "add",
                "--name",
                config["gateway"],
                "--oidc-issuer",
                "https://identity.example.test",
                "--oidc-client-id",
                "worker",
                "--oidc-audience",
                "test-audience",
                "https://gateway.example.test",
            ]
            assert not (home / "registration").exists()
            (home / "registration").write_text("sensitive")
            sys.exit()
        assert (home / "registration").exists()
        if args[2:4] == ["workspace", "list"]:
            rows = (
                []
                if (root / "no-workspace").exists() and not (root / "member").exists()
                else [dict(name=config["workspace"], id="inside", status="Active")]
            )
            if failure == "other-access":
                rows.append(dict(name="third", id="more", status="Active"))
            reply(dict(workspaces=rows, next_page_token=""))
        assert args[:3] == ["--gateway", config["gateway"], "--workspace"]
        workspace, cmd = args[3], args[4:]
        if cmd == ["whoami", "-o", "json"]:
            if failure == "worker-expired":
                print("sensitive expired account", file=sys.stderr)
                sys.exit(1)
            if Path.cwd() != root:
                with (root / "worker-jobs").open("a") as out:
                    print(home, file=out)
            cache = home / ".config/openshell/gateways" / config["gateway"]
            cache.mkdir(parents=True, exist_ok=True)
            now = clock(root)
            (cache / "oidc_token.json").write_text(
                json.dumps(
                    dict(
                        client_credentials=True,
                        client_id="worker",
                        issuer="https://identity.example.test",
                        access_token="sensitive",
                        expires_at=int(now) + (-1 if failure == "expired-grant" else 300),
                    )
                )
            )
            roles = ["openshell-admin"] if failure == "worker-admin" else ["openshell-user"]
            if failure == "worker-extra":
                roles.append("another-role")
            reply(
                dict(
                    subject="sensitive"
                    if failure == "worker-unknown"
                    or (failure == "principal" and Path.cwd() != root)
                    else "ci-dev",
                    roles=roles,
                )
            )
        if cmd[:2] == ["sandbox", "list"]:
            if workspace == "other":
                if failure == "network":
                    sys.exit(7)
                if failure == "shared":
                    sys.exit()
                if failure in ("interceptor", "wrong-control", "tonic"):
                    control = "third" if failure == "wrong-control" else workspace
                    detail = f"not a member of workspace '{control}'; ask a platform admin to run: openshell workspace member add --workspace {control} --subject ci-dev --role user"
                    if failure == "interceptor":
                        detail = "gateway interceptor failed closed: deadline has elapsed"
                    print(
                        "Error:   × code: 'The caller does not have permission to execute the specified",
                        "  │ operation', message: " + json.dumps(detail),
                        sep="\n",
                        file=sys.stderr,
                    )
                    sys.exit(1)
                print(
                    {
                        "login-failed": "Unauthenticated",
                        "not-found": "NotFound",
                        "generic-denial": "permission denied",
                        "unavailable": "Unavailable",
                    }.get(failure, "PermissionDenied"),
                    file=sys.stderr,
                )
                sys.exit(1)
            assert workspace == config["workspace"]
            if failure == "lost-target":
                sys.exit(1)
            reply(dict(sandboxes=[], next_page_token=""))
        if cmd[:2] in (["provider", "update"], ["profile", "update"]):
            import provider_fixture

            provider_fixture.handle(root, config, cmd, failure)
            sys.exit()
        return
    assert os.environ["OPENSHELL_OIDC_CLIENT_SECRET"] == "sensitive-secret"
    assert args[:2] == ["--gateway", config["gateway"]]
    cmd = args[2:]
    fresh, marker, member = root / "no-workspace", root / "workspace", root / "member"
    if cmd[:2] == ["workspace", "create"]:
        assert fresh.exists() and not marker.exists()
        assert cmd[2:5] == ["--name", config["workspace"], "--label"]
        marker.write_text(cmd[5].split("=", 1)[1])
        sys.exit(int(failure == "workspace-lost"))
    if cmd[:3] == ["workspace", "member", "add"]:
        assert not member.exists()
        assert cmd[3:] == [
            "--workspace",
            config["workspace"],
            "--subject",
            "ci-dev",
            "--role",
            "user",
        ]
        member.touch()
        sys.exit(int(failure == "membership-lost"))
    if cmd[:2] == ["workspace", "list"]:
        rows = (
            []
            if failure == "missing-control"
            else [dict(name="other", id="outside", status="Active", resource_version=1)]
        )
        if fresh.exists() and not marker.exists():
            reply(dict(workspaces=rows, next_page_token=""))
        if failure == "workspace-lost" and marker.exists():
            sys.exit(1)
        marker = marker.read_text() if marker.exists() else config["installation"]
        if failure == "wrong-workspace":
            marker = "wrong"
        workspace_id = "outside" if failure == "same-id" else "inside"
        rows.append(
            dict(
                name=config["workspace"],
                id=workspace_id,
                status="Active",
                resource_version=1,
                labels={} if failure == "unlabelled" else {"agentworks-installation": marker},
            )
        )
        reply(dict(workspaces=rows, next_page_token=""))
    if cmd[:3] == ["workspace", "member", "list"]:
        assert cmd[3:5] == ["--workspace", config["workspace"]]
        if failure == "membership-lost" and member.exists():
            sys.exit(1)
        if fresh.exists() and (not member.exists() or failure == "membership"):
            reply(dict(members=[], next_page_token=""))
        row = dict(subject="ci-dev", role="admin" if failure == "admin-member" else "user")
        if failure == "indirect":
            del row["subject"]
        if failure == "indirect-visible":
            reply(dict(members=[], next_page_token=""))
        if failure == "partial-members":
            reply(dict(members=[row]))
        if "--page-token" in cmd:
            assert cmd[-1] == "page2"
            if failure == "unexpected-member":
                row["subject"] = "sensitive"
            reply(dict(members=[row], next_page_token=""))
        next_page = "page2" if failure in ("unexpected-member", "duplicate-members") else ""
        reply(dict(members=[row], next_page_token=next_page))
    assert cmd[:2] == ["--workspace", config["workspace"]]
    if cmd[2] in ("provider", "profile"):
        import provider_fixture

        provider_fixture.handle(root, config, cmd[2:], failure)
        sys.exit()
    if cmd[2:] == ["gateway", "info", "-o", "json"]:
        reply(dict(version="0.1.12" if failure == "wrong-version" else "v0.1.12-rhaiv.3"))
    assert cmd[2:] == ["whoami", "-o", "json"]
    assert (home / ".config/openshell/gateways" / config["gateway"] / "metadata.json").is_file()
    (home / "login-cache").write_text("sensitive")
    reply(
        dict(
            subject="sensitive" if failure == "wrong-subject" else "local-admin",
            roles=["openshell-user"] if failure == "wrong-role" else ["openshell-admin"],
        )
    )


def clock(root: Path) -> float:
    path = root / "worker.env"
    if path.exists():
        return int(json.loads(path.read_text()).get("CLOCK", time.time()))
    return time.time() + (int((root / "advance").read_text()) if (root / "advance").exists() else 0)
