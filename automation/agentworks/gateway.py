"""Use only the current hosted job's temporary OpenShell registration."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
import time
import uuid
from hashlib import sha256
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from . import hosted, ownership, worker
from . import sandbox as native

if TYPE_CHECKING:
    from collections.abc import Callable

    from .contracts import Config, Inventory, JsonObject
    from .github import Store


class Workspace:
    # Portfolio threads share a single registration and cache.
    _refresh = Lock()

    def __init__(self, command: list[str], env: dict[str, str], config: Config) -> None:
        self.config = config
        self._env = env
        self._command = command

    @property
    def command(self) -> list[str]:
        from . import openshell, provision

        with self._refresh:
            if openshell.expiry(self.config, self._env) <= time.time():
                binary = self._command[0]
                openshell.authenticate(binary, self.config, self._env)
                provision.access(binary, self.config, self._env)
                hosted.require(
                    0 < openshell.expiry(self.config, self._env) - time.time() <= 3600,
                    "worker-account",
                )
        # Only the CLI's isolated authentication process receives its secret.
        allowed = (
            "HOME",
            "PATH",
            "XDG_CONFIG_HOME",
            "XDG_CACHE_HOME",
            "XDG_DATA_HOME",
            "OPENSHELL_NO_BROWSER",
            "PYTHONDONTWRITEBYTECODE",
        )
        return ["env", "-i", *[k + "=" + self._env[k] for k in allowed], *self._command, "sandbox"]


def connect(config: Config) -> Workspace:
    from . import hosted, jobs

    try:
        workspace, env, _ = jobs.registration(config)
    except hosted.Blocked as exc:
        detail = (
            "Verify workspace isolation and principal"
            if exc.reason == "admission"
            else hosted.REMEDIES[exc.reason]
        )
        raise ValueError(detail) from None
    return Workspace(workspace, env, config)


MATERIALIZE = """
import base64, hashlib, json, os, pathlib, sys
path = pathlib.Path(sys.argv[1])
if path.is_symlink():
    raise ValueError("Unsafe transfer")
raw = path.read_bytes()
path.unlink()
if hashlib.sha256(raw).hexdigest() != sys.argv[2]:
    raise ValueError("Corrupted input")
data = json.loads(raw)
skills = pathlib.Path(os.environ.get("CODEX_HOME", pathlib.Path.home() / ".codex")) / "skills"
if skills.is_symlink() or skills.parent.is_symlink() or any(p.is_symlink() for p in skills.rglob("*")):
    raise ValueError("Worker files must not contain links")
for name, content in data["skills"].items():
    if pathlib.Path(name).is_absolute() or ".." in pathlib.Path(name).parts:
        raise ValueError("Invalid skill path")
    path = skills / name
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = base64.b64decode(content, validate=True)
    if not path.exists():
        path.write_bytes(payload)
    if path.read_bytes() != payload:
        raise ValueError("Worker changed")
actual = {str(p.relative_to(skills)) for p in skills.rglob("*")
          if p.is_file()}
if actual != set(data["skills"]):
    raise ValueError("Use a clean worker image")
if data.get("registration"):
    config = skills.parent / "config.toml"
    if config.is_symlink():
        raise ValueError("Unsafe registration")
    if not config.exists():
        config.write_text(data["registration"])
    if config.read_text() != data["registration"]:
        raise ValueError("Changed registration")
for name, content in data["files"].items():
    path = pathlib.Path(name)
    if path.is_symlink() or path.name != name or path.exists() and path.stat().st_nlink != 1:
        raise ValueError("Invalid approved file")
    payload = base64.b64decode(content, validate=True)
    path.write_bytes(payload)
    if path.read_bytes() != payload:
        raise ValueError("Changed approved file")
