"""Local Automated commands use the staged candidate's application decisions."""

import base64
import json
import re
import sqlite3
import time
from argparse import Namespace
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from agentworks import cli, intake, results
from agentworks.contracts import JsonObject, is_object

from tools.local import Environment
from tools.local_execution import WorkerPin, pin, resolve, scripted_ui, selected, shutdown


class LocalSelection(intake.Selection):
    worker: WorkerPin


def destinations(env: Environment, selection: intake.Selection) -> JsonObject:
    digest = intake.identifier(selection)
    if any(not target.startswith("local/") for target in selection["targets"]):
        raise ValueError("Use synthetic local/REPOSITORY targets")
    return {
        name: dict(
            selection=digest,
            base="main",
            push_target=name,
            project="ENG"
            if selection.get("tickets") == "delivery.json" and name == "local/source"
            else "LOCAL",
            owner=env.identity,
        )
        for name in selection["targets"]
    }


def unique(pairs: list[tuple[str, object]]) -> JsonObject:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate ticket field")
    return data


def capture(env: Environment, args: Namespace) -> LocalSelection:
    paths = [args.plan, args.tickets, *args.file]
    for name in paths:
        path = env.source / name
        if (
            Path(name).is_absolute()
            or {".git", ".."}.intersection(Path(name).parts)
            or path.resolve() != path
            or not path.is_file()
        ):
            raise ValueError("Select regular files inside the disposable source")
    selection = cli.capture(
        Namespace(
            plan=[args.plan],
            file=paths,
            target=args.target or ["local/source"],
            playground_run=None,
            base=None,
            scenario=None,
        ),
        directory=env.source,
    )
    selection["tickets"] = args.tickets
    return LocalSelection(**selection, worker=pin(env, args.worker))


def preview(env: Environment, selection: LocalSelection) -> JsonObject:
    if "tickets" not in selection or selection["tickets"] in selection["plans"]:
        raise ValueError("Select a separate ticket breakdown")
    digest = intake.identifier(selection)
    files = {name: base64.b64decode(data).decode() for name, data in selection["files"].items()}
    tickets = results.plan(
        dict(
            files=files,
            targets=selection["targets"],
            delivery_enabled=True,
            destinations=destinations(env, selection),
        ),
        dict(
            items=json.loads(files[selection["tickets"]], object_pairs_hook=unique),
            examined=list(files),
        ),
    )
    results.validate_graph(tickets)
    if {item["target"] for item in tickets} != set(selection["targets"]) or any(
        item.get("push_remote", "origin") != "origin" for item in tickets
    ):
        raise ValueError("Reconcile tickets with the selected local destinations")
    scope: JsonObject = dict(
        authority="Submitting authorizes unattended Automated implementation, publication and review within this local selection.",
        files=files,
        worker=selection["worker"],
        plans=selection["plans"],
        targets=selection["targets"],
        tickets=tickets,
        digest=digest,
    )
    if resolve(selection["worker"]["name"]).openshell:
        from tools.local_delivery import validate_scope
        from tools.local_openshell import substitutions

        validate_scope(scope, digest)
        scope["substitutions"] = substitutions()
    return scope


class VersionConflict(Exception):
    """The receipt changed after the caller checked it."""


