"""Exercise only the local skill helpers, with supplied facts and no credentials."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "skills/agentworks-setup"
ADVICE = ROOT / "skills/ask-agentworks"


def response(helper: Path, checkout: Path, **facts: object) -> str:
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(helper)],
        input=json.dumps(facts),
        capture_output=True,
        cwd=checkout,
        env={"HOME": str(checkout)},
        timeout=5,
        text=True,
        check=True,
    ).stdout


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class Entries(unittest.TestCase):
    def test_onboarding(self) -> None:
        self.assertEqual(snapshot(SETUP / "templates"), snapshot(ROOT / "tools/imports/templates"))
        with tempfile.TemporaryDirectory() as home:
            repo = Path(home)
            instructions = "Follow [team guidance](team.md).\n"
            team = (
                "Build with make app. Check formatting with make lint.\n"
                "Use make unit. Plan in the team tracker and keep team labels.\n"
                "Consult the root glossary. Jira components have no default.\n"
            )
            client = "Preserve client-specific preferences.\n"
            for name, text in {
                "AGENTS.md": instructions,
                "team.md": team,
                "CLAUDE.md": client,
                ".scratch/topic/spec.md": "draft",
            }.items():
                path = repo / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text(text)
            before = snapshot(repo)
            helper = SETUP / "interview.py"
            known = ["build", "test", "lint", "tracker", "triage", "domain", "components"]
            # The team guide and branch CI disagree on the test command.
            questions = response(helper, repo, known=known, conflicts=["test"])
            self.assertEqual(
                [q.split()[0] for q in questions.splitlines()], ["test", "review", "project"]
            )
            answers = "Test with make focused. Review with make review. No default Jira project.\n"
            agreed = [*known, "review", "project"]
            changes = {
                "AGENTS.md": [instructions, instructions + answers],
                "CLAUDE.md": [client, client + instructions],
                "team.md": [team, team.replace("make unit", "make focused")],
            }
            preview = response(helper, repo, known=agreed, changes=changes)
            self.assertEqual(preview.count("--- a/"), 3)
            self.assertIn("+Test with make focused", preview)
            self.assertIn("+Follow [team guidance]", preview)
            self.assertNotIn("draft", preview)
            # Decline at the preview boundary. No changes can be made by this helper.
            declined = response(helper, repo, known=agreed, changes=changes, approved_preview="")
            self.assertIn("No edits approved", declined)
            self.assertEqual(snapshot(repo), before)
            self.assertEqual(response(helper, repo, known=agreed), "No changes proposed.\n")

    def test_advice(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            repo = Path(home)
            helper = ADVICE / "recommend.py"
            skills = ["grill-with-docs", "domain-modeling", "grilling", "agentworks-guided"]
            self.assertIn(
                "$agentworks:grill-with-docs", response(helper, repo, intent="plan", skills=skills)
            )
            blocked = response(helper, repo, intent="guided", skills=skills)
            self.assertIn("verified private inputs", blocked)
            self.assertNotIn("$agentworks:agentworks-guided", blocked)
            self.assertIn(
                "separately", response(helper, repo, intent="guided", skills=skills, verified=True)
            )
            self.assertIn(
                "setup --plan", response(helper, repo, intent="automated", verified=True, cli=True)
            )
            self.assertIn(
                "agentworks submit",
                response(helper, repo, intent="automated", verified=True, cli=True, hosted=True),
            )
            self.assertEqual(list(repo.iterdir()), [])

    def test_routing(self) -> None:
        # Read the handoff instructions without executing any CLI operations.
        skills = ROOT / "skills"
        guided = (skills / "agentworks-guided/SKILL.md").read_text()
        automated = (skills / "agentworks-automated/SKILL.md").read_text()
        for entry in (guided, automated):
            self.assertIn("disable-model-invocation: true", entry)
            for dependency in ("agentworks-setup", "ask-agentworks", "retro"):
                self.assertIn(f"`$agentworks:{dependency}`", entry)
            self.assertIn("verified private inputs", entry)
        self.assertLess(
            guided.index("explicit work approval"), guided.index("explicit publication approval")
        )
        self.assertIn("Push-only stops after the verified push", guided)
        self.assertIn("Inspection is read-only", guided)
        self.assertIn("`$agentworks:tdd`", guided)
        self.assertIn("`$agentworks:code-review`", guided)
        commands = re.findall(r"`agentworks ([a-z-]+) ([^`]+)`", automated)
        self.assertCountEqual(
            [name for name, _ in commands],
            [
                "setup",
                "validate",
                "submit",
                "revise",
                "status",
                "resume",
                "check-pr",
                "retry",
                "review-pr",
            ],
        )
        examples = dict(commands)
        self.assertIn("--plan", examples["setup"])
        self.assertEqual(examples["status"], "RUN_LINK")
        self.assertIn("--revision SHA", examples["revise"])
        self.assertIn("fresh delivery approval", automated)
        self.assertIn("Never resume work on inspection", automated)
        self.assertIn("Do not contact Jira or dispatch jobs yourself", automated)