"""


class Interrupted(Exception):
    """The worker command terminated without a result."""


def checked[Result, **Params](
    operation: Callable[Params, Result], *args: Params.args, **kwargs: Params.kwargs
) -> Result:
    try:
        return operation(*args, **kwargs)
    except hosted.Blocked as exc:
        raise ValueError(hosted.REMEDIES[exc.reason]) from None
    except (OSError, KeyError, TypeError, subprocess.SubprocessError):
        raise ValueError(hosted.REMEDIES["worker"]) from None


def create(
    workspace: Workspace, name: str, role: str, permission: JsonObject | None = None
) -> None:
    checked(worker.isolation, workspace.config)
    checked(native.launch, workspace, name, role, permission=permission)


def remove(workspace: Workspace, name: str) -> None:
    checked(native.remove, workspace, name)


def exists(workspace: Workspace, name: str) -> bool:
    return checked(native.exists, workspace, name)


def inside(workspace: Workspace, sandbox: str) -> list[str]:
    return workspace.command + [
        "exec",
        sandbox,
        "--workdir",
        "/sandbox",
        "--no-login-shell",
        "--no-tty",
        "--timeout",
        "3600",
        "--",
    ]


def inspect(
    workspace: Workspace, name: str, role: str, permission: JsonObject | None = None
) -> JsonObject:
    checked(worker.isolation, workspace.config)
    claim = checked(native.inspect, workspace, name, role, permission=permission)
    return dict(
        worker.identity(workspace.config, name, role),
        id=claim["id"],
        providers=native.attachments(role),
    )


def prepare(
    workspace: Workspace,
    name: str,
    *,
    delivery: bool = False,
    files: dict[str, str] | None = None,
    permission: JsonObject | None = None,
) -> Inventory:
    """Stage one generated file outside the checkout. Never fetch source into Actions."""
    config = workspace.config
    data = worker.payload()
    run = inside(workspace, name)
    payload = dict(
        files=files or {},
        skills=data,
        registration=worker.registration(permission, config, delivery=delivery),
    )
    content = json.dumps(payload).encode()
    filename = uuid.uuid4().hex + ".json"
    remote = "/sandbox/" + filename
    try:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / filename
            path.write_bytes(content)
            subprocess.run(
                workspace.command + ["upload", name, str(path), remote],
                check=True,
                timeout=120,
                stdin=subprocess.DEVNULL,
                capture_output=True,
            )
            # Exercise download only in a fresh setup worker before any untrusted tasks.
            if not delivery:
                copy = path.with_suffix(".copy")
                subprocess.run(
                    workspace.command + ["download", name, remote, str(copy)],
                    check=True,
                    timeout=120,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                )
                hosted.require(not copy.is_symlink() and copy.read_bytes() == content, "worker")
        subprocess.run(
            run
            + [
                "flock",
                ".materialize.lock",
                "python3",
                "-I",
                "-c",
                MATERIALIZE,
                filename,
                sha256(content).hexdigest(),
            ],
            check=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise hosted.Blocked("worker") from None
    worker.verify(run, None, config, data, permission, delivery=delivery)
    return worker.inventory(data)


def probe(
    workspace: Workspace,
    name: str,
    config: Config,
    execution: str,
    pin: str,
    role: str = "read-only",
) -> JsonObject:
    from . import hosted, release

    run = inside(workspace, name)
    actual = inspect(workspace, name, role)
    try:
        inventory = prepare(workspace, name, delivery=role == "coding")
        proof = dict(worker=dict(actual, **inventory), release=pin)
        hosted.observe(
            run, config, proof, None, execution=execution, release=pin, matt=release.MATT
        )
    except hosted.Blocked as exc:
        raise ValueError(
            "Verify provider identities and access. " + hosted.REMEDIES[exc.reason]
        ) from None
    return proof


def verify_claim(workspace: Workspace, sandbox: str, repo: Store, path: str, claim: bytes) -> None:
    """A revision may have revoked this claim before sandbox creation finished."""
    from .portfolio import Superseded

    try:
        if repo.read(path)[0] != claim:
            raise Superseded("Worker claim changed during startup")
    except Superseded:
        remove(workspace, sandbox)
        raise


def confirm_stopped(workspace: Workspace, sandbox: str, lock: str = ".worker.lock") -> None:
    inspect(workspace, sandbox, ownership.lookup(workspace, sandbox)["role"])
    command = inside(workspace, sandbox) + ["flock", "-n", lock, "true"]
    if subprocess.run(command, capture_output=True).returncode:
        raise ValueError("Worker may still be active or sandbox is missing. Inspect before Retry.")


def correction_findings(task: JsonObject) -> str:
    proof = task["review"] if task["stage"] == "review-post" else task["checks"]["pending"]
    lines = ["Verified correction at " + proof["tested"]]
    for decision in proof["decisions"]:
        if decision["action"] == "fixed":
            lines.append(decision.get("finding", decision.get("id")) + " — " + decision["reason"])
    if "diagnosis" in proof:
        lines.append(proof["diagnosis"]["result"])
    lines.extend(f"{command} — {result}" for command, result in proof["checks"].items())
    return "\n".join(lines)


def execute(
    workspace: Workspace,
    task: JsonObject,
    files: dict[str, str] | None = None,
    *,
    retained: str | None = None,
    session: JsonObject | None = None,
) -> bytes:
    from . import results, roles

    stage = task["stage"]
    if stage in roles.JIRA:
        return invoke(workspace, task, files, permission=roles.jira(task))

    def update(operation: str, goal: str, **context: object) -> JsonObject:
        request = dict(task, stage=operation, goal=goal, **context)
        raw = invoke(workspace, request, files, permission=roles.jira(request))
        result = results.current(request, raw)
        evidence = result["evidence"]
        if (
            result["outcome"] != "complete"
            or evidence.get("key") != task["issue"]["key"]
            or evidence.get("verified") is not True
        ):
            raise ValueError("Verify the saved Jira update before Retry")
        return evidence

    if stage in roles.FOLLOW_UP["start"]:
        started = update(
            "start",
            "Move only the assigned issue to In Progress once via MCP. "
            "Return key, status and verified true after readback. If unavailable give warning naming key.",
        )
        task = dict(task, started=started)
    if stage in ("draft", "review-post", "publish-fix", "close-pr"):
        task = dict(task, jira_evidence=roles.lookup(task, workspace.config, check_issue=True))
    if stage == "draft":
        if retained is None:
            raise ValueError("Missing publication source")
        raw = invoke(workspace, task, files, permission=roles.publication(task, retained))
    elif stage in ("review-post", "publish-fix"):
        if retained is None:
            raise ValueError("Missing publication source")
        publication = roles.publication(task, retained)
        if publication["tested"] != publication["expected"]:
            push = dict(
                task,
                goal="Reconcile the exact tested correction with the open PR. Refresh changed "
                "PR claims and checks preserving human text, attribution and Jira link. Do not comment. "
                "Return complete with evidence head after gh readback, or moved with actual head.",
            )
            response = invoke(workspace, push, files, permission=publication)
            saved = results.current(task, response)
            if saved["outcome"] != "complete":
                return response
            if saved["evidence"]["head"] != publication["tested"]:
                raise ValueError("Unconfirmed correction")
            if task["item"]["type"] == "Bug":
                update(
                    "findings",
                    "Refresh only the Bug findings or attributed findings comment. "
                    "For a new Bug update description. For reuse use edit_comment on "
                    "permission.expected.findings_comment_id. Append one newline and findings verbatim "
                    "exactly once, preserving all prior text and visibility. Verify by reading it back. "
                    "Return key and verified true.",
                    findings=correction_findings(task),
                )
        permission = roles.reply(task, publication)
        raw = invoke(workspace, task, files, permission=permission)
    elif stage == "close-pr":
        draft = task["draft"]
        permission = dict(
            kind="close",
            operation=stage,
            pr=draft["pr"],
            target=draft["destination"],
            owner=workspace.config["owner"],
            base=draft["base"],
            branch=draft["branch"],
            push_target=draft["push_target"],
            tested=draft["head"],
            key=draft["key"],
        )
        raw = invoke(workspace, task, files, permission=permission)
    else:
        raw = invoke(workspace, task, files, retained=retained, session=session)
    result = results.current(task, raw)
    evidence = result["evidence"]
    if result["outcome"] == "complete":
        if "started" in task:
            started = task["started"]
            evidence.update({k: started[k] for k in ("status", "warning") if k in started})
        if stage == "verify":
            evidence.pop("findings_comment_id", None)
            results.verified(task, dict(evidence, findings_verified=True, disclosure_verified=True))
            if task["item"]["type"] == "Bug":
                verified = update(
                    "findings",
                    "Reconcile the Bug findings via MCP. Preserve human text. For a new Bug "
                    "update Root Cause and Fix. For reuse maintain one attributed findings comment. "
                    "Read back disclosure, evidence and reference. Return key and verified true.",
                    findings=evidence["findings"],
                )
                if not task.get("reference"):
                    evidence["findings_comment_id"] = verified["findings_comment_id"]
            evidence.update(findings_verified=True, disclosure_verified=True)
        if stage == "draft":
            draft = results.draft(task, dict(evidence, jira_link_verified=True))
            update(
                "link-pr",
                "Use MCP to link draft.pr once and read it back. Return key and verified true.",
                draft=draft,
            )
            evidence.update(jira_link_verified=True)
    elif (
        result["outcome"] == "wait"
        and stage in roles.FOLLOW_UP["question"]
        and "/browse/" in evidence.get("discussion", "")
    ):
        response = update(
            "question",
            "Reconcile and ask the one attributed question on the verified Jira "
            "issue via MCP. Return key, verified true and discussion URL.",
            question=evidence,
        )
        evidence["discussion"] = response["discussion"]
    return json.dumps(result).encode()


def invoke(
    workspace: Workspace,
    task: JsonObject,
    files: dict[str, str] | None,
    *,
    retained: str | None = None,
    session: JsonObject | None = None,
    permission: JsonObject | None = None,
) -> bytes:
    task = dict(
        task,
        skill_policy="Use only skills supplied by this pinned release. "
        "Do not install or fetch another catalog. "
        "Report missing capabilities privately and stop.",
    )
    lock = ".worker.lock" if session is None else session["directory"] + ".lock"
    role = "read-only" if not retained or task["stage"] in ("Spec", "Standards") else "coding"
    if permission:
        role = permission["kind"]
    from . import roles

    if permission:
        roles.authorize(task, permission)
    elif not re.fullmatch("product|child-[a-f0-9]{32}", task.get("directory", "product")):
        raise ValueError("Invalid assignment directory")
    sandbox = retained or ownership.reserve(workspace, task["execution"], role)
    if permission:
        if permission["kind"] == "jira":
            task = dict(
                task,
                goal=task["goal"] + " Re-read the exact issue and visibility before edits. "
                "Never close Jira. Identify the issue type before writing. "
                "Read and apply the corresponding template in org-issues. Use permission.recipient "
                "as assignee and permission.security_level for visibility. For add_comment only, "
                "use permission.expected.comment verbatim. Put the exact reference on its own line. For Playground, add separate "
                "lines Run: <run> and Scenario: <scenario> using the reserved Playground values.",
            )
        else:
            task = dict(
                task,
                goal=task["goal"] + " Use the verified jira_evidence supplied by the read-only "
                "worker. The tested push is handled separately. Use the github MCP "
                "tool for gh inspection and this assigned PR operation only. No shell or product checkout.",
            )
        task = dict(
            task,
            permission=permission,
            goal=task["goal"] + " Use only the scoped operation. Re-read "
            "the expected state and verify each saved change. Return JSON copying run, revision, execution and stage with outcome and evidence.",
        )
    if not retained:
        create(workspace, sandbox, role, permission)
    try:
        from . import release
        from .github import Repository

        actual = inspect(workspace, sandbox, role, permission)
        run = inside(workspace, sandbox)
        data = {}
        if files:
            # Submitted names can be absolute paths or contain '..'. Never use them as destinations.
            mapping = {name: f"approved-{index}" for index, name in enumerate(files)}
            data = {mapping[k]: v for k, v in files.items()}
            task = dict(task, files=mapping)
            if prior := task.pop("previous_files", None):
                task["previous_files"] = {name: f"previous-{i}" for i, name in enumerate(prior)}
                data.update({task["previous_files"][name]: value for name, value in prior.items()})
        if permission:
            scope = {
                k: task[k] for k in ("run", "stage", "execution", "revision", "permission", "item")
            }
            if role == "jira":
                data["jira_gate.py"] = base64.b64encode(
                    Path(__file__).with_name("jira_gate.py").read_bytes()
                ).decode()
                scope.update(
                    email=workspace.config["jira_email"],
                    site=permission["site"],
                    tools=worker.server(workspace.config, permission, True)[1],
                )
            else:
                data["github_gate.py"] = base64.b64encode(
                    Path(__file__).with_name("github_gate.py").read_bytes()
                ).decode()
            data["assignment.json"] = base64.b64encode(json.dumps(scope).encode()).decode()
        try:
            inventory = prepare(
                workspace, sandbox, delivery=True, files=data, permission=permission
            )
        except hosted.Blocked as exc:
            raise ValueError(hosted.REMEDIES[exc.reason]) from None
        record = dict(
            stage=task["stage"],
            execution=task["execution"],
            permission=permission,
            release=release.pin(release.bundle(workspace.config, installed=True)),
            worker=dict(actual, **inventory),
        )
        if task.get("release", record["release"]) != record["release"]:
            raise ValueError("Restore the approved worker release")
        proof_path = f"workers/{task['run']}/{uuid.uuid4().hex}.json"
        Repository(workspace.config["owner"]).create_once(proof_path, json.dumps(record).encode())
        result = task["execution"] + ".json"
        command = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "--sandbox"]
        if session is not None:
            command.remove("--ephemeral")
            command.insert(2, "--json")
        if retained:
            command = ["flock", "-n", lock, *command]
        if permission or task["stage"] in ("validate", "answer", "Spec", "Standards"):
            command += ["read-only"]
        else:
            command += ["workspace-write", "-c", "sandbox_workspace_write.network_access=true"]
        if permission:
            command += ["--disable", "shell_tool", "--disable", "multi_agent"]
        if session is not None and session.get("thread"):
            command.extend(["resume", session["thread"]])
        publisher = role in ("publisher", "reply")
        if publisher:
            if permission is None:
                raise ValueError("Missing publication permission")
            tip = roles.reconcile(run, permission)
            if role == "publisher" and tip != permission["tested"]:
                from . import transfer

                roles.authorize(task, permission, recheck=False)
                transfer.handoff(workspace, permission, sandbox)
                roles.authorize(task, permission)
                if roles.reconcile(run, permission) != tip:
                    raise ValueError("Reconcile the changed branch before publication")
                tip = transfer.push(workspace, permission, sandbox)
                if not tip:
                    raise PermissionError("Push denied to " + permission["push_target"])
                if tip != permission["tested"]:
                    if task["stage"] != "review-post":
                        raise ValueError("The branch moved during publication")
                    return json.dumps(
                        dict(
                            {k: task[k] for k in ("run", "stage", "revision", "execution")},
                            outcome="moved",
                            evidence=dict(head=tip),
                        )
                    ).encode()
        if role == "jira":
            if permission is None:
                raise ValueError("Missing Jira permission")
            roles.verify_jira(run, workspace.config, permission)
        if permission:
            roles.authorize(task, permission)
        if task["stage"] == "handoff":
            from . import followup

            task["github_evidence"] = followup.github_evidence(workspace, task)
        job = subprocess.run(
            run + command + ["-o", result, "-"],
            input=json.dumps(task),
            check=True,
            text=True,
            capture_output=True,
        )
        if session is not None:
            from uuid import UUID

            started = json.loads(job.stdout.splitlines()[0] if job.stdout else "{}")
            if started.get("type") != "thread.started":
                raise ValueError("Missing implementation thread")
            thread = str(UUID(started["thread_id"]))
            if session.setdefault("thread", thread) != thread:
                raise ValueError("Unexpected implementation session")
        raw = subprocess.check_output(run + ["cat", result], stderr=subprocess.PIPE)
        if len(raw) > 512_000 or re.search(
            rb'(?i)(password|secret|credential|token)[\\" ]*[:=]|-----BEGIN [^\n]+PRIVATE KEY', raw
        ):
            raise ValueError("Worker result withheld. Verify private data filtering before Retry")
        if permission:
            from . import results

            roles.authorize(task, permission, recheck=False)
            response = results.current(task, raw)
            if response["outcome"] == "wait" and task["stage"] in ("question", "revision-question"):
                roles.verify_jira(run, workspace.config, permission, dict(key=permission["key"]))
            if response["outcome"] == "complete":
                evidence = response["evidence"]
                if role == "jira":
                    comment_id = roles.verify_jira(run, workspace.config, permission, evidence)
                    if comment_id:
                        evidence["findings_comment_id"] = comment_id
                        raw = json.dumps(response).encode()
                else:
                    check = subprocess.run(
                        run + worker.GITHUB + ["verify"],
                        input=json.dumps(evidence),
                        capture_output=True,
                        text=True,
                        timeout=180,
                    )
                    if check.returncode or check.stdout != "true\n":
                        raise ValueError(
                            "Check the saved GitHub effect and current PR head before Retry"
                        )
                    if publisher:
                        roles.reconcile(run, permission, saved=evidence.get("pr", permission["pr"]))
        return raw
    except subprocess.CalledProcessError as exc:
        message = str(exc.stderr).lower()
        if "401 expired" in message:
            raise PermissionError("Access expired. Restore authorization and Retry.") from None
        if any(word in message for word in ("denied", "unauthorized", "401", "403", "forbidden")):
            raise PermissionError("Access denied") from exc
        # A confirmed eviction leaves no lock to check. Ambiguous reads and
        # ownership changes must still block recovery.
        if retained and exists(workspace, retained):
            confirm_stopped(workspace, retained, lock)
        raise Interrupted from exc
    finally:
        if not retained:
            remove(workspace, sandbox)


def stop_validation(workspace: Workspace, execution: str) -> None:
    """Reconcile a lost read-only sandbox after its owning Actions attempt stopped."""
    for name in ownership.by_execution(workspace, execution):
        if ownership.lookup(workspace, name)["role"] != "read-only":
            raise ValueError("Cannot retire an unrelated sandbox")
        remove(workspace, name)


def retire(workspace: Workspace, node: JsonObject) -> None:
    """Remove disposable writers before reusing anything from an interrupted job."""
    from . import transfer

    checks = node.get("checks", {})
    retained = {
        name
        for name in (node.get("sandbox"), node.get("review_sandbox"), checks.get("sandbox"))
        if name is not None
    }
    if node.get("execution"):
        for claim in ownership.for_retirement(workspace.config, node["execution"]):
            if claim["role"] == "coding":
                retained.add(claim["name"])
            elif claim["attempted"]:
                remove(workspace, claim["name"])
    if checks.get("monitor"):
        remove(workspace, checks["monitor"])
    for name in retained:
        if exists(workspace, name):
            checked(transfer.stop, workspace, name)
