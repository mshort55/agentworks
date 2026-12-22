"""Scripted Guided participant for the disposable API and documentation exercise."""

import argparse
import hashlib
import json
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from tools import ROOT
from tools.guided_transport import DESTINATION, GuidedEnvironment, install
from tools.local import Environment
from tools.local_github import REPO, Store, github_client
from tools.local_https import isolate
from tools.local_jira import Jira, timeout

type Record = dict[str, Any]

CREDIT = "Co-authored with agentworks AI agents"
API = {
    "pages.py": "def pages(total, size):\n    return (total + size - 1) // size\n",
    "test_pages.py": "from pages import pages\n\nassert pages(11, 10) == 2\nassert pages(0, 10) == 0\n",
}
DOCS = {"pages.md": "Round partial pages up. Eleven items at ten per page need two pages.\n"}


def digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class Session:
    def __init__(self, local: Environment, python: Path) -> None:
        self.local = local
        self.python = python
        self.receipt = local.root / "guided.json"
        if self.receipt.is_symlink():
            raise ValueError("Refusing redirected Guided state")

    def jira(
        self, operation: str, key: str, value: str | None = None, *, drop: bool = False
    ) -> Record:
        return Jira(self.local).run(
            argparse.Namespace(
                operation=operation,
                target=key,
                value=value,
                python=self.python,
                fault="drop" if drop else None,
            )
        )

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=cwd,
            env=self.local.env,
            stderr=subprocess.PIPE,
            timeout=10,
            text=True,
        ).strip()

    def preview(self, api: str, docs: str) -> Record:
        work: list[Record] = []
        owners: Record = {}
        for key, title, branch, files, check in (
            (api, "Round page counts up", "fix/api", API, "python -BS test_pages.py"),
            (docs, "Document pagination", "docs/pages", DOCS, "git diff --check main HEAD"),
        ):
            if not re.fullmatch(r"ENG-[1-9][0-9]*", key):
                raise ValueError("Use a local ENG issue key")
            issue = self.jira("get", key)
            if issue["summary"] != title or issue["type"] != "Bug" or issue["status"] != "Open":
                raise ValueError("Confirm the matching open Bug")
            operations = ["In Progress"]
            owners[key] = issue["assignee"]
            if key == api:
                operations.insert(0, "Assign if unassigned")
            work.append(
                dict(
                    issue=key, title=title, jira=operations, branch=branch, files=files, check=check
                )
            )
        plan = dict(
            work=work,
            source=REPO,
            base="main",
            start=self.git(self.local.source, "rev-parse", "main"),
            destination=DESTINATION,
            commits="One local commit per eligible issue",
        )
        return plan | dict(digest=digest(plan), assignees=owners)

    def helper(
        self,
        tree: Path,
        change: Record,
        *args: str,
        drop: bool = False,
        script_name: str = "publish.py",
    ) -> Record:
        script = self.local.candidate / "skills/agentworks-guided" / script_name
        with tempfile.TemporaryDirectory() as directory:
            install(Path(directory))
            result = subprocess.run(
                [sys.executable, "-BS", str(script), *args],
                input=json.dumps(change),
                cwd=tree,
                env=self.local.env | dict(PATH=directory, DROP_DRAFT="1" if drop else "0"),
                text=True,
                capture_output=True,
                timeout=15,
            )
        if result.returncode:
            raise ValueError(result.stderr.strip())
        return json.loads(result.stdout)

    def publish(self, key: str, action: str, approval: str, drop: bool) -> Record:
        saved = json.loads(self.receipt.read_bytes())
        for proposal in saved["ready"]:
            if proposal["change"]["issue"] != key:
                continue
            if approval != proposal["push_digest" if action == "push" else "digest"]:
                raise ValueError("Obtain fresh approval for this preview and action")
            if action == "draft":
                current = self.helper(self.local.root / key, proposal["change"], "preview")
                if current["digest"] != approval:
                    raise ValueError("Obtain fresh approval for this preview")
                decision = self.local.root / f"{key}.approval"
                if decision.exists() or decision.is_symlink():
                    raise ValueError("Reconcile the previous decision by PR URL")
                with decision.open("x") as output:
                    json.dump(
                        dict(
                            approval=approval,
                            work=hashlib.sha256(self.receipt.read_bytes()).hexdigest(),
                        ),
                        output,
                    )
            return self.helper(
                self.local.root / key, proposal["change"], action, approval, drop=drop
            )
        raise ValueError("No matching preview")

    def resume(self, url: str, review: bool, drop: bool) -> Record:
        if not re.fullmatch(f"https://github[.]com/{REPO}/pull/[1-9][0-9]*", url):
            raise ValueError("Confirm the PR URL and target")
        for proposal in json.loads(self.receipt.read_bytes())["ready"]:
            change = proposal["change"]
            key = change["issue"]
            decision = self.local.root / f"{key}.approval"
            if decision.is_symlink() or not decision.exists():
                continue
            approved = json.loads(decision.read_bytes())
            branch = change["branch"]
            with github_client(Store(self.local), "author") as env:
                pages = json.loads(
                    subprocess.check_output(
                        [
                            "gh",
                            "api",
                            f"repos/{REPO}/pulls",
                            "-X",
                            "GET",
                            "-f",
                            f"head=local:{branch}",
                            "-f",
                            "state=all",
                            "--paginate",
                            "--slurp",
                        ],
                        cwd=env["HOME"],
                        env=env,
                        timeout=10,
                    )
                )
            matches = [row for page in pages for row in page]
            if not any(row["html_url"] == url for row in matches):
                continue
            if len(matches) != 1:
                raise ValueError("Ambiguous draft history")
            pr = matches[0]
            if pr["title"] != change["title"] or pr["body"] != change["body"]:
                raise ValueError("Confirm changed PR text")
            tree = self.local.root / key
            preview = self.helper(tree, change, "preview")
            if approved["approval"] != preview["digest"]:
                raise ValueError("Obtain fresh publication approval")
            issue = self.jira("get", key)
            if issue["status"] != "In Progress" or issue["assignee"] != "developer":
                raise ValueError("Confirm the open issue and assignment")
            context = dict(change, approved={str(self.receipt): approved["work"]})
            checked = self.helper(tree, context, url, script_name="resume.py")
            if checked["next"] != "pair" or checked["head"] != change["head"]:
                raise ValueError("Confirm open draft, approval, target and tested head")
            if review:
                if url not in issue["links"]:
                    raise ValueError("Confirm Jira link before review")
                return checked | dict(
                    url=url, issue=key, reserved=["final review", "merge", "issue closure"]
                )
            if url not in issue["links"]:
                self.jira("link", key, url, drop=drop)
            if url not in self.jira("get", key)["links"]:
                raise ValueError("Confirm Jira link")
            return dict(url=url, issue=key, head=checked["head"], next="independent review")
        raise ValueError("Confirm publication approval for this URL")

    def implement(self, item: Record, start: str) -> Record:
        key, branch = item["issue"], item["branch"]
        tree = self.local.root / key
        self.git(self.local.source, "worktree", "add", "-b", branch, str(tree), start)
        for filename, content in item["files"].items():
            (tree / filename).write_text(content)
        self.git(tree, "add", *item["files"])
        self.git(tree, "commit", "-s", "-m", item["title"], "-m", f"Jira: {key}\n{CREDIT}")
        head = self.git(tree, "rev-parse", "HEAD")
        check = item["check"]
        if branch == "fix/api":
            subprocess.run(
                [sys.executable, "-B", "-S", "test_pages.py"],
                check=True,
                cwd=tree,
                env=self.local.env,
                timeout=5,
            )
            documentation = "Separate documentation change"
        else:
            self.git(tree, "diff", "--check", "main", "HEAD")
            documentation = "Updated pages.md"
        change = dict(
            issue=key,
            children=[],
            source=REPO,
            target=REPO,
            remote="guided",
            branch=branch,
            base="main",
            start=start,
            head=head,
            title=item["title"],
            body=f"{CREDIT}.\n\n{item['title']}\nhttps://jira.invalid/browse/{key}",
            signing=False,
            checks={check: 0},
            documentation=documentation,
        )
        return self.helper(tree, change, "preview") | dict(
            follow_up="Draft, Jira link and independent review. Developer retains final review, merge and issue closure."
        )

    def work(self, plan: Record, approval: str) -> Record:
        if approval != plan["digest"]:
            raise ValueError("Obtain fresh work approval")
        if self.receipt.exists():
            raise ValueError("Inspect the previous work session")
        self.git(self.local.source, "remote", "add", "guided", DESTINATION)
        ready: list[Record] = []
        blocked: dict[str, str] = {}
        for item in plan["work"]:
            key = item["issue"]
            owner = plan["assignees"][key]
            if owner is None and "Assign if unassigned" in item["jira"]:
                owner = self.jira("assign", key)["assignee"]
            if owner != "developer":
                blocked[key] = f"Assigned to {owner}" if owner else "Confirm assignment"
                continue
            self.jira("transition", key, "In Progress")
            ready.append(self.implement(item, plan["start"]))
        result = dict(plan=plan, ready=ready, blocked=blocked)
        with self.receipt.open("x") as output:
            json.dump(result, output)
        return result


