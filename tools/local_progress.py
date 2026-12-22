"""One pass over reduced Automated work. Caller holds the environment lease."""

import json
import subprocess
import sys
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from copy import deepcopy

from agentworks import intake, recovery, results
from agentworks.contracts import JsonObject

from tools import local_dependencies, local_effects
from tools.local import Environment
from tools.local_recovery import shutdown
from tools.local_run import Store, VersionConflict, check_authority, preview


class ScriptedWorkerStopped(ValueError):
    def __init__(self, stage: str) -> None:
        super().__init__(f"Scripted UI {stage} worker stopped without a result.")
        self.action = {
            "implement": "Inspect worker activity, local commits and Jira history.",
            "verify": "Inspect worker activity and the tested commit.",
            "draft": "Inspect worker activity, GitHub pushes and drafts, and Jira link history.",
            "review": "Inspect worker activity, GitHub reviews and the linked Jira issue.",
        }[stage]


@contextmanager
def execute(env: Environment, node: JsonObject, ticket: str, plan: JsonObject) -> Generator[bytes]:
    identity = {key: node[key] for key in ("run", "revision", "execution", "stage")}
    task = dict(
        worktree=str(env.worktree),
        database=str(env.database),
        automation=str(env.candidate / "automation"),
        identity=identity,
        ticket=ticket,
        plan=plan,
        lease=env.lease,
    )
    if ticket == "ui" and env.scripted:
        task.update(clients=env.scripted)
    script = "local_worker.py" if ticket else "local_supervisor.py"
    with subprocess.Popen(
        [sys.executable, "-ISB", env.candidate / "tools" / script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env.env,
        cwd=env.source,
        pass_fds=(env.lease,),
    ) as child:
        if not ticket:
            assert child.stdin and child.stdout
            child.stdin.write(json.dumps(task).encode() + b"\n")
            child.stdin.flush()
            raw = child.stdout.readline()
            if not raw.strip():
                raise ValueError("Validation result missing. Check shutdown evidence.")
            hold(env, "result")
            yield raw
            return
        raw, _ = child.communicate(json.dumps(task).encode())
    Store(env.database).observe(
        node["run"],
        dict(kind="exit", pid=child.pid, ticket=ticket, code=child.returncode, **identity),
    )
    if child.returncode:
        if ticket == "ui" and env.scripted:
            raise ScriptedWorkerStopped(identity["stage"])
        raise ValueError("Synthetic worker stopped without a result")
    yield raw


def current(root: JsonObject, ticket: str) -> JsonObject | None:
    if not ticket:
        return root
    if root.get("stage") != "delivery" or root.get("status") != "active":
        return None
    return root.get("issues", {}).get(ticket)


def transition(
    env: Environment,
    view: JsonObject,
    ticket: str,
    expected: JsonObject,
    replacement: JsonObject,
    kind: str,
    *,
    recovering: bool = False,
) -> bool:
    """Merge only a sibling edit. A different ticket token supersedes this work."""
    store = Store(env.database)
    run = replacement["run"]
    event = dict(kind=kind, ticket=ticket, execution=replacement.get("execution"))
    request = view["request"]
    if intake.identifier(request["selection"]) != run:
        raise ValueError("Run differs from the approved selection.")
    while True:
        root = view["receipt"]
        if current(root, ticket) != expected:
            return False
        if recovering:
            latest = store.inspect(run)
            if latest["receipt"] != expected or not shutdown(latest)[0]:
                return False
        if ticket:
            if root.get("revision") != run or replacement.get("revision") != run:
                return False
            root["issues"][ticket] = replacement
        else:
            root = replacement
        scope = check_authority(env, request)
        if ticket and replacement["item"] not in scope["tickets"]:
            raise ValueError("Ticket differs from the approved breakdown.")
        if kind in ("dispatch", "accepted") or recovering:
            local_effects.require_issue(env, run)
        if ticket:
            local_dependencies.require_current(env, replacement, scope["tickets"])
        try:
            store.update(run, view["version"], root, event)
            return True
        except VersionConflict:
            view = store.inspect(run)


def claim_barrier(env: Environment, ticket: str, version: int) -> None:
    """A disposable read barrier for reproducing competing local claims."""
    gate = env.root / "hold-claims"
    if ticket and gate.is_dir() and not gate.is_symlink():
        pending = env.root / uuid.uuid4().hex
        with pending.open("x") as marker:
            marker.write(f"{ticket} {version}")
        pending.rename(gate / pending.name)
        deadline = time.monotonic() + 5
        while gate.exists():
            if time.monotonic() >= deadline:
                raise ValueError("Release the local claim barrier")
            time.sleep(0.01)


def retry(env: Environment, run: str, execution: str) -> None:
    view = Store(env.database).inspect(run)
    previous = view["receipt"]
    control = dict(operation="retry", run=run, revision=run, execution=execution)
    if not previous or not recovery.retryable(previous, control):
        raise ValueError("Authorize Retry for the current failed execution.")
    proof, reason = shutdown(view)
    if not proof:
        raise ValueError(reason)
    local_effects.require_issue(env, run)
    node = dict(previous, status="running", recovery=False)
    node["history"] = [
        *previous["history"],
        dict(operation="retry", execution=execution, error=node.pop("error")),
    ]
    node.pop("origin_attempt", None)
    if not claim(env, view, "", previous, node):
        raise ValueError("Retry superseded. Inspect the current execution.")


def advance(env: Environment, run: str, ticket: str) -> None:
    store = Store(env.database)
    view = store.inspect(run)
    request = view["request"]
    previous = current(view["receipt"], ticket)
    if not request or not previous:
        return
    if ticket and (previous["item"]["id"] != ticket or previous.get("run") != run):
        return
    scripted_ui = ticket == "ui" and request["selection"].get("tickets") == "delivery.json"
    stages = ("implement",) if ticket else ("validate",)
    if scripted_ui:
        stages += ("verify", "draft", "review")
    if (
        previous.get("pending_notification")
        and previous.get("stage") in stages
        and previous.get("status") == "running"
        and not previous.get("dispatched")
    ):
        if any(e["kind"] == "revoked" for e in view["observations"]):
            local_effects.reconcile(env, run)
            return
        if scripted_ui and not env.scripted:
            return
        dispatch(env, previous, ticket, request)
        return
    node: JsonObject
    if ticket:
        if previous["status"] != "queued" or previous["stage"] not in (
            *stages,
            "prerequisite",
            "release",
        ):
            return
        if previous["item"]["depends_on"]:
            tickets = check_authority(env, request)["tickets"]
            updated = local_dependencies.reconcile(env, previous, tickets)
            if updated != previous:
                kind = "release" if updated["released"] else "prerequisite"
                if not transition(env, view, ticket, previous, updated, kind):
                    return
                view = store.inspect(run)
                previous = updated
            if not previous["released"]:
                return
        if scripted_ui and not env.scripted:
            return
        node = dict(previous, status="running")
        claim_barrier(env, ticket, view["version"])
    elif previous.get("stage") == "validate" and previous.get("status") == "running":
        proof, _ = shutdown(view)
        if not proof:
            return
        local_effects.require_issue(env, run)
        decision = recovery.interrupted(previous, proof)
        if decision is None:
            return
        if decision["status"] == "failed":
            transition(env, view, ticket, previous, decision, "failed", recovering=True)
            return
        node = decision
        claim_barrier(env, "validation", view["version"])
    else:
        initial = intake.initial_validation(
            previous,
            run,
            True,
            request["release"],
            run,
            f"local://{env.identity}/runs/{run}",
            request["selection"],
        )
        if initial is None:
            return
        node = dict(initial, destinations=request["destinations"])
    claim(env, view, ticket, previous, node)


def claim(
    env: Environment, view: JsonObject, ticket: str, previous: JsonObject, node: JsonObject
) -> bool:
    execution = uuid.uuid4().hex
    node.update(execution=execution, attempt=execution)
    node.pop("dispatched", None)
    node.pop("pending_notification", None)
    if not transition(
        env,
        view,
        ticket,
        previous,
        node,
        "claim",
        recovering=not ticket and previous.get("stage") == "validate",
    ):
        return False
    dispatch(env, node, ticket, view["request"])
    return True


def hold(env: Environment, point: str) -> None:
    """Bounded timing controls for interrupting a synthetic validation."""
    deadline = time.monotonic() + 10
    while (env.root / f"hold-{point}").exists():
        if time.monotonic() >= deadline:
            raise ValueError(f"Release hold-{point}")
        time.sleep(0.01)


def dispatch(env: Environment, node: JsonObject, ticket: str, request: JsonObject) -> None:
    store = Store(env.database)
    run, execution = node["run"], node["execution"]
    owner = local_effects.Claim(run=run, ticket=ticket, execution=execution)
    try:
        if not ticket:
            hold(env, "claim")
            owner.prepare(env)
        scope = preview(env, request["selection"])
        plan = dict(items=scope["tickets"], examined=list(scope["files"]))
        dispatched = dict(node, dispatched=execution)
        if dispatched.pop("pending_notification", False):
            dispatched.pop("blocker", None)
        if not transition(env, store.inspect(run), ticket, node, dispatched, "dispatch"):
            return
        node = dispatched
        owner.recheck(env)
        if ticket:
            local_dependencies.require_current(env, dispatched, scope["tickets"])
        with execute(env, dispatched, ticket, plan) as raw:
            accepted = deepcopy(dispatched)
            if env.scripted and ticket == "ui":
                accepted.update(
                    issue=dict(key=node["item"]["key"], visibility="90001"),
                    destinations={"local/source": {"visibility": "90001"}},
                    targets=["local/source"],
                )
            results.accept(accepted, raw)
            if accepted["stage"] == "validated":
                if accepted["plan"] != scope["tickets"]:
                    raise ValueError("Validation changed the approved ticket breakdown")
                accepted.update(
                    stage="delivery",
                    status="active",
                    issues={
                        item["id"]: dict(
                            run=run,
                            revision=run,
                            url=node["url"],
                            history=[],
                            stage="implement",
                            status="queued",
                            item=item,
                        )
                        for item in accepted["plan"]
                        if "parent" not in item
                    },
                )
            transition(env, store.inspect(run), ticket, dispatched, accepted, "accepted")
    except local_effects.Pending:
        if not node.get("pending_notification") and not node.get("dispatched"):
            waiting = dict(
                node, pending_notification=True, blocker="Awaiting notification confirmation."
            )
            transition(env, store.inspect(run), ticket, node, waiting, "pending")
    except local_effects.Changed as error:
        failed = dict(node, status="failed", error=str(error))
        failed.pop("pending_notification", None)
        failed.pop("blocker", None)
        transition(env, store.inspect(run), ticket, node, failed, "failed")


def progress(env: Environment, *, automatic: bool = False) -> JsonObject:
    store = Store(env.database)
    runs = [env.scripted["run"]] if env.scripted else store.runs()
    errors: list[str] = []
    for run in runs:
        try:
            if automatic and env.paused.exists():
                break
            advance(env, run, "")
            root = store.inspect(run)["receipt"]
            if root.get("stage") == "delivery":
                for ticket in root["issues"]:
                    if automatic and env.paused.exists():
                        break
                    advance(env, run, ticket)
                    if env.scripted and ticket == "ui":
                        for stage in ("verify", "draft", "review"):
                            node = store.inspect(run)["receipt"]["issues"][ticket]
                            if node["stage"] == stage and node["status"] == "queued":
                                advance(env, run, ticket)
        except ValueError as exc:
            view = store.inspect(run)
            notice = dict(kind="blocked", version=view["version"], reason=str(exc))
            message = f"{run}: {exc}"
            if isinstance(exc, ScriptedWorkerStopped):
                notice["next_action"] = exc.action
                message += f" {exc.action}"
            if notice not in view["observations"] and not any(
                e["kind"] == "revoked" for e in view["observations"]
            ):
                store.observe(run, notice)
            errors.append(message)
    if errors:
        raise ValueError("\n".join(errors))
    return dict(runs=runs)
