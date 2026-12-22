"""One pass over reduced Automated work. Caller holds the environment lease."""

import json
import subprocess
import sys
import time
import uuid
from copy import deepcopy
from pathlib import Path

from agentworks import intake, results
from agentworks.contracts import JsonObject

from tools import local_dependencies, local_effects
from tools.local import Environment
from tools.local_run import Store, VersionConflict, check_authority, preview


def execute(env: Environment, node: JsonObject, ticket: str, plan: JsonObject) -> bytes:
    identity = {key: node[key] for key in ("run", "revision", "execution", "stage")}
    task = dict(
        database=str(env.database),
        automation=str(env.candidate / "automation"),
        identity=identity,
        ticket=ticket,
        plan=plan,
    )
    with subprocess.Popen(
        [sys.executable, "-ISB", Path(__file__).with_name("local_worker.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env.env,
        cwd=env.source,
        pass_fds=(env.lease,),
    ) as child:
        raw, _ = child.communicate(json.dumps(task).encode())
    Store(env.database).observe(
        node["run"],
        dict(kind="exit", pid=child.pid, ticket=ticket, code=child.returncode, **identity),
    )
    if child.returncode:
        raise ValueError("Synthetic worker stopped without a result")
    return raw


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
        if ticket:
            if root.get("revision") != run or replacement.get("revision") != run:
                return False
            root["issues"][ticket] = replacement
        else:
            root = replacement
        scope = check_authority(env, request)
        if ticket and replacement["item"] not in scope["tickets"]:
            raise ValueError("Ticket differs from the approved breakdown.")
        if kind in ("dispatch", "accepted"):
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
        with (gate / uuid.uuid4().hex).open("x") as marker:
            marker.write(f"{ticket} {version}")
        deadline = time.monotonic() + 5
        while gate.exists():
            if time.monotonic() >= deadline:
                raise ValueError("Release the local claim barrier")
            time.sleep(0.01)


def advance(env: Environment, run: str, ticket: str) -> None:
    store = Store(env.database)
    view = store.inspect(run)
    request = view["request"]
    previous = current(view["receipt"], ticket)
    if not request or not previous:
        return
    if (
        not ticket
        and previous.get("pending_notification")
        and previous.get("stage") == "validate"
        and previous.get("status") == "running"
        and not previous.get("dispatched")
    ):
        if any(e["kind"] == "revoked" for e in view["observations"]):
            local_effects.reconcile(env, run)
            return
        dispatch(env, previous, ticket, request)
        return
    node: JsonObject
    if ticket:
        if (
            previous["status"] != "queued"
            or previous["stage"] not in ("implement", "prerequisite", "release")
            or previous["item"]["id"] != ticket
            or previous.get("run") != run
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
        node = dict(previous, status="running")
        claim_barrier(env, ticket, view["version"])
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
    execution = uuid.uuid4().hex
    node.update(execution=execution, attempt=execution)
    if not transition(env, view, ticket, previous, node, "claim"):
        return

    dispatch(env, node, ticket, request)


def dispatch(env: Environment, node: JsonObject, ticket: str, request: JsonObject) -> None:
    store = Store(env.database)
    run, execution = node["run"], node["execution"]
    try:
        if not ticket:
            local_effects.prepare(env, run, ticket, execution)
        scope = preview(env, request["selection"])
        plan = dict(items=scope["tickets"], examined=list(scope["files"]))
        dispatched = dict(node, dispatched=execution)
        if dispatched.pop("pending_notification", False):
            dispatched.pop("blocker", None)
        if not transition(env, store.inspect(run), ticket, node, dispatched, "dispatch"):
            return
        node = dispatched
        local_effects.recheck(env, run, ticket, execution)
        if ticket:
            local_dependencies.require_current(env, dispatched, scope["tickets"])
        raw = execute(env, dispatched, ticket, plan)
        accepted = deepcopy(dispatched)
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
    runs = store.runs()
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
        except ValueError as exc:
            view = store.inspect(run)
            notice = dict(kind="blocked", version=view["version"], reason=str(exc))
            if notice not in view["observations"] and not any(
                e["kind"] == "revoked" for e in view["observations"]
            ):
                store.observe(run, notice)
            errors.append(f"{run}: {exc}")
    if errors:
        raise ValueError("\n".join(errors))
    return dict(runs=runs)
