"""Explicit provider-free delivery of the reviewed page fixture on a private gateway."""

import json
import os
import re
import secrets
import signal
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import lru_cache
from hashlib import file_digest, sha256
from pathlib import Path
from uuid import UUID

from agentworks import git_transfer
from agentworks.contracts import JsonObject, is_object

from tools import local_recovery, local_transfer
from tools.local import Environment
from tools.local_sandbox import Gateway, Sandbox, require


def substitutions() -> list[str]:
    return [
        "local scheduling, synthetic identity, validation and prerequisite merges",
        "controlled Codex message, trusted helper applies the exact patch",
        "private Git packs over OpenShell exec",
        "host gh and Jira MCP clients in private loopback networks",
        "scripted verification and review, no inference or hosted effects",
    ]


def activity(env: Environment) -> JsonObject:
    """Read recorded worker activity without contacting a gateway or starting work."""
    from tools.local_retirement import confirmed
    from tools.local_run import Store

    store = Store(env.database)
    observed: JsonObject = {}
    for run in store.runs():
        view = store.inspect(run)
        request: JsonObject = view["request"] or {}
        if request.get("selection", {}).get("worker", {}).get("name") != "openshell":
            continue
        launches = [event for event in view["observations"] if event["kind"] == "sandbox"]
        if launches:
            pending = [
                event["sandbox"]
                for event in launches
                if not confirmed(env.root / "sandboxes", event["name"], event["sandbox"])
            ]
            observed[run] = dict(
                observed=len(launches), pending_retirement=pending, substitutions=substitutions()
            )
    return observed


def settings(env: Environment) -> JsonObject:
    path = env.root / "openshell.json"
    try:
        if path.is_symlink():
            raise ValueError
        config = json.loads(path.read_bytes())
        paths = {"home", "docker", "cli", "policy", "jira_python"}
        if (
            not is_object(config)
            or set(config) != paths | {"gateway", "namespace", "image"}
            or not all(isinstance(v, str) for v in config.values())
            or not all(Path(config[key]).is_absolute() for key in paths)
            or not all(Path(config[key]).is_dir() for key in ("home", "docker"))
            or not all(Path(config[key]).is_file() for key in ("policy", "cli", "jira_python"))
            or not all(os.access(config[key], os.X_OK) for key in ("cli", "jira_python"))
            or not all(re.fullmatch("[a-z][a-z0-9-]+", config[k]) for k in ("gateway", "namespace"))
            or not re.fullmatch(r"[a-z0-9.-]+@sha256:[a-f0-9]{64}", config["image"])
        ):
            raise ValueError
    except (OSError, TypeError, ValueError):
        raise ValueError("Configure the private OpenShell worker in openshell.json") from None
    return config


@lru_cache(maxsize=16)
def digest(path: Path, _version: tuple[int, ...]) -> str:
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def inputs(env: Environment) -> str:
    return fingerprint(settings(env))


def fingerprint(config: JsonObject, policy: bytes | None = None) -> str:
    digests: dict[str, str] = {}
    for key in ("policy", "cli", "jira_python"):
        if key == "policy" and policy is not None:
            digests[key] = sha256(policy).hexdigest()
            continue
        path = Path(config[key])
        stat = path.stat()
        digests[key] = digest(
            path, (stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size)
        )
    return sha256(json.dumps([config, digests], sort_keys=True).encode()).hexdigest()


def gateway(env: Environment, config: JsonObject, authorize: Callable[[bytes], None]) -> Gateway:
    home = config["home"]
    return Gateway(
        [config["cli"], "-g", config["gateway"], "--workspace", "default"],
        config["image"],
        Path(config["policy"]),
        config["namespace"],
        env.root / "sandboxes",
        dict(
            HOME=home,
            PATH=str(Path(config["cli"]).parent) + os.pathsep + os.defpath,
            XDG_CONFIG_HOME=home + "/.config",
            XDG_DATA_HOME=home + "/.local/share",
            XDG_STATE_HOME=home + "/.local/state",
            XDG_CACHE_HOME=home + "/.cache",
            OPENSHELL_NO_BROWSER="1",
            DOCKER_CONFIG=config["docker"],
            DOCKER_HOST="unix:///var/run/docker.sock",
        ),
        authorize=authorize,
    )