def main() -> Record:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("preview", "work"):
        command = commands.add_parser(action)
        command.add_argument("api")
        command.add_argument("docs")
        if action == "work":
            command.add_argument("approval")
    for action in ("push", "draft"):
        command = commands.add_parser(action)
        command.add_argument("key")
        command.add_argument("approval")
        if action == "draft":
            command.add_argument("--drop-draft-reply", action="store_true")
    parser.set_defaults(drop_draft_reply=False)
    resume = commands.add_parser("resume")
    resume.add_argument("url")
    resume.add_argument("--drop-link-reply", action="store_true")
    commands.add_parser("review").add_argument("url")
    parser.set_defaults(drop_link_reply=False)
    args = parser.parse_args()
    signal.signal(signal.SIGALRM, timeout)
    local = GuidedEnvironment(ROOT)
    with local.locked():
        local.require_ready()
        sys.path.insert(0, str(local.candidate / "automation"))
        session = Session(local, args.python.absolute())
        if args.action in ("push", "draft"):
            return session.publish(args.key, args.action, args.approval, args.drop_draft_reply)
        if args.action in ("resume", "review"):
            return session.resume(args.url, args.action == "review", args.drop_link_reply)
        plan = session.preview(args.api, args.docs)
        return plan if args.action == "preview" else session.work(plan, args.approval)


if __name__ == "__main__":
    isolate("tools.local_guided")
    try:
        print(json.dumps(main(), indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from exc
