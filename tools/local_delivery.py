"""One fixed Automated exercise on a trusted disposable checkout."""

import copy
import json
import os
import shutil
import signal
import subprocess
import tempfile
from argparse import Namespace
from pathlib import Path

from agentworks import git_transfer, roles
from agentworks.contracts import JsonObject

from tools import local_codex, local_dependencies, local_effects
from tools.local import Environment
from tools.local_github import Store as GitHub
from tools.local_github import github_client
from tools.local_jira import Jira, timeout
from tools.local_run import Store, check_authority

PLAN = "Simulate API and data merges. Fix ENG-1, link its draft and comment on the tested change.\n"
UI: JsonObject = dict(
    id="ui",
    type="Bug",
    key="ENG-1",
    verified=True,
    title="Show the page count",
    outcome="Add page.txt containing Page 1 of 2",
    pr="Display pagination",
    branch="fix/pages",
    depends_on=["merge:api", "merge:data"],
    required_checks=["check page.txt"],
    target="local/source",
    push_target="local/source",
    base="main",
)


def scope(env: Environment, run: str) -> JsonObject:
    request = Store(env.database).inspect(run)["request"]
    if not request or request["selection"].get("tickets") != "delivery.json":
        raise ValueError("Select an approved delivery.json exercise")
    preview = check_authority(env, request)
    validate_scope(preview, run)
    return preview


def validate_scope(preview: JsonObject, run: str) -> None:
    if (
        preview["digest"] != run
        or preview["plans"] != ["plan.md"]
        or set(preview["files"]) != {"plan.md", "delivery.json"}
        or preview["files"]["plan.md"] != PLAN
        or preview["tickets"]
        != [
            *[
                dict(
                    id=name,
                    type="Task",
                    title="Local change",
                    outcome="Deliver the approved plan",
                    target="local/source",
                    pr=name,
                    base="main",
                    push_target="local/source",
                    required_checks=[],
                    depends_on=[],
                )
                for name in ("api", "data")
            ],
            UI,
        ]
    ):
        raise ValueError("Expected the exact scripted page count exercise")


def configure(env: Environment, run: str | None, python: Path | None) -> None:
    if (
        not run
        or not python
        or not python.is_absolute()
        or not python.is_file()
        or not os.access(python, os.X_OK)
    ):
        raise ValueError("Use --scripted RUN and an absolute --jira-python adapter interpreter")
    scope(env, run)
    codex = shutil.which("codex")
    if not codex or not shutil.which("gh", path=os.defpath):
        raise ValueError("Scripted progress requires installed gh and Codex")
    env.scripted = dict(run=run, python=str(python), codex=str(Path(codex).absolute()))


def report(env: Environment, run: str) -> JsonObject:
    saved = Store(env.database).inspect(run)
    clients: JsonObject = {}
    for event in saved["observations"]:
        if event["kind"] == "codex":
            clients.update(codex=event["client"], jira=event["adapter"])
        if event["kind"] == "gh":
            clients.update(gh=event["client"])
    return dict(
        mode="reduced",
        full_local="blocked",
        observed_clients=clients,
        unavailable=["Docker", "OpenShell"],
        unverified=["hosted", "sandbox enforcement", "private worker transfer", "inference"],
        substitutions=[
            "synthetic validation and prerequisite merges",
            "local scheduling and synthetic identity",
            "scripted Linux processes sharing a Git checkout",
            "fixed Codex responses",
            "loopback GitHub and Jira",
        ],
    )


def check_change(repo: Path, start: str, head: str, identity: str) -> None:
    """Check the committed effect independently of the tool or worker's success claim."""

    def read(*args: str) -> str:
        return git_transfer.git(repo, *args).decode().strip()

    if (
        read("rev-parse", UI["branch"]) != head
        or read("show", "-s", "--format=%P", head) != start
        or read("diff", "--name-status", start, head) != "A\tpage.txt"
        or read("ls-tree", head, "page.txt").split()[0] != "100644"
        or read("show", "-s", "--format=%B", head)
        != "ENG-1 Show the page count\n\nCo-authored with agentworks AI agents"
        + f"\n\nSigned-off-by: Local Developer <{identity}>"
        or git_transfer.git(repo, "show", head + ":page.txt") != b"Page 1 of 2\n"
    ):
        raise ValueError("Expected one tested page count commit on the latest merge")