def shutdown(view: JsonObject) -> tuple[JsonObject | None, str]:
    proof, reason = local_recovery.shutdown(view)
    if not proof:
        return None, reason
    activity = [
        e
        for e in view["observations"]
        if e.get("execution") == proof["execution"] and e["kind"] in ("sandbox", "retired")
    ]
    if (
        [e["kind"] for e in activity] != ["sandbox", "retired"]
        or activity[0].get("role") != "validate"
        or not activity[0].get("sandbox")
        or activity[1] != dict(activity[0], kind="retired")
    ):
        return None, "OpenShell validation retirement uncertain. Inspect the owned sandbox."
    return proof, reason


@contextmanager
def launch(task: JsonObject, service: Gateway, role: str) -> Generator[Sandbox]:
    from tools.local_run import Store

    identity = task["identity"]
    store = Store(Path(task["database"]))
    name = "aw-" + secrets.token_hex(8)
    with service.create(name) as box:
        event = dict(**identity, role=role, sandbox=box.id, name=name, ticket=task["ticket"])
        store.observe(identity["run"], dict(kind="sandbox", **event))
        yield box
        box.verify()
    # Absence is recorded only after the gateway and engine both confirm removal.
    store.observe(identity["run"], dict(kind="retired", **event))


# The two synthetic prerequisites deliberately wait for a manual merge.
PLAN = """
import json, sys
plan = json.load(sys.stdin)
if [item["id"] for item in plan["items"]] != ["api", "data", "ui"]:
    raise ValueError("Unexpected plan")
ticket = sys.argv[1]
if ticket == "validate":
    print(json.dumps(dict(outcome="complete", evidence=plan)))
else:
    print(json.dumps(dict(outcome="wait", evidence=dict(
        reason="Synthetic prerequisite requires a merge.",
        needed="Simulate the approved prerequisite merge.",
        affected=[ticket]))))
"""

CHECKOUT = """
import os, subprocess, sys
head, identity = sys.argv[1:]
os.mkdir("product")
os.chdir("product")
def git(*args, **kwargs):
    return subprocess.check_output(["git", *args], **kwargs)
git("init", "-q", "-b", "fix/pages", "--template=")
git("config", "user.name", "Local Developer")
git("config", "user.email", identity)
git("remote", "add", "origin", "https://github.com/local/source.git")
git("index-pack", "--strict", "--stdin", input=sys.stdin.buffer.read())
git("reset", "--hard", head)
if git("rev-parse", "HEAD").decode().strip() != head or git("status", "--porcelain"):
    raise ValueError("Unexpected product checkout")
"""

COMMIT = """
import os, subprocess
from pathlib import Path
os.chdir("product")
if Path("page.txt").read_bytes() != b"Page 1 of 2\\n":
    raise ValueError("Page count missing or incorrect")
subprocess.run(["git", "add", "page.txt"], check=True)
subprocess.run(["git", "commit", "-qs", "-m", "ENG-1 Show the page count",
                "-m", "Co-authored with agentworks AI agents"], check=True)
subprocess.run(["git", "rev-parse", "HEAD"], check=True)
"""


def checkout(box: Sandbox, repo: Path, head: str, identity: str) -> None:
    pack = git_transfer.git(repo, "pack-objects", "--stdout", "--revs", data=(head + "\n").encode())
    local_transfer.metadata(pack)
    box.run("python3", "-IBc", CHECKOUT, head, identity, data=pack)


def implement(
    env: Environment, box: Sandbox, start: str, destination: Path
) -> tuple[str, JsonObject]:
    from tools.local_delivery import check_change

    checkout(box, env.remote, start, env.identity)
    helper = env.candidate / "tools/local_page.py"
    loopback = env.candidate / "tests/agentworks/acceptance/loopback.py"
    result = json.loads(
        box.run(
            "python3",
            "-IBc",
            'import os; os.chdir("product")\n' + helper.read_text(),
            data=loopback.read_bytes(),
        )
    )
    require(
        result["termination"] == "verified"
        and result["interfaces"] == ["lo"]
        and result["client"].startswith("codex-cli ")
        and result["pid"] > 0
        and str(UUID(result["session"])) == result["session"],
        "Incomplete loopback Codex evidence",
    )
    head = box.run("python3", "-IBc", COMMIT).decode().strip()
    request = permission(start, head)
    git_transfer.validate(request)
    data = local_transfer.worker(box.command, request, box.gateway.env)
    git_transfer.install(request | local_transfer.metadata(data), data, destination)
    check_change(destination, start, head, env.identity)
    return head, result


