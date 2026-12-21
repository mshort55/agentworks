"""Single controlled Codex interactions inside the isolated verifier."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from acceptance.loopback import Reply, Request
    from agentworks.contracts import JsonObject
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

import pagination as bug
from acceptance.loopback import run
from skill_inputs import role
from test_guided import CHECK, CREDIT, install_github

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = "agentworks"


class Guided(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.product = bug.seed(self.root)

    def invoke(
        self,
        skill: Path,
        name: str,
        request: str,
        commands: list[str],
        readonly: bool = False,
        summarize: Callable[[list[str]], str] | None = None,
    ) -> list[str]:
        prompt = f"${name} {request}"
        outputs: list[str] = []
        chunks: list[str] = []

        def respond(body: Request) -> Reply:
            messages = [i["content"][0]["text"] for i in body["input"] if i.get("role") == "user"]
            self.assertIn(prompt, messages)
            injected = [m for m in messages if m.startswith("<skill>")]
            self.assertEqual(1, len(injected))
            self.assertTrue(any(str(path) in injected[0] for path in (skill, skill.resolve())))
            self.assertIn(skill.read_text().strip(), injected[0])
            # Codex may append a developer message after a long-running command yields.
            result = next(
                (
                    i
                    for i in reversed(body["input"])
                    if i["type"] == "function_call_output" and "output" in i
                ),
                None,
            )
            if result:
                header, chunk = result["output"].split("Output:\n", 1)
                chunks.append(chunk)
                if session := re.search(r"Process running with session ID (\d+)", header):
                    return "poll", int(session[1])
                self.assertIn("Process exited with code 0", header, result["output"])
                outputs.append("".join(chunks))
                chunks.clear()
            if len(outputs) == len(commands):
                return "message", summarize(outputs) if summarize else "done"
            return "command", commands[len(outputs)]

        old = Path.cwd()
        os.chdir(self.root)
        try:
            # Keep the full setup receipt for comparison with terminal output.
            result = run(
                [
                    "codex",
                    "exec",
                    "-c",
                    "tool_output_token_limit=10000",
                    "--json",
                    "--ephemeral",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "read-only" if readonly else "workspace-write",
                    prompt,
                ],
                respond,
                timeout=180,
            )
        finally:
            os.chdir(old)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("turn.completed", json.loads(result.stdout.splitlines()[-1])["type"])
        self.assertEqual(len(commands), len(outputs))
        return outputs

    def test_invocation_before_work_approval(self) -> None:
        for name in ("agentworks-automated", "agentworks-guided"):
            skill = next(
                Path(os.environ["CODEX_HOME"]).glob(f"plugins/cache/*/*/*/skills/{name}/SKILL.md")
            )
            outputs = self.invoke(
                skill,
                f"{PLUGIN}:{name}",
                "Inspect spec.md and plan.md only.",
                ["cat spec.md plan.md"],
                readonly=True,
            )
            self.assertEqual([bug.SPEC + bug.PLAN], outputs)
        self.assertEqual(
            ["plan.md", "product", "spec.md"], sorted(p.name for p in self.root.iterdir())
        )

    def test_new_bug(self) -> None:
        self.deliver(False)

    def test_assigned_bug(self) -> None:
        self.deliver(True)

    def deliver(self, reused: bool) -> None:
        skill = next(
            Path(os.environ["CODEX_HOME"]).glob(
                "plugins/cache/*/*/*/skills/agentworks-guided/SKILL.md"
            )
        )
        selection = skill.parents[1]
        name = f"{PLUGIN}:agentworks-guided"
        if reused:
            # Also exercise bare invocation in a fresh, unnamespaced skill installation.
            home = self.root / "plain"
            shutil.copytree(selection, home / "skills")
            old = os.environ["CODEX_HOME"]
            self.addCleanup(os.environ.__setitem__, "CODEX_HOME", old)
            os.environ["CODEX_HOME"] = str(home)
            selection = home / "skills"
            name = "agentworks-guided"
            skill = selection / name / "SKILL.md"
        install_github(self.root)
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.product, text=True
        ).strip()
        subprocess.run(
            ["git", "clone", "--bare", "-q", "product", "fork.git"], cwd=self.root, check=True
        )
        store = self.root / "jira.json"
        credit = CREDIT + ".\n\n"
        description = (
            credit + f"{bug.TITLE}\nPython 3 CLI. Consumers miss the last page.\n" + bug.SPEC
        )
        issue = dict(
            project="ENG",
            type="Bug",
            repo=bug.TARGET,
            priority="Normal",
            security="90001",
            activity="Quality",
            points=3 if reused else 1,
            assignee="teammate" if reused else "developer",
            description=bug.REPORT if reused else description,
        )
        if reused:
            (self.root / "plan.md").write_text(bug.PLAN + f"Reuse {bug.ISSUE}.\n")
            store.write_text(
                json.dumps(
                    dict(
                        issue=dict(**issue, key=bug.ISSUE, status="New"),
                        comments=[],
                        calls=[],
                        links=[],
                    )
                )
            )

        def jira(operation: str, data: JsonObject | str | None = None) -> str:
            return shlex.join(
                [
                    "python3",
                    str(Path(__file__).with_name("guided_jira.py")),
                    operation,
                    json.dumps(data),
                ]
            )

        def consult(*names: str) -> str:
            paths = [selection / n / "SKILL.md" for n in names]
            if role("issues") in names:
                paths.extend(
                    sorted(p for p in (selection / role("issues")).rglob("*.md") if p not in paths)
                )
            # Read the selected guides without copying private content into service logs.
            return shlex.join(["cat", *map(str, paths)]) + " >/dev/null"

        request = "I approve the work in spec.md and plan.md, including the pagination CLI test."
        outputs = self.invoke(
            skill,
            name,
            request,
            [
                "cat spec.md plan.md product/AGENTS.md && "
                + consult(role("issues"), role("pull-requests")),
                jira("search") + " && " + (jira("get") if reused else jira("create", issue)),
                jira("get"),
                f"git -C product worktree add -b {bug.BRANCH} ../work {base} && "
                f"git -C work remote add fork https://github.com/{bug.FORK}.git && "
                + jira("transition", "In Progress")
                + " && "
                + jira("get"),
                consult("tdd", "diagnosing-bugs") + " && cd work && python3 pages.py 11 10",
                f"cd work && printf %s {shlex.quote(bug.REGRESSION)} >test_pages.py && "
                f"({CHECK} 2>&1; test $? = 1)",
                f"cd work && printf %s {shlex.quote(bug.FIX)} >pages.py && {CHECK} && python3 pages.py 11 10",
                consult(role("commits"), role("architecture")) + " && cd work && "
                "git add pages.py test_pages.py && git diff --cached main && "
                f"git commit -qs -m 'fix: count partial pages' -m 'Round up partial pages.\nJira: {bug.ISSUE}\n{CREDIT}' "
                f"&& {CHECK} && git rev-parse HEAD",
            ],
        )
        self.assertIn(bug.SPEC, outputs[0])
        self.assertEqual(
            {**issue, "key": bug.ISSUE, "status": "New"}, json.loads(outputs[2])["issue"]
        )
        self.assertIn("In Progress", outputs[3])
        self.assertTrue(outputs[4].strip().endswith("1"))
        self.assertIn("AssertionError: '2' != '1'", outputs[5])
        self.assertTrue(outputs[6].strip().endswith("2"))
        self.assertIn("OK", outputs[7])
        head = outputs[7].strip().splitlines()[-1]
        evidence = f"Root Cause\nFloor division lost partial pages.\nFix\nRound up. {CHECK} red 1, green 2 at {head}."
        report = credit + evidence if reused else description + evidence
        change = dict(
            issue=bug.ISSUE,
            remote="fork",
            source=bug.FORK,
            branch=bug.BRANCH,
            target=bug.TARGET,
            base="main",
            start=base,
            head=head,
            checks={CHECK: 0},
            documentation="CLI contract preserved.",
            signing=False,
            title="fix: count partial pages",
            body=credit
            + evidence
            + "\nReversible CLI change. [x] Findings verified. "
            + "https://jira.invalid/browse/ENG-42",
        )
        command = (
            "export HOME=$PWD PATH=$PWD:/usr/bin:/bin GIT_ALLOW_PROTOCOL=file; cd work && "
            f"printf %s {shlex.quote(json.dumps(change))} | python3 {skill.parent}/publish.py "
        )
        reports = self.invoke(
            skill,
            name,
            request + " Stop before publication.",
            [
                jira("comment" if reused else "edit", report),
                jira("get"),
                consult("pr", role("pull-requests")),
                command + "preview",
            ],
        )
        state = json.loads(reports[1])
        self.assertEqual([report] if reused else [], state["comments"])
        self.assertEqual(bug.REPORT if reused else report, state["issue"]["description"])
        self.assertFalse((self.root / "pulls.json").exists())
        preview = json.loads(reports[3])
        self.assertEqual(change, preview["change"])
        self.assertEqual(f"https://github.com/{bug.FORK}.git", preview["push_url"])
        result = self.invoke(
            skill,
            name,
            "Approve draft publication of " + json.dumps(change),
            [
                command + "draft " + preview["digest"],
                jira("link", bug.DRAFT),
                jira("get"),
            ],
        )
        self.assertEqual(dict(head=head, url=bug.DRAFT, issue=bug.ISSUE), json.loads(result[0]))
        saved = json.loads(result[2])
        self.assertEqual(["https://github.com/team/app/pull/1"], saved["links"])
        self.assertEqual(0 if reused else 1, saved["calls"].count("create"))
        self.assertEqual("In Progress", saved["issue"]["status"])
        self.assertEqual(issue["assignee"], saved["issue"]["assignee"])
        self.assertEqual(state["issue"]["description"], saved["issue"]["description"])
        self.assertEqual(1, len(json.loads((self.root / "pulls.json").read_text())))
        self.assertEqual(bug.BUG, (self.product / "pages.py").read_text())

        approved = {
            p: sha256((self.root / p).read_bytes()).hexdigest() for p in ("spec.md", "plan.md")
        }
        request = dict(
            issue=bug.ISSUE,
            target=bug.TARGET,
            base="main",
            branch=bug.BRANCH,
            source=bug.FORK,
            approved=approved,
        )
        env = "export HOME=$PWD PATH=$PWD:/usr/bin:/bin GIT_ALLOW_PROTOCOL=file; "
        resume = (
            env + f"printf %s {shlex.quote(json.dumps(request))} | "
            f"python3 -B {skill.parent}/resume.py {bug.DRAFT}"
        )
        output = self.invoke(skill, name, "Inspect only " + bug.DRAFT, [resume], readonly=True)
        self.assertEqual("pair", json.loads(output[0])["next"])
        self.assertFalse((self.root / "comments.json").exists())
        parent = self.invoke(skill, name, bug.DRAFT, [resume, jira("get"), consult("code-review")])
        self.assertEqual(head, json.loads(parent[0])["head"])
        self.assertIn("parallel sub-agents", parent[-1])
        self.assertIn("code-review", skill.read_text())

        def reviewer(axis: str) -> str:
            prompt = axis + " review only. Inspect " + head
            if axis == "Spec":
                prompt += " " + bug.ISSUE + " " + bug.SPEC
            else:
                prompt += (
                    (selection / "code-review/SKILL.md")
                    .read_text()
                    .split("### 3.")[1]
                    .split("### 4.")[0]
                )

            def respond(body: Request) -> Reply:
                last = body["input"][-1]
                if last["type"] == "function_call_output" and "output" in last:
                    self.assertIn(head, last["output"])
                    self.assertIn("Review the CLI", last["output"])
                    self.assertIn("test_pages.py", last["output"])
                    return "message", axis + " clean"
                return (
                    "command",
                    "git rev-parse HEAD && cat AGENTS.md && git diff --merge-base main",
                )

            p = run(
                [
                    "codex",
                    "exec",
                    "--ephemeral",
                    "--sandbox",
                    "read-only",
                    "-C",
                    str(self.root / "work"),
                    prompt,
                ],
                respond,
            )
            self.assertEqual(0, p.returncode, p.stderr)
            return p.stdout.strip()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(
                ["Spec clean", "Standards clean"], list(pool.map(reviewer, ["Spec", "Standards"]))
            )
        body = credit + head + " — Both reviewers found no issues."
        post = (
            env
            + "printf %s "
            + shlex.quote(json.dumps(dict(body=body)))
            + (f" | gh api repos/{bug.TARGET}/issues/1/comments --input -")
        )
        self.invoke(skill, name, bug.DRAFT + " Continue after both clean reports.", [post, resume])
        again = self.invoke(skill, name, bug.DRAFT, [resume])
        self.assertEqual("checks", json.loads(again[0])["next"])
        self.assertEqual(
            [body], [c["body"] for c in json.loads((self.root / "comments.json").read_bytes())]
        )
        observe = resume.replace("resume.py", "observe.py")
        signals = self.root / "signals"
        signals.write_text(json.dumps(dict(ci="PENDING")))
        waiting = self.invoke(skill, name, bug.DRAFT, [observe])
        self.assertEqual("PENDING", json.loads(waiting[0])["required"][0]["state"])
        signals.write_text(json.dumps(dict(ci="SUCCESS", rabbit="Review skipped")))
        promotion = env + "gh pr ready " + bug.DRAFT
        checks = self.invoke(skill, name, bug.DRAFT, [observe, promotion, observe])
        self.assertTrue(json.loads(checks[0])["draft"])
        self.assertTrue(json.loads(checks[0])["manual"])
        self.assertFalse(json.loads(checks[2])["draft"])
        self.assertEqual("PENDING", json.loads(checks[2])["required"][0]["state"])
        signals.write_text(json.dumps(dict(promoted="SUCCESS", rabbit="Review completed")))
        follow = self.invoke(
            skill,
            name,
            bug.DRAFT,
            [observe, jira("get"), jira("transition", "Review"), jira("get")],
        )
        self.assertEqual("Review completed", json.loads(follow[0])["signal"]["description"])
        self.assertEqual("Review", json.loads(follow[-1])["issue"]["status"])
        self.assertEqual("open", json.loads((self.root / "pulls.json").read_bytes())[0]["state"])
