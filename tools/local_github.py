"""Exercise a small synthetic GitHub REST service with the installed gh client."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from tools import ROOT
from tools.local import Environment
from tools.local_https import isolate, serve

REPO = "local/source"
PREFIX = f"/api/v3/repos/{REPO}/"


def refs(local: Environment) -> dict[str, str]:
    raw = subprocess.check_output(
        ["git", "for-each-ref", "--format=%(refname:strip=2) %(objectname)", "refs/heads"],
        cwd=local.remote,
        env=local.env,
        timeout=5,
        text=True,
    )
    return dict(line.split(" ", 1) for line in raw.splitlines())


class Store:
    def __init__(self, local: Environment) -> None:
        self.local = local
        self.path = local.root / "github.json"
        if self.path.is_symlink():
            raise ValueError("Refusing redirected GitHub state")
        self.history: list[dict[str, Any]] = (
            json.loads(self.path.read_bytes()) if self.path.exists() else []
        )

    def save(self) -> None:
        with tempfile.NamedTemporaryFile(dir=self.local.root, delete=False) as pending:
            pending.write(json.dumps(self.history).encode())
        Path(pending.name).replace(self.path)

    def push(
        self, actor: str, branch: str, sha: str, expect: str | None, *, worktree: Path | None = None
    ) -> None:
        event = dict(
            method="push", actor=actor, branch=branch, sha=sha, expect=expect, outcome="pending"
        )
        self.history.append(event)
        self.save()

        def git(*args: str) -> str:
            return subprocess.check_output(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=staging,
                env=self.local.env | {"GIT_CONFIG_GLOBAL": "/dev/null"},
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
            ).strip()

        ref = f"refs/heads/{branch}"
        try:
            # A shared clone reads the source objects without inheriting local
            # configuration such as a pushInsteadOf redirect to another worktree.
            with tempfile.TemporaryDirectory(dir=self.local.root) as staging:
                source = self.local.source
                if worktree is not None:
                    common = git(
                        "-C",
                        str(worktree),
                        "rev-parse",
                        "--path-format=absolute",
                        "--git-common-dir",
                    )
                    if Path(common) != source / ".git":
                        raise ValueError("Unexpected source worktree")
                    source = worktree
                git("clone", "--bare", "--shared", "--template=", str(source), ".")
                if actor != "author" or branch == "main" or sha != git("rev-parse", "HEAD"):
                    raise ValueError(
                        "Expected author, a feature branch and the current source HEAD"
                    )
                git("check-ref-format", ref)
                if refs(self.local).get(branch) != expect:
                    raise ValueError("Remote branch changed")
                if expect:
                    git("merge-base", "--is-ancestor", expect, sha)
                git(
                    "push",
                    f"--force-with-lease={ref}:{expect or ''}",
                    str(self.local.remote),
                    f"{sha}:{ref}",
                )
        except (ValueError, subprocess.CalledProcessError):
            event["outcome"] = "rejected"
            self.save()
            raise
        event["outcome"] = "accepted"
        self.save()

    def pulls(self) -> dict[int, dict[str, Any]]:
        latest = {row["number"]: row for event in self.history if (row := event.get("pull"))}
        # Closed records and the original write evidence keep the observed head.
        heads = refs(self.local)
        for number, pull in latest.items():
            if pull["state"] == "open":
                head = pull["head"]
                latest[number] = pull | {"head": head | {"sha": heads.get(head["ref"])}}
        return latest

    def draft(self, actor: str, data: dict[str, Any]) -> dict[str, Any]:
        owner, separator, branch = data["head"].partition(":")
        if not separator:
            owner, branch = "local", data["head"]
        base = data["base"]
        heads = refs(self.local)
        if owner != "local" or base not in heads or data["draft"] is not True:
            raise ValueError("Expected local draft")
        pulls = self.pulls()
        if any(
            row["state"] == "open" and row["head"]["ref"] == branch and row["base"]["ref"] == base
            for row in pulls.values()
        ):
            raise ValueError("Duplicate draft")
        number = len(pulls) + 1
        return dict(
            number=number,
            html_url=f"https://github.com/{REPO}/pull/{number}",
            state="open",
            user=dict(login=actor),
            merged_at=None,
            auto_merge=None,
            draft=True,
            title=data["title"],
            body=data["body"],
            maintainer_can_modify=data.get("maintainer_can_modify", True),
            head=dict(ref=branch, sha=heads[branch], repo=dict(full_name=REPO)),
            base=dict(ref=base, repo=dict(full_name=REPO)),
        )

    def apply(
        self, method: str, path: str, actor: str, data: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        match method, path.removeprefix(PREFIX).split("/"), actor:
            case "POST", ["pulls"], "author":
                return "pull", self.draft(actor, data)
            case "PATCH", ["pulls", number], "author" if data == {"state": "closed"}:
                return "pull", self.pulls()[int(number)] | data
            case "POST", ["pulls", number, "reviews"], "reviewer":
                head = self.pulls()[int(number)]["head"]
                if data["event"] == "COMMENT" and head["sha"] and data["commit_id"] == head["sha"]:
                    return "review", dict(
                        user=dict(login=actor),
                        state="COMMENTED",
                        body=data["body"],
                        commit_id=head["sha"],
                    )
            case _:
                pass
        raise ValueError("Unknown operation")


def handler(store: Store, actor: str, drop: bool) -> type[BaseHTTPRequestHandler]:
    class API(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

        def reply(self, data: object, next_page: str = "") -> None:
            payload = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            if next_page:
                host = f"127.0.0.1:{self.connection.getsockname()[1]}"
                self.send_header("Link", f'<https://{host}{PREFIX}pulls?{next_page}>; rel="next"')
            self.end_headers()
            self.wfile.write(payload)

        def body(self) -> dict[str, Any]:
            if self.headers.get("Transfer-Encoding") == "chunked":
                data = bytearray()
                while size := int(self.rfile.readline(), 16):
                    data.extend(self.rfile.read(size))
                    if self.rfile.readline() != b"\r\n":
                        raise ValueError("Invalid chunk")
                if self.rfile.readline() != b"\r\n":
                    raise ValueError("Incomplete input")
                return json.loads(data)
            return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

        def do_POST(self) -> None:
            self.write()

        def do_PATCH(self) -> None:
            self.write()

        def write(self) -> None:
            nonlocal drop
            event: dict[str, Any] = dict(
                actor=actor, path=self.path, method=self.command, outcome="pending"
            )
            store.history.append(event)
            store.save()
            try:
                data = self.body()
                event["fields"] = data
                kind, row = store.apply(self.command, self.path, actor, data)
            except (ValueError, TypeError, KeyError, AttributeError):
                event.update(outcome="rejected")
                store.save()
                self.send_error(422)
                return
            event[kind] = row
            event.update(outcome="accepted", dropped=drop)
            store.save()
            if drop:
                drop = False
                self.close_connection = True
                return
            self.reply(row)

        def list_pulls(self) -> None:
            query = dict(parse_qsl(urlsplit(self.path).query))
            state, head = query.get("state", "open"), query.get("head")
            try:
                page = int(query.get("page", "1"))
            except ValueError:
                page = 0
            if page < 1 or state not in {"open", "closed", "all"}:
                self.send_error(422)
                return
            rows = [
                row
                for row in reversed(store.pulls().values())
                if state in {"all", row["state"]} and head in {None, "local:" + row["head"]["ref"]}
            ]
            # One result per page to exercise real Link traversal with small histories.
            more = urlencode(query | {"page": str(page + 1)}) if page < len(rows) else ""
            self.reply(rows[page - 1 : page], more)

        def do_GET(self) -> None:
            path = unquote(urlsplit(self.path).path)
            if path == "/api/v3/user":
                self.reply(dict(login=actor))
            elif path.startswith(prefix := PREFIX + "git/matching-refs/heads/"):
                self.reply(
                    [
                        dict(ref="refs/heads/" + branch, object=dict(sha=sha))
                        for branch, sha in refs(store.local).items()
                        if branch.startswith(path.removeprefix(prefix))
                    ]
                )
            elif path == PREFIX + "pulls":
                self.list_pulls()
            elif path.startswith(PREFIX + "issues/"):
                number, _, suffix = path.removeprefix(PREFIX + "issues/").partition("/")
                if suffix == "comments" and number.isdigit() and int(number) in store.pulls():
                    # The local service has no issue comment writers.
                    self.reply([])
                else:
                    self.send_error(404)
            elif path.startswith(PREFIX + "pulls/"):
                number, _, suffix = path.removeprefix(PREFIX + "pulls/").partition("/")
                if not number.isdigit() or not (row := store.pulls().get(int(number))):
                    self.send_error(404)
                elif suffix == "reviews":
                    self.reply(
                        [
                            event["review"]
                            for event in store.history
                            if "review" in event and event["path"] == path
                        ]
                    )
                elif not suffix:
                    self.reply(row)
                else:
                    self.send_error(404)
            else:
                self.send_error(404)

    return API


@contextmanager
def github_client(
    store: Store, actor: str, drop: bool = False
) -> Generator[dict[str, str], None, None]:
    with (
        serve(handler(store, actor, drop)) as (host, cert),
        tempfile.TemporaryDirectory() as home,
    ):
        client = store.local.env | dict(
            HOME=home,
            GH_ENTERPRISE_TOKEN="synthetic-" + actor,
            GH_HOST=host,
            SSL_CERT_FILE=cert,
            GH_NO_UPDATE_NOTIFIER="1",
            GH_PROMPT_DISABLED="1",
        )
        yield client


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actor", choices=["author", "reader", "reviewer"], default="author")
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser("history")
    commands.add_parser("status")
    push = commands.add_parser(
        "push", help="Publish the tested source HEAD to a local feature branch"
    )
    push.add_argument("branch")
    push.add_argument("sha")
    push.add_argument("--expect", help="Require this remote SHA before a fast-forward")
    recover = commands.add_parser("reconcile", help="Check draft history with the active candidate")
    recover.add_argument("branch")
    recover.add_argument("sha")
    api = commands.add_parser("api")
    api.add_argument("-X", choices=["GET", "POST", "PATCH"], default="GET")
    api.add_argument("--drop-draft-reply", action="store_true")
    parser.set_defaults(drop_draft_reply=False)
    api.add_argument("--paginate", action="store_true")
    api.add_argument("--slurp", action="store_true")
    api.add_argument("endpoint")
    args = parser.parse_args()
    if args.command == "api":
        if args.endpoint != "user" and not args.endpoint.startswith(f"repos/{REPO}/"):
            parser.error("Expected a local API path")
        if args.drop_draft_reply and (args.X != "POST" or args.endpoint != f"repos/{REPO}/pulls"):
            parser.error("Use --drop-draft-reply only for draft creation")
    local = Environment(ROOT)
    with local.locked():
        if args.command == "history" and local.root.exists():
            print(json.dumps(Store(local).history, indent=2))
            return 0
        local.require_ready()
        store = Store(local)
        if args.command == "push":
            store.push(args.actor, args.branch, args.sha, args.expect)
            return 0
        with github_client(store, args.actor, args.drop_draft_reply) as client:
            home = client["HOME"]
            if args.command == "status":
                version = subprocess.check_output(
                    ["gh", "version"], cwd=home, env=client, text=True, timeout=5
                )
                print(
                    json.dumps(
                        dict(
                            client=version.splitlines()[0],
                            service="synthetic",
                            repository=REPO,
                            actor=args.actor,
                        )
                    )
                )
                return 0
            if args.command == "reconcile":
                sys.path.insert(0, str(local.candidate / "automation"))
                from agentworks.roles import publication_history

                os.environ.clear()
                os.environ.update(client)
                permission = dict(
                    push_target=REPO,
                    target=REPO,
                    branch=args.branch,
                    base="main",
                    tested=args.sha,
                    expected=None,
                    operation="draft",
                    pr=None,
                )
                head, match = publication_history(["timeout", "10"], permission)
                print(json.dumps(dict(head=head, draft=match["html_url"] if match else None)))
                return 0
            command = ["gh", "api", args.endpoint, "-X", args.X]
            if args.paginate:
                command.append("--paginate")
            if args.slurp:
                command.append("--slurp")
            if args.X != "GET":
                command.extend(["--input", "-"])
            return subprocess.run(command, cwd=home, timeout=10, env=client).returncode


if __name__ == "__main__":
    isolate("tools.local_github")
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from exc