def permission(start: str, head: str) -> JsonObject:
    return dict(
        branch="fix/pages",
        push_target="local/source",
        push_remote="origin",
        start=start,
        tested=head,
        expected=None,
        signing_required=False,
        signer=None,
    )


def perform(task: JsonObject) -> None:
    from tools import local_codex, local_effects
    from tools.local_delivery import UI, Delivery, scope
    from tools.local_jira import timeout

    env = Environment(Path(task["worktree"]), inherited_lease=task["lease"])
    result = task["identity"]
    ticket, stage, run = task["ticket"], result["stage"], result["run"]
    config = settings(env)
    approved = scope(env, run)["worker"]["inputs"]
    claim = local_effects.Claim(run=run, ticket=ticket, execution=result["execution"])
    claim.recheck(env)

    def authorize(policy: bytes) -> None:
        require(fingerprint(config, policy) == approved, "Approved worker inputs changed")
        claim.recheck(env)

    service = gateway(env, config, authorize)
    if ticket != "ui":
        with launch(task, service, ticket or stage) as box:
            reply = box.run(
                "python3", "-IBc", PLAN, ticket or stage, data=json.dumps(task["plan"]).encode()
            )
        result.update(json.loads(reply))
        return

    task["clients"] = dict(run=run, python=config["jira_python"])
    worker = Delivery(task)
    worker.check()
    repo = env.root / "implementation.git"
    if stage == "implement":
        start = worker.git("ls-remote", "origin", "refs/heads/main").split()[0]
        with launch(task, service, stage) as source:
            head, client = implement(env, source, start, repo)
        # The client process never needs to reach the gateway after this point.
        local_codex.isolate()
        signal.signal(signal.SIGALRM, timeout)
        issue = worker.new_issue()
        worker.store.observe(
            run, dict(kind="codex", execution=worker.execution, adapter=issue["client"], **client)
        )
        result.update(outcome="complete", evidence=worker.complete(repo, start, head))
        return

    verified = worker.verify(repo)
    destination = env.root / "publisher.git"
    start, head = worker.node["implementation"]["start"], verified["tested"]
    with launch(task, service, stage) as source:
        checkout(source, env.remote if stage == "review" else repo, head, env.identity)
        require(source.run("cat", "product/page.txt") == b"Page 1 of 2\n", "Incorrect page count")
        if stage == "draft":
            worker.check()
            with launch(task, service, "publisher") as publisher:
                worker.check()
                source.verify()
                received = local_transfer.transfer(
                    source.command,
                    publisher.command,
                    permission(start, head),
                    destination,
                    env=service.env,
                )
                require(received == head, "Unexpected transferred commit")
                worker.verify(destination)
                worker.store.observe(
                    run,
                    dict(
                        kind="transfer",
                        execution=worker.execution,
                        source=source.id,
                        publisher=publisher.id,
                        tested=head,
                        tree=worker.git("-C", str(destination), "rev-parse", "HEAD^{tree}"),
                    ),
                )
    if stage == "verify":
        result.update(outcome="complete", evidence=verified)
        return
    local_codex.isolate()
    signal.signal(signal.SIGALRM, timeout)
    if stage == "draft":
        worker.git("fetch", "--no-tags", str(destination), UI["branch"])
        worker.git("worktree", "add", "-b", UI["branch"], str(worker.tree), "FETCH_HEAD")
        result.update(outcome="complete", evidence=worker.publish())
    elif stage == "review":
        result.update(outcome="wait", evidence=worker.review())
    else:
        raise ValueError("Unsupported OpenShell exercise stage")