class Store:
    """Each call opens an independent connection to one environment's records."""

    def __init__(self, database: Path) -> None:
        self.database = database

    def connect(self, *, write: bool = False) -> sqlite3.Connection:
        if write and not self.database.exists():
            self.database.touch(mode=0o600)
        mode = "rw" if write else "ro"
        db = sqlite3.connect(f"{self.database.as_uri()}?mode={mode}", uri=True)
        if write:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS records (
                    path TEXT PRIMARY KEY, data BLOB NOT NULL, version INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    run TEXT NOT NULL, category TEXT NOT NULL, event TEXT NOT NULL
                );
            """)
        return db

    def read(self, path: str) -> tuple[bytes | None, str | None]:
        if not self.database.exists():
            return None, None
        with closing(self.connect()) as db:
            row = db.execute("SELECT data, version FROM records WHERE path=?", (path,)).fetchone()
            return (row[0], str(row[1])) if row else (None, None)

    def create_once(self, path: str, content: bytes) -> None:
        run = Path(path).stem
        kind = path.split("/")[0]
        with closing(self.connect(write=True)) as db:
            event = json.dumps(dict(kind=kind))

            def begin() -> None:
                db.execute("BEGIN IMMEDIATE")
                if (
                    kind == "requests"
                    and db.execute(
                        "SELECT 1 FROM events WHERE run=? AND category='observations' "
                        "AND json_extract(event,'$.kind')='revoked'",
                        (run,),
                    ).fetchone()
                ):
                    raise ValueError("Approval revoked. Inspect private history before new work.")

            # Keep attempted writes even if insertion fails. Revocation can
            # arrive between the two transactions, so check inside each.
            with db:
                begin()
                db.execute("INSERT INTO events VALUES (?, 'attempts', ?)", (run, event))
            with db:
                begin()
                inserted = db.execute(
                    "INSERT INTO records VALUES (?, ?, 1) ON CONFLICT(path) DO NOTHING",
                    (path, content),
                )
                if inserted.rowcount:
                    db.execute("INSERT INTO events VALUES (?, 'progress', ?)", (run, event))
                elif (
                    db.execute("SELECT data FROM records WHERE path=?", (path,)).fetchone()[0]
                    != content
                ):
                    raise ValueError("Conflicting private record")

    def runs(self) -> list[str]:
        if not self.database.exists():
            return []
        with closing(self.connect()) as db:
            return [
                Path(row[0]).stem
                for row in db.execute(
                    "SELECT path FROM records WHERE path LIKE 'runs/%' ORDER BY rowid"
                )
            ]

    def update(self, run: str, version: int, receipt: JsonObject, event: JsonObject) -> None:
        with closing(self.connect(write=True)) as db:
            data = json.dumps(event)
            with db:
                db.execute("INSERT INTO events VALUES (?, 'attempts', ?)", (run, data))
            with db:
                change = db.execute(
                    "UPDATE records SET data=?, version=version+1 WHERE path=? AND version=?",
                    (json.dumps(receipt).encode(), f"runs/{run}.json", version),
                )
                if not change.rowcount:
                    raise VersionConflict(run)
                db.execute("INSERT INTO events VALUES (?, 'progress', ?)", (run, data))

    def observations(self) -> list[JsonObject]:
        """Include observations whose request or receipt is missing."""
        if not self.database.exists():
            return []
        with closing(self.connect()) as db:
            return [
                json.loads(raw)
                for (raw,) in db.execute("SELECT event FROM events WHERE category='observations'")
            ]

    def observe(self, run: str, event: JsonObject) -> None:
        with closing(self.connect(write=True)) as db, db:
            db.execute("INSERT INTO events VALUES (?, 'observations', ?)", (run, json.dumps(event)))
            # Shutdown and any contradictory activity afterwards invalidate
            # outstanding recovery claims in the same transaction.
            if event["kind"] in ("revoked", "shutdown") or (
                event["kind"] in ("start", "exit")
                and db.execute(
                    "SELECT 1 FROM events WHERE run=? AND category='progress' "
                    "AND json_extract(event,'$.kind')='shutdown' "
                    "AND json_extract(event,'$.execution')=?",
                    (run, event.get("execution")),
                ).fetchone()
            ):
                db.execute(
                    "UPDATE records SET version=version+1 WHERE path=?", (f"runs/{run}.json",)
                )

    def inspect(self, run: str) -> JsonObject:
        if not self.database.exists():
            raise ValueError("Unknown local run")
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            view: JsonObject = dict(
                request=None, receipt=None, version=None, progress=[], attempts=[], observations=[]
            )
            for name, path in (("request", "requests"), ("receipt", "runs")):
                row = db.execute(
                    "SELECT data, version FROM records WHERE path=?", (f"{path}/{run}.json",)
                ).fetchone()
                if row:
                    view[name] = json.loads(row[0])
                    if name == "receipt":
                        view["version"] = row[1]
            if view["receipt"] is None and view["request"] is None:
                raise ValueError("Unknown local run")
            for category, event in db.execute(
                "SELECT category, event FROM events WHERE run=? ORDER BY rowid", (run,)
            ):
                view[category].append(json.loads(event))
            return view


def candidate(env: Environment) -> str:
    loaded = env.require_ready()["snapshot"]
    return sha256((loaded["code"] + loaded["skills"]).encode()).hexdigest()


def valid_request(env: Environment, request: JsonObject, receipt: JsonObject, run: str) -> bool:
    try:
        selection = request["selection"]
        return (
            isinstance(selection["worker"], dict)
            and isinstance(selection["worker"]["name"], str)
            and isinstance(selection["worker"]["inputs"], str)
            and intake.identifier(selection) == run
            and cli.matching_submission(request, receipt, selection, run)
            and request["destinations"] == destinations(env, selection)
        )
    except (KeyError, TypeError, ValueError):
        return False


def check_authority(env: Environment, request: JsonObject) -> JsonObject:
    """Check persisted approval and present inputs under the environment lease."""
    selection = request["selection"]
    run = intake.identifier(selection)
    view = Store(env.database).inspect(run)
    if view["request"] != request or not valid_request(env, request, view["receipt"], run):
        raise ValueError("Submission or local authority changed. Inspect the saved records.")
    if any(event["kind"] == "revoked" for event in view["observations"]):
        raise ValueError("Approval revoked. Inspect private history before new work.")
    if candidate(env) != request["release"]:
        raise ValueError("Candidate changed. Inspect the original experiment.")
    current = capture(
        env,
        Namespace(
            worker=selection["worker"]["name"],
            plan=selection["plans"][0],
            tickets=selection["tickets"],
            file=list(selection["files"]),
            target=selection["targets"],
        ),
    )
    if current["worker"] != selection["worker"]:
        raise ValueError("Approved worker inputs changed. Restore the selected worker.")
    if env.scripted and not resolve(current["worker"]["name"]).scripted_clients:
        raise ValueError("Scripted clients require the reduced worker.")
    if current != selection:
        raise ValueError("Approved inputs changed. Restore the exact selection.")
    return preview(env, current)


def command(env: Environment, args: Namespace) -> JsonObject:
    store = Store(env.database)
    prefix = f"local://{env.identity}/runs/"
    if args.operation == "merge":
        from tools.local_dependencies import Pull

        view = store.inspect(args.run)
        if not view["request"] or not valid_request(
            env, view["request"], view["receipt"], args.run
        ):
            raise ValueError("Inspect the saved submission before simulating a merge")
        scope = check_authority(env, view["request"])
        if not any(
            e["kind"] == "accepted" and e.get("ticket") == args.ticket for e in view["progress"]
        ):
            raise ValueError("Wait for the synthetic ticket worker first")
        merged = Pull(env, args.run, scope["tickets"], args.ticket).merge()
        store.observe(args.run, dict(kind="merge-notification", ticket=args.ticket, **merged))
        return merged
    if args.operation in ("inspect", "retry"):
        run = args.run.removeprefix(prefix)
        if not re.fullmatch("[0-9a-f]{64}", run):
            raise ValueError("Use a run ID or this environment's link")
        if args.operation == "retry":
            from tools.local_progress import retry

            retry(env, run, args.approve)
            return dict(run=run, link=prefix + run)
        view = store.inspect(run)
        request: JsonObject = view["request"] or {}
        selection = request.get("selection") if is_object(request) else None
        files: JsonObject = selection.get("files", {}) if is_object(selection) else {}
        receipt: JsonObject = view["receipt"] or {}
        if any(event["kind"] == "revoked" for event in view["observations"]):
            blocker = "Approval revoked."
            action = "Inspect private history before new work."
        elif view["request"] is None:
            blocker = "Missing submission request."
            if receipt == intake.reservation(run, True):
                action = "Preview and approve the same selection to complete the reservation."
            else:
                action = "Inspect private history. Do not resubmit or authorize Retry."
        elif not receipt:
            blocker = "Missing receipt."
            action = "Inspect private history. Do not resubmit or authorize Retry."
        elif not valid_request(env, request, receipt, run):
            blocker = "Conflicting private submission."
            action = "Inspect private history. Do not resubmit or authorize Retry."
        elif notices := [
            e
            for e in view["observations"]
            if e["kind"] == "blocked" and e["version"] == view["version"]
        ]:
            blocker = notices[-1]["reason"]
            action = notices[-1].get("next_action") or (
                "Inspect the prerequisite PRs and verified merges before requesting progress."
                if "prerequisite" in blocker.lower()
                else "Check the original selection and current authority before requesting progress."
            )
        elif pending := next(
            (
                ticket
                for ticket, node in receipt.get("issues", {}).items()
                if node.get("pending_notification")
            ),
            None,
        ):
            blocker = f"{pending} awaits notification confirmation."
            action = "Request progress to recheck the notification before dispatch."
            if scripted_ui(request, pending):
                action = f"Recheck with local progress --scripted {run} --jira-python PATH."
        elif receipt.get("stage") == "delivery":
            blockers = [node["blocker"] for node in receipt["issues"].values() if "blocker" in node]
            blocker = blockers[0]["reason"] if blockers else "Delivery pending."
            action = blockers[0]["needed"] if blockers else "Inspect current ticket activity."
            worker = selected(request)
            openshell = worker is not None and worker.openshell
            for ticket, node in receipt["issues"].items():
                if (
                    ticket == "ui"
                    and node.get("released")
                    and (openshell or scripted_ui(request, ticket))
                ):
                    status = node.get("status")
                    if status == "waiting":
                        blocker, action = node["blocker"]["reason"], node["blocker"]["needed"]
                    elif openshell and status == "failed":
                        blocker = f"{ticket} failed. {node['error']}"
                        action = "Inspect worker and provider history before any further action."
                    elif openshell and status == "running":
                        blocker = "OpenShell delivery in progress or interrupted."
                        action = "Inspect sandbox activity and service history before any further action."
                    elif openshell:
                        blocker = "Waiting for the next OpenShell delivery step."
                        action = "Request progress to continue the approved exercise."
                    elif status == "queued":
                        blocker = "Scripted UI needs explicit offline client opt-in."
                        action = f"Use local progress --scripted {run} --jira-python PATH."
                    else:
                        blocker = "Scripted UI activity uncertain."
                        action = "Inspect worker and provider history before any further action."
                    break
                if node["stage"] == "prerequisite":
                    missing = [
                        name for name, gate in node["gates"].items() if not gate.get("merge")
                    ]
                    blocker = f"{ticket} awaits prerequisite merges for {', '.join(missing)}."
                    action = (
                        f"Inspect the upstream work before simulating local merge {run} TICKET."
                    )
                    break
                if node["stage"] == "release":
                    blocker = f"{ticket} requires verified package installation after merge."
                    action = (
                        "Inspect the release condition. Local merges cannot prove installation."
                    )
                    break
        elif receipt.get("stage") == "queued":
            blocker = (
                "Queued. Automatic dispatch is paused."
                if env.paused.exists()
                else "Queued for validation."
            )
            action = "Inspect the saved selection before requesting progress."
        elif (
            receipt.get("stage") == "validate"
            and receipt.get("status") == "failed"
            and shutdown(view)[0]
        ):
            blocker = receipt["error"]
            action = f"Authorize Retry with agentworks local retry {run} --approve {receipt['execution']}"
        elif (
            receipt.get("stage") == "validate"
            and receipt.get("status") == "running"
            and not receipt.get("pending_notification")
        ):
            proof, blocker = shutdown(view)
            action = (
                "Request progress to reconcile the issue and check approval."
                if proof
                else "Inspect the claim. Wait for trusted activity evidence."
            )
        else:
            blocker = receipt.get("blocker") or receipt.get("error") or "Activity uncertain."
            action = "Check observations for the current execution before any replacement."
        return dict(
            run=run,
            link=prefix + run,
            **view,
            files={name: base64.b64decode(data).decode() for name, data in files.items()},
            blocker=blocker,
            next_action=action,
        )
    selection = capture(env, args)
    scope = preview(env, selection)
    if args.operation == "preview":
        return scope

    def approve() -> tuple[str, JsonObject]:
        if args.approve != scope["digest"]:
            raise ValueError(
                "Run local preview and approve the exact selection with --approve DIGEST"
            )
        from tools import local_daemon

        local_daemon.start(env)
        return candidate(env), destinations(env, selection)

    run = cli.automated(
        store, selection, approve, expected_destinations=destinations(env, selection)
    )
    if args.disconnect_after_dispatch:
        deadline = time.monotonic() + 4
        while not any(e["kind"] == "dispatch" for e in store.inspect(run)["progress"]):
            if time.monotonic() >= deadline:
                raise ValueError("No dispatch observed")
            time.sleep(0.02)
        raise SystemExit("Disconnected after validation dispatch")
    if args.disconnect:
        raise SystemExit("Disconnected after saving the submission")
    return dict(run=run, link=prefix + run)
