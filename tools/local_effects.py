"""A synthetic private run issue, persisted independently of Automated progress."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import Literal

from agentworks.contracts import JsonObject
from agentworks.notifications import match_issue, run_issue

from tools.local import Environment
from tools.local_run import Store, check_authority


class Changed(ValueError):
    """The provider no longer confirms the expected private run issue."""


class Pending(ValueError):
    """A later read may confirm the outcome of a lost reply."""


class Provider:
    """Local issue service. Only the investigator sees through a delayed read."""

    def __init__(self, env: Environment, run: str) -> None:
        self.path = env.root / "notifications.sqlite3"
        self.run = run
        self.destination = f"local://{env.identity}/issues"

    def connect(self) -> sqlite3.Connection:
        if self.path.is_symlink():
            raise ValueError("Refusing redirected notification service")
        db = sqlite3.connect(self.path)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS issues (
                number INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT UNIQUE, issue TEXT
            );
            CREATE TABLE IF NOT EXISTS attempts (run TEXT, execution TEXT);
            CREATE TABLE IF NOT EXISTS faults (run TEXT PRIMARY KEY, fault TEXT);
        """)
        return db

    def fault(self, fault: Literal["delay", "drop", "remove-after-read"] | None) -> None:
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO faults VALUES (?, ?)", (self.run, fault))

    def _fault(self, db: sqlite3.Connection) -> str | None:
        row = db.execute("SELECT fault FROM faults WHERE run=?", (self.run,)).fetchone()
        return row[0] if row else None

    def remove(self) -> None:
        """Simulate external removal. Retain the consumed idempotency key."""
        with closing(self.connect()) as db, db:
            db.execute("UPDATE issues SET issue=NULL WHERE run=?", (self.run,))

    def _issues(self, db: sqlite3.Connection) -> list[JsonObject]:
        return [
            dict(json.loads(data), number=number, html_url=f"{self.destination}/{number}")
            for number, data in db.execute(
                "SELECT number, issue FROM issues WHERE run=? AND issue IS NOT NULL", (self.run,)
            )
        ]

    def inspect(self) -> JsonObject:
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            attempts = db.execute(
                "SELECT execution FROM attempts WHERE run=? ORDER BY rowid", (self.run,)
            )
            return dict(attempts=[row[0] for row in attempts], issues=self._issues(db))

    def read(self) -> list[JsonObject]:
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            issues = self._issues(db)
            if (
                not issues
                and db.execute("SELECT 1 FROM issues WHERE run=?", (self.run,)).fetchone()
            ):
                raise Changed("Private run issue changed before use")
            if issues and self._fault(db) == "delay":
                raise Pending("Awaiting notification confirmation")
            removed = issues and self._fault(db) == "remove-after-read"
        if removed:
            self.remove()
        return issues

    def create(self, expected: JsonObject, execution: str) -> None:
        with closing(self.connect()) as db:
            with db:
                db.execute("INSERT INTO attempts VALUES (?, ?)", (self.run, execution))
            with db:
                fault = self._fault(db)
                if fault == "drop":
                    raise Pending("Lost notification reply")
                issue = dict(expected, execution=execution, user=dict(login="github-actions[bot]"))
                db.execute(
                    "INSERT INTO issues(run, issue) VALUES (?, ?) ON CONFLICT(run) DO NOTHING",
                    (self.run, json.dumps(issue)),
                )
            if fault == "delay":
                raise Pending("Lost notification reply")


def claimed(view: JsonObject, ticket: str, execution: str) -> bool:
    return any(
        event["kind"] == "claim"
        and event.get("ticket") == ticket
        and event.get("execution") == execution
        for event in view["progress"]
    )


def reconcile(env: Environment, run: str) -> JsonObject | None:
    """Reconcile even after revocation. Never authorize a new action from this evidence."""
    store = Store(env.database)
    provider = Provider(env, run)
    expected = run_issue(run, f"local://{env.identity}/runs/{run}")
    rows = provider.read()
    try:
        issue = match_issue(rows, expected, provider.destination)
    except ValueError as error:
        raise Changed(str(error)) from error
    if rows and issue is None:
        raise Changed("Issue creation uncertain. Inspect before Retry.")
    view = store.inspect(run)
    prior = [o for o in view["observations"] if o["kind"] == "notification"]
    if issue is None:
        if prior:
            raise Changed("Private run issue changed before use")
        return None
    if not claimed(view, "", issue["execution"]):
        raise Changed("Unknown notification owner")
    observation = dict(kind="notification", execution=issue["execution"], url=issue["html_url"])
    if any(o != observation for o in prior):
        raise Changed("Private run issue changed before use")
    if not prior:
        store.observe(run, observation)
    return observation


@dataclass(frozen=True, kw_only=True)
class Claim:
    run: str
    ticket: str
    execution: str

    def require_current(self, env: Environment) -> None:
        view = Store(env.database).inspect(self.run)
        root = view["receipt"]
        node = root.get("issues", {}).get(self.ticket, {}) if self.ticket else root
        if (
            node.get("execution") != self.execution
            or node.get("status") != "running"
            or not claimed(view, self.ticket, self.execution)
        ):
            raise ValueError("Attempt superseded")
        check_authority(env, view["request"])

    def prepare(self, env: Environment) -> None:
        issue = reconcile(env, self.run)
        self.require_current(env)
        if issue is None:
            if self.ticket:
                raise Changed("Missing private run issue")
            expected = run_issue(self.run, f"local://{env.identity}/runs/{self.run}")
            Provider(env, self.run).create(expected, self.execution)
            self.recheck(env)

    def recheck(self, env: Environment) -> None:
        self.require_current(env)
        require_issue(env, self.run)


def require_issue(env: Environment, run: str) -> None:
    if reconcile(env, run) is None:
        raise Changed("Private run issue changed before use")
