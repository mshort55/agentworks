"""Read-only hosted setup with ephemeral OpenShell service-account registrations."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from . import release
from .contracts import is_object, is_rows

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Callable, Generator

    from .contracts import Config, JsonObject
    from .github import Repository


WORKER_SECRET = (
    os.environ.pop("AGENTWORKS_WORKER_CLIENT_SECRET", None)
    if os.getenv("GITHUB_EVENT_NAME")
    else None
)


REMEDIES = {
    "cli-host": "Use a Linux host to extract the approved downstream OpenShell build.",
    "cli-engine": "Start Podman or Docker, then rerun agentworks setup --plan --json.",
    "cli-pin": "Set AGENTWORKS_CLI_IMAGE_DIGEST and AGENTWORKS_CLI_SHA256 from the approved OpenShell release.",
    "cli-build": "Check the approved OpenShell image, binary checksum and version, then rerun agentworks setup --json.",
    "environment": "Protect the private agentworks-worker environment, configure its secrets, release pin, app review and evidence, then rerun agentworks setup --json.",
    "qualification": "Verify the release, worker account and isolated allow and denial observations in AGENTWORKS_CONTROLS, then rerun agentworks setup --json.",
    "arguments": "agentworks setup --help",
    "active": "Wait for active work and outstanding watches to finish, then rerun agentworks setup --json.",
    "adoption": "Review the displayed changes and approve this installation once.",
    "conflict": "Review changed managed files. Restore their installed versions before rerunning setup.",
    "login": "Sign in with gh auth login and rerun agentworks setup --plan --json.",
    "access": "Check personal ownership, writers, invitations, keys and Actions dispatch settings.",
    "grants": "Grant gh repo and workflow access for private repository setup.",
    "gateway-grants": "Request administrator access to the dedicated workspace and its providers.",
    "gateway": "Verify one matching OIDC registration with openshell gateway list -o json and pass --gateway NAME.",
    "gateway-config": "Set AGENTWORKS_GATEWAY_ENDPOINT, AGENTWORKS_GATEWAY_ISSUER, AGENTWORKS_GATEWAY_AUDIENCE, AGENTWORKS_ADMIN_CLIENT_ID and AGENTWORKS_ADMIN_SUBJECT from the approved registration.",
    "gateway-version": "Verify the gateway version and use an agentworks release with the same OpenShell build.",
    "gateway-identity": "Verify the administrator subject and supply OPENSHELL_OIDC_CLIENT_SECRET privately.",
    "workspace": "Check the dedicated workspace ownership, saved IDs and the known separate workspace.",
    "sharing": "Resolve unexpected direct memberships or permissions in the dedicated workspace.",
    "propagation": "Wait for gateway readiness and effective worker membership, then rerun agentworks setup --json.",
    "apps": "Review all installed GitHub Apps including all-repository grants, then run agentworks setup --apps-reviewed --json.",
    "worker-account": "Check AGENTWORKS_WORKER_CLIENT_ID, AGENTWORKS_WORKER_SUBJECT, AGENTWORKS_DENIED_WORKSPACE and the worker's sole openshell-user role. Supply AGENTWORKS_WORKER_CLIENT_SECRET privately.",
    "providers": "Check the approved provider profiles, credentials, versions and ownership before rerunning setup.",
    "registry": "Verify Docker access to --registry HOST/OWNER/IMAGE and set AGENTWORKS_REGISTRY_EVIDENCE and AGENTWORKS_REGISTRY_SHA256.",
    "pull": "Verify pull-only access for the selected gateway in AGENTWORKS_REGISTRY_EVIDENCE and refresh AGENTWORKS_REGISTRY_SHA256.",
    "jira-source": "Set jira_source in private deployment.json and reinstall before hosted setup.",
    "codex-release": "Could not verify the latest stable Codex release. Check curl, access to GitHub release metadata and the Linux package SHA-256 for the target architecture.",
    "build": "Check Docker Buildx, pinned inputs and the published digest.",
    "installation": "Verify the approved installation, release and repository access before rerunning setup.",
    "workflow": "Check the owner, approved push, latest attempt and execution revision in private Actions.",
    "admission": "Verify isolation. Restore exclusive admission and verify the expected principal and denied workspace.",
    "registration": "Check AGENTWORKS_JIRA_SITE, AGENTWORKS_JIRA_EMAIL and the isolated Codex Jira tools.",
    "isolation": "Prove equivalent independent OpenShell enforcement before explicitly selecting --openshell-only.",
    "jira-auth": "Restore the configured Jira provider and verify Python access.",
    "project": "Verify read access to the exact Jira project.",
    "worker": "Verify configured providers and the read-only worker digest, tools and effective policy.",
    "startup": "Check Codex command startup in OpenShell with both sandboxes enabled.",
    "identity": "Verify provider identities. Correct the workspace GitHub provider login and rerun agentworks setup.",
    "destination": "Verify the approved GitHub repository and rerun agentworks setup.",
    "authentication": "Restore the workspace GitHub provider credentials.",
    "authorization": "Restore read permission for the approved repository.",
    "network": "Restore network access to the required service and rerun agentworks setup.",
    "cleanup": "Verify the worker ID, ownership and temporary state. Rerun agentworks setup --json to reconcile this probe.",
    "evidence": "Inspect private setup evidence before retrying.",
}


class Blocked(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason


def require(condition: object, reason: str) -> None:
    if not condition:
        raise Blocked(reason)


def report() -> JsonObject:
    return dict(
        state="pending",
        scope="service-read",
        capabilities=dict(
            github="pending",
            jira="pending",
            project="pending",
            jira_write="pending",
            validation="pending",
            delivery="pending",
        ),
        cleanup=dict(access="unused", registration="unused", sandbox="unused"),
        steps={},
        warnings=[],
        proof={},
    )


def block(result: JsonObject, reason: str) -> None:
    result["capabilities"]["github"] = "pending"
    administrator = {"qualification", "admission", "cleanup", "gateway-grants"}
    result.update(
        state="blocked",
        blocker=reason,
        action="decision",
        first_incomplete=reason,
        reason=reason,
        next_action=REMEDIES[reason],
        responsible="administrator" if reason in administrator else "developer",
    )


def installation(
    repo: Repository, info: JsonObject, config: Config, pin: str, result: JsonObject
) -> None:
    require(
        config["owner"] == repo.owner
        and config["owner_id"] == info["owner"]["id"]
        and config["repository_id"] == info["id"]
        and config["branch"] == repo.branch
        and re.fullmatch(r"[\w.-]+/[\w.-]+", config["target"])
        and config["workspace"] != config["denied_workspace"],
        "installation",
    )
    result.update(
        release=pin,
        expected=dict(login=repo.owner, repository=config["target"], worker=config["principal"]),
        resources={
            k: config[k]
            for k in (
                "installation",
                "repository_id",
                "gateway_id",
                "workspace",
                "workspace_id",
                "denied_workspace_id",
                "policy",
                "cli_version",
            )
        },
    )
    result.update(observed=dict(login=repo.owner, owner_id=config["owner_id"]))
    result["steps"].update(
        login="verified",
        workspace="verified",
        membership="verified",
        providers="verified",
        repository="verified",
        issues="enabled",
        apps="reviewed",
        installation="verified",
        image="verified",
        gateway="verified",
    )


def commands(config: Config) -> list[str]:
    return ["gh api user --jq .login", f"gh api repos/{config['target']} --jq .full_name"]


def worker_identity(config: Config, name: str) -> JsonObject:
    from . import worker

    root = Path(__file__).parents[1]
    data = (
        worker.payload()
        if (root / "worker.json").exists()
        else json.loads(release.worker(root.parent / "skills"))
    )
    return dict(worker.identity(config, name), **worker.inventory(data))


def receipt(repo: Repository, config: Config, result: JsonObject, execution: str) -> JsonObject:
    """Reconstruct the bounded public response. Never echo arbitrary saved data."""
    require(re.fullmatch("[a-f0-9]{32}", execution), "evidence")
    path = f"setup/{execution}.json"
    saved = repo.read(path)[0]
    if not saved:
        result.update(
            execution=execution,
            responsible="actions",
            action="wait",
            reason="dispatched",
            first_incomplete="probe",
            next_action=f"Wait for https://github.com/{repo.name}/actions",
        )
        return result
    value = json.loads(saved)
    proof = value["proof"]
    require(
        re.fullmatch("[a-f0-9]{40}", proof["revision"])
        and re.fullmatch("[1-9][0-9]*/attempts/[1-9][0-9]*", proof["attempt"]),
        "evidence",
    )
    claim = json.loads(repo.read(f"setup/claims/{execution}.json")[0] or "{}")
    require(
        all(claim.get(k) == proof[k] for k in ("attempt", "revision", "installation", "release")),
        "evidence",
    )
    expected = dict(
        revision=proof["revision"],
        attempt=proof["attempt"],
        execution=execution,
        task="service-read",
        release=result["release"],
        installation=config["installation"],
    )
    if "scope" in proof:
        from . import permissions

        generation = proof["scope"]["generation"]
        cli = proof["scope"]["cli"]
        require(type(generation) is int and generation > 0 and permissions.digest(cli), "evidence")
        expected.update(scope=permissions.scope(config, result["release"], cli, generation))
    if "access" in proof:
        require(0 < proof["access"] < proof["expires"] <= proof["access"] + 3600, "evidence")
        expected.update(access=proof["access"], expires=proof["expires"])
    if "seconds" in proof:
        require(0 < proof["seconds"] < 3600, "evidence")
        expected.update(seconds=proof["seconds"])
    if "sandbox" in proof:
        from . import ownership

        saved, _ = ownership.read(repo, config, proof["sandbox"])
        require(saved["execution"] == execution and saved["role"] == "read-only", "evidence")
        expected.update(sandbox=saved["name"])
        if "worker" in proof:
            require(saved["id"] and saved["attempted"], "evidence")
            expected.update(worker=worker_identity(config, saved["name"]))
    if "shell" in proof:
        expected.update(shell="verified")
    if "mcp" in proof:
        expected.update(mcp="jira.get_projects")
    if "project" in proof:
        expected.update(project=config["project"])
    if "login" in proof:
        expected.update(login=repo.owner, repository=config["target"], commands=commands(config))
    cleanup = value["cleanup"]
    require(
        cleanup["access"] in ("unused", "removed", "uncertain")
        and cleanup["registration"] in ("unused", "removed", "uncertain")
        and cleanup["sandbox"] in ("unused", "removed", "owned", "uncertain")
        and set(cleanup) == set(result["cleanup"]),
        "evidence",
    )
    checked = dict(
        result,
        proof=expected,
        execution=execution,
        cleanup=cleanup,
        steps=result["steps"].copy(),
        capabilities=result["capabilities"].copy(),
        link=f"https://github.com/{repo.name}/blob/{repo.branch}/{path}",
    )
    if value["steps"].get("admission") == "verified":
        checked["observed"] = dict(checked["observed"], worker=config["principal"])
        checked["steps"]["admission"] = "verified"
    services(checked)
    if value.get("blocker") in REMEDIES:
        block(checked, value["blocker"])
    else:
        require(
            "scope" in expected
            and "access" in expected
            and "seconds" in expected
            and "worker" in expected
            and "login" in expected
            and "shell" in expected
            and "mcp" in expected
            and (not config["project"] or "project" in expected)
            and checked["steps"].get("admission") == "verified"
            and cleanup["access"] == "removed"
            and cleanup["registration"] == "removed"
            and cleanup["sandbox"] == "removed",
            "evidence",
        )
        checked.update(
            state="observed",
            responsible="actions",
            next_action="Inspect both hosted probes.",
            action="wait",
            first_incomplete="renewal",
            reason="expiry",
        )
        checked["capabilities"]["github"] = "observed"
    require(checked == value, "evidence")
    return checked


def inspect(
    args: Namespace, authorize: Callable[[], tuple[Repository, JsonObject]], result: JsonObject
) -> JsonObject:
    from .installation import inventory, prepare

    prepared = prepare(args, authorize, result)
    if prepared is None:
        return result
    repo, info, config, pin, _, state = prepared
    result["steps"].clear()
    installation(repo, info, config, pin, result)
    require(inventory(repo, state["managed"]) == state["managed"], "installation")
    from . import jobs, readiness

    try:
        jobs.access(repo, config, pin)
    except (RuntimeError, ValueError, TypeError, KeyError):
        raise Blocked("environment") from None
    from .gateway import Workspace

    command = [args.openshell, "--gateway", config["gateway"], "--workspace", config["workspace"]]
    status = readiness.inspect(
        repo,
        config,
        result,
        state["access"],
        args.plan,
        Workspace(command, args.worker_env, config),
    )
    if not status.get("blocker"):
        from . import permissions

        _, evidence = permissions.inspect(repo, config, pin)
        if evidence.get("account_expires", float("inf")) <= time.time() + 7 * 86400:
            status["warnings"].append(
                "Worker account expires within seven days. Rotate both credentials, "
                "update the protected generation and rerun agentworks setup --json."
            )
    return readiness.notify(repo, status, args.test_mention and not args.plan)


def setup(args: Namespace, authorize: Callable[[], tuple[Repository, JsonObject]]) -> None:
    result = report()
    from . import openshell

    local: JsonObject = {"steps": {}}
    try:
        if not args.plan:
            from . import image

            require(b"ARG JIRA_SOURCE" not in image.context()["Dockerfile"], "jira-source")
        args.openshell = openshell.bootstrap(local, args.plan)
        if args.openshell:
            with (
                openshell.verified_administrator(args, local) as args.admin_env,
                openshell.worker(
                    args.openshell, args.account, args.worker_secret
                ) as args.worker_env,
            ):
                local["steps"]["worker-account"] = "verified"
                result = inspect(args, authorize, result)
        else:
            result.update(local)
    except Blocked as exc:
        block(result, exc.reason)
        if exc.reason == "propagation":
            result.update(action="wait", responsible="administrator")
        if exc.reason == "active":
            result.update(action="wait", responsible="actions")
        if exc.reason == "adoption":
            result.update(
                next_action="agentworks setup --json --apps-reviewed --adopt " + result["approval"]
            )
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        block(result, "installation")
    if "cli_version" in local:
        result.update(cli_version=local["cli_version"])
    result["steps"].update(local["steps"])
    if args.json:
        print(json.dumps(result))
    else:
        print("agentworks setup", result["state"])
        if result.get("link"):
            print(result["link"])
        if result.get("blocker"):
            print("Blocked by", result["blocker"])
        if "cli_version" in result:
            print("OpenShell", result["cli_version"])
        print("Steps", json.dumps(result["steps"]))
        if "changes" in result:
            print("Managed file changes", json.dumps(result["changes"], indent=2))
        print("Evidence", json.dumps(result["proof"]))
        print("Cleanup", json.dumps(result["cleanup"]))
        for field in (
            "release",
            "expected",
            "observed",
            "resources",
            "jobs",
            "usage",
            "laptop_offline",
            "offline_observation",
            "warnings",
            "checks",
            "notification",
        ):
            if result.get(field):
                print(field, json.dumps(result[field]))
        print("Capabilities", json.dumps(result["capabilities"]))
        print(result["responsible"], result["next_action"])
    if result["state"] == "blocked":
        raise SystemExit(1)


def services(result: JsonObject) -> None:
    proof = result["proof"]
    for key, capability in (("mcp", "jira"), ("project", "project")):
        if key in proof:
            result["capabilities"][capability] = "observed"


def observe(
    command: list[str],
    config: Config,
    proof: JsonObject,
    env: dict[str, str] | None,
    **context: object,
) -> None:
    expected = commands(config)
    direct = subprocess.run(
        command + shlex.split(expected[0]), text=True, env=env, capture_output=True, timeout=30
    )
    if direct.returncode == 0 and direct.stdout.strip() == config["owner"]:
        proof["shell"] = "verified"
    task = dict(
        stage="setup",
        goal="Run each command separately in order, verbatim. Then call Jira MCP "
        "get_projects once, with no arguments. No writes or other tools.",
        commands=expected,
        **context,
    )
    p = subprocess.run(
        command
        + [
            "codex",
            "exec",
            "--json",
            "--skip-git-repo-check",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "-",
        ],
        input=json.dumps(task),
        text=True,
        capture_output=True,
        env=env,
        timeout=120,
    )
    if p.returncode:
        if "401" in p.stderr:
            raise Blocked("jira-auth" if "jira" in p.stderr.lower() else "authentication")
        if "network" in p.stderr.lower():
            raise Blocked("network")
        raise Blocked("startup")
    outputs: list[str] = []
    projects: list[JsonObject] | None = None
    for line in p.stdout.splitlines():
        event = json.loads(line)
        item = event.get("item", {})
        if event["type"] != "item.completed":
            continue
        if item.get("type") == "mcp_tool_call":
            require(
                item["server"] == "jira"
                and item["tool"] == "get_projects"
                and not item["arguments"]
                and projects is None
                and len(outputs) == 2,
                "evidence",
            )
            if item.get("status") != "completed" or item.get("error"):
                detail = str(item.get("error", "")).lower()
                if "403" in detail:
                    raise Blocked("project")
                if "network" in detail or "timeout" in detail:
                    raise Blocked("network")
                raise Blocked("jira-auth" if "401" in detail else "registration")
            projects = []
            for part in item["result"]["content"]:
                value = json.loads(part["text"])
                if is_object(value):
                    projects.append(value)
                elif is_rows(value):
                    projects.extend(value)
                else:
                    raise Blocked("registration")
            continue
        if item.get("type") != "command_execution":
            continue
        args = shlex.split(item["command"])
        require(
            len(outputs) < len(expected) and args == ["/bin/bash", "-c", expected[len(outputs)]],
            "evidence",
        )
        output = item["aggregated_output"].strip()
        if item["exit_code"] != 0 or item["status"] != "completed":
            for marker, reason in (
                ("HTTP 401", "authentication"),
                ("HTTP 403", "authorization"),
                ("network", "network"),
                ("timeout", "network"),
            ):
                if marker in output:
                    raise Blocked(reason)
            raise Blocked("startup")
        outputs.append(output)
    require(len(outputs) == 2, "evidence")
    login, destination = outputs
    require(login == config["owner"], "identity")
    require(destination == config["target"], "destination")
    proof.update(login=login, repository=destination, commands=expected)
    require("shell" in proof, "authentication")
    if projects is None:
        raise Blocked("registration")
    require(
        all(is_object(p) and isinstance(p.get("key"), str) for p in projects),
        "registration",
    )
    proof["mcp"] = "jira.get_projects"
    if config["project"]:
        require(config["project"] in {p["key"] for p in projects}, "project")
        proof["project"] = config["project"]


@contextmanager
def registration(
    config: Config, cleanup: JsonObject
) -> Generator[tuple[list[str], dict[str, str], float]]:
    from . import openshell, provision

    binary = openshell.bootstrap({}, plan=False)
    if binary is None or WORKER_SECRET is None:
        raise Blocked("worker-account")
    command = [binary, "--gateway", config["gateway"], "--workspace", config["workspace"]]
    cleanup.update(registration="uncertain")
    env = None
    try:
        with openshell.worker(binary, config, WORKER_SECRET) as env:
            provision.access(binary, config, env)
            # The CLI's temporary client-credentials cache is the authority on expiry.
            expires = openshell.expiry(config, env)
            require(0 < expires - time.time() <= 3600, "worker-account")
            yield command, env, expires
    except OSError:
        raise Blocked("cleanup") from None
    finally:
        if env is None or not Path(env["HOME"]).exists():
            cleanup.update(registration="removed")


def probe(config: Config, binding: JsonObject, result: JsonObject) -> None:
    from . import gateway, ownership, readiness, sandbox, worker

    proof, cleanup = result["proof"], result["cleanup"]
    with registration(config, cleanup) as (command, env, expires):
        proof.update(access=time.time(), expires=expires)
        result["steps"]["admission"] = "verified"
        result["observed"]["worker"] = config["principal"]
        workspace = gateway.Workspace(command, env, config)
        worker.isolation(config)
        name = ownership.reserve(workspace, binding["execution"], "read-only")
        proof["sandbox"] = name
        cleanup["sandbox"] = "uncertain"
        try:
            sandbox.launch(workspace, name, "read-only")
            cleanup["sandbox"] = "owned"
            run = gateway.inside(workspace, name)
            inventory = gateway.prepare(workspace, name)
            proof["worker"] = dict(worker.identity(config, name), **inventory)
            observe(
                run,
                config,
                proof,
                None,
                execution=binding["execution"],
                release=binding["release"],
                matt=release.MATT,
            )
        finally:
            if ownership.lookup(workspace, name)["attempted"]:
                readiness.cleanup(workspace, result)
            else:
                cleanup["sandbox"] = "unused"


def coordinate(
    repo: Repository,
    info: JsonObject,
    config: Config,
    execution: str,
    job: JsonObject,
    controls: str,
) -> None:
    result = report()
    pin = job["release"]
    installation(repo, info, config, pin, result)
    binding = dict(
        revision=job["revision"],
        attempt=job["attempt"],
        task="service-read",
        execution=execution,
        release=pin,
        installation=config["installation"],
    )
    path = f"setup/{execution}.json"
    result.update(
        execution=execution,
        proof=binding.copy(),
        link=f"https://github.com/{repo.name}/blob/{repo.branch}/{path}",
    )
    started = time.monotonic()
    try:
        from . import permissions, sandbox

        evidence = permissions.require(repo, config, pin, permissions.PROBE)
        require(sandbox.digest(evidence["scope"]) == controls, "qualification")
        result["proof"]["scope"] = evidence["scope"]
        probe(config, binding, result)
        result.update(
            state="observed",
            responsible="actions",
            next_action="Inspect both hosted probes.",
            action="wait",
            first_incomplete="renewal",
            reason="expiry",
        )
        result["capabilities"]["github"] = "observed"
    except Blocked as exc:
        block(result, exc.reason)
    except (OSError, subprocess.SubprocessError):
        block(result, "network")
    except (ValueError, KeyError, TypeError):
        block(result, "evidence")
    result["proof"]["seconds"] = time.monotonic() - started
    services(result)
    cleanup = result["cleanup"]
    if "uncertain" in cleanup.values() or cleanup["sandbox"] == "owned":
        block(result, "cleanup")
    repo.put(path, json.dumps(result).encode())