class Delivery:
    def __init__(self, task: JsonObject) -> None:
        self.env = Environment(Path(task["worktree"]), inherited_lease=task["lease"])
        self.clients = task["clients"]
        self.run = self.clients["run"]
        self.tree = self.env.root / "pages"
        self.execution = task["identity"]["execution"]
        self.store = Store(self.env.database)
        self.node = self.store.inspect(self.run)["receipt"]["issues"]["ui"]

    def check(self) -> None:
        preview = scope(self.env, self.run)
        local_effects.Claim(run=self.run, ticket="ui", execution=self.execution).recheck(self.env)
        if (
            self.node != self.store.inspect(self.run)["receipt"]["issues"]["ui"]
            or self.node["item"] != UI
            or not self.node.get("released")
            or self.node.get("dispatched") != self.execution
        ):
            raise ValueError("Unexpected UI dispatch")
        local_dependencies.require_current(self.env, self.node, preview["tickets"])

    def git(self, *args: str) -> str:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", *args],
            env=self.env.env,
            cwd=self.env.source,
            timeout=10,
            text=True,
            stderr=subprocess.PIPE,
        ).strip()

    def jira(self, operation: str, value: str | None = None) -> JsonObject:
        self.check()
        drop = operation == "link" and (self.env.root / "drop-link-reply").is_file()
        issue = Jira(self.env).run(
            Namespace(
                operation=operation,
                target=UI["key"],
                value=value,
                python=self.clients["python"],
                fault="drop" if drop else None,
            )
        )
        if (
            issue["summary"] != UI["title"]
            or issue["type"] != UI["type"]
            or issue["assignee"] != "developer"
        ):
            raise ValueError("Confirm ENG-1 and its developer assignment")
        return issue

    def new_issue(self) -> JsonObject:
        issue = self.jira("get")
        if issue["status"] != "Open" or issue["links"]:
            raise ValueError("Confirm a new open exercise")
        return issue

    def base_head(self) -> str:
        return self.git("ls-remote", "origin", "refs/heads/main").split()[0]

    def implement(self) -> JsonObject:
        issue = self.new_issue()
        start = self.base_head()
        self.git("fetch", "--no-tags", "origin", "main")
        self.git("worktree", "add", "-b", UI["branch"], str(self.tree), start)
        workspace = copy.copy(self.env)
        workspace.source = self.tree
        turn = local_codex.ScriptedTurn(
            UI["outcome"], "set -C; printf 'Page 1 of 2\\n' > page.txt", "Scripted page count"
        )
        evidence = Path(tempfile.mkdtemp(dir=self.env.root, prefix="codex-"))
        result: JsonObject = {}
        os.environ["PATH"] = str(Path(self.clients["codex"]).parent) + os.pathsep + os.defpath
        self.check()
        local_codex.exercise(
            workspace,
            evidence,
            Namespace(operation="start", session=None, timeout=20, hold=False),
            result,
            turn,
        )
        self.store.observe(
            self.run,
            dict(
                kind="codex",
                execution=self.execution,
                client=result["client"],
                pid=result["pid"],
                session=result["session"],
                termination=result["termination"],
                interfaces=result["interfaces"],
                adapter=issue["client"],
            ),
        )
        self.check()
        self.git("-C", str(self.tree), "add", "page.txt")
        self.git(
            "-C",
            str(self.tree),
            "commit",
            "-s",
            "-m",
            "ENG-1 Show the page count",
            "-m",
            "Co-authored with agentworks AI agents",
        )
        head = self.git("rev-parse", UI["branch"])
        return self.complete(self.env.source, start, head)

    def complete(self, repo: Path, start: str, head: str) -> JsonObject:
        check_change(repo, start, head, self.env.identity)
        changed = self.jira("transition", "In Progress")
        return dict(
            key=UI["key"],
            start=start,
            tested=head,
            status=changed["status"],
            checks={"check page.txt": "passed"},
            branch=UI["branch"],
            base="main",
            destination=UI["target"],
            push_target=UI["push_target"],
            push_remote="origin",
            before="page.txt missing",
            after="Page 1 of 2",
            cause="No page count",
            correction=UI["outcome"],
            regression="check page.txt",
        )

    def verify(self, repo: Path | None = None) -> JsonObject:
        self.check()
        change = self.node["implementation"]
        start, head = change["start"], change["tested"]
        if self.base_head() != start:
            raise ValueError("Expected the latest prerequisite merge")
        check_change(repo or self.env.source, start, head, self.env.identity)
        return dict(
            key=UI["key"],
            start=head,
            tested=head,
            checks={"check page.txt": "passed"},
            documentation="Synthetic text fixture",
            findings="Only the approved page count was added",
            findings_verified=True,
            disclosure_verified=True,
            commits_verified=True,
            full_diff_verified=True,
        )

    def accept_implementation(
        self, repo: Path, start: str, head: str, client: JsonObject
    ) -> JsonObject:
        issue = self.new_issue()
        self.store.observe(
            self.run,
            dict(kind="codex", execution=self.execution, adapter=issue["client"], **client),
        )
        return self.complete(repo, start, head)

    @property
    def implementation_start(self) -> str:
        return self.node["implementation"]["start"]

    def confirm_transfer(self, destination: Path, source: str, publisher: str) -> None:
        verified = self.verify(destination)
        self.store.observe(
            self.run,
            dict(
                kind="transfer",
                execution=self.execution,
                source=source,
                publisher=publisher,
                tested=verified["tested"],
                tree=self.git("-C", str(destination), "rev-parse", "HEAD^{tree}"),
            ),
        )

    def publish_transfer(self, destination: Path) -> JsonObject:
        self.git("fetch", "--no-tags", str(destination), UI["branch"])
        self.git("worktree", "add", "-b", UI["branch"], str(self.tree), "FETCH_HEAD")
        return self.publish()

    def publication(
        self, github: GitHub, head: str, url: str | None = None
    ) -> tuple[str | None, JsonObject | None]:
        with github_client(github, "reader") as client:
            os.environ.clear()
            os.environ.update(client)
            try:
                return roles.publication_history(
                    ["timeout", "10"],
                    dict(**UI, tested=head, expected=None, operation="draft") | {"pr": url},
                )
            finally:
                os.environ.clear()
                os.environ.update(self.env.env)

    def post(self, github: GitHub, actor: str, path: str, payload: JsonObject) -> JsonObject:
        self.check()
        drop = payload.get("draft") is True and (self.env.root / "drop-draft-reply").is_file()
        with github_client(github, actor, drop=drop) as client:
            raw = subprocess.check_output(
                ["gh", "api", "repos/local/source/pulls" + path, "-X", "POST", "--input", "-"],
                input=json.dumps(payload).encode(),
                env=client,
                cwd=client["HOME"],
                timeout=10,
            )
        return json.loads(raw)

    def publish(self) -> JsonObject:
        checked = self.verify()
        head = checked["tested"]
        issue = self.jira("get")
        github = GitHub(self.env)
        if (
            issue["status"] != "In Progress"
            or issue["links"]
            or github.history
            or self.publication(github, head) != (None, None)
        ):
            raise ValueError("Confirm a fresh local destination and assigned issue")
        version = subprocess.check_output(
            ["gh", "version"], cwd=self.env.home, env=self.env.env, timeout=5, text=True
        )
        self.store.observe(
            self.run, dict(kind="gh", execution=self.execution, client=version.splitlines()[0])
        )
        self.verify()
        github.push("author", UI["branch"], head, None, worktree=self.tree)
        if self.publication(github, head) != (head, None):
            raise ValueError("Check the published branch before creating a draft")
        body = "ENG-1. Co-authored with agentworks AI agents. Scripted local exercise."
        pr = self.post(
            github,
            "author",
            "",
            dict(
                head="local:" + UI["branch"],
                base="main",
                title=UI["pr"],
                body=body,
                draft=True,
                maintainer_can_modify=False,
            ),
        )
        url = pr["html_url"]
        _, remote = self.publication(github, head, url)
        if remote != pr or pr["body"] != body or pr["title"] != UI["pr"] or not pr["draft"]:
            raise ValueError("Check the published draft")
        if self.jira("link", url)["links"] != [url]:
            raise ValueError("Check the Jira link")
        return dict(
            key=UI["key"],
            tested=head,
            head=head,
            checks=checked["checks"],
            branch=UI["branch"],
            base="main",
            destination=UI["target"],
            push_target=UI["push_target"],
            push_remote="origin",
            pr=url,
            jira_link_verified=True,
            draft_verified=True,
            disclosure_verified=True,
        )

    def review(self) -> JsonObject:
        head = self.verify()["tested"]
        url = self.node["draft"]["pr"]
        issue = self.jira("get")
        github = GitHub(self.env)
        _, pr = self.publication(github, head, url)
        if (
            not pr
            or not pr["draft"]
            or issue["links"] != [url]
            or issue["status"] != "In Progress"
            or self.node["draft"]["tested"] != head
            or any("review" in row for row in github.history)
        ):
            raise ValueError("Check the current draft and issue before review")
        review = self.post(
            github,
            "reviewer",
            f"/{pr['number']}/reviews",
            dict(
                commit_id=head,
                body="Scripted check verified the single page count addition.",
                event="COMMENT",
            ),
        )
        if review["commit_id"] != head or review["state"] != "COMMENTED":
            raise ValueError("Confirm the review on the tested head")
        return dict(
            reason=f"Scripted review posted on {url}. Awaiting developer decision.",
            needed="Developer retains final review, merge and issue closure.",
            affected=["ui"],
        )


def perform(task: JsonObject) -> None:
    local_codex.isolate()
    signal.signal(signal.SIGALRM, timeout)
    worker = Delivery(task)
    result = task["identity"]
    stage = result["stage"]
    if stage == "review":
        result.update(outcome="wait", evidence=worker.review())
        return
    action = {"implement": worker.implement, "verify": worker.verify, "draft": worker.publish}[
        stage
    ]
    result.update(outcome="complete", evidence=action())
