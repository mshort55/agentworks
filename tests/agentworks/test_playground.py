# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Exercise the public helper across independent clients with disposable services."""

from pathlib import Path
import tempfile
import unittest

from acceptance.playground.rehearse import Laptops
from acceptance.records import read


class Playground(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lab = Laptops(Path(temp.name))

    def test_only_one_lead_can_acquire(self):
        refused = self.lab.call("one", "acquire", authorize=False)
        self.assertEqual("blocked", refused["state"])
        self.assertEqual([], read(self.lab.path)["writes"])
        self.assertCountEqual(["reserved", "inspect-only"], [r["state"] for r in self.lab.race()])
        self.assertEqual(1, len(read(self.lab.path)["writes"]))

    def test_explicit_setup_and_reuse_reject_wrong_repo_and_missing_integration(self):
        from acceptance.records import write

        path = self.lab.path
        db = read(path)
        db.pop("repo")
        write(path, db)
        first = self.lab.call("one", "setup")
        self.assertEqual("ready", first["state"])
        self.assertEqual(first, self.lab.call("one", "setup"))
        db = read(path)
        self.assertEqual(1, db["writes"].count("user/repos"))
        for change in (
            dict(repo=dict(db["repo"], private=False)),
            dict(tree=[]),
            dict(installed=False),
        ):
            write(path, dict(db, **change))
            self.assertEqual("blocked", self.lab.call("one", "setup")["state"])
            self.assertEqual(db["writes"], read(path)["writes"])

    def test_interrupted_assignment_and_lead_are_fenced(self):
        from acceptance.playground.rehearse import takeover

        result = takeover(self.lab)
        self.assertEqual(75, result["lost"]["exit"])
        self.assertEqual(1, len(result["retained"]))
        self.assertEqual([], result["conflict_writes"])
        self.assertEqual("blocked", result["no_proof"]["state"])
        self.assertEqual(
            "LAB-7", result["recovered"]["reservation"]["assignments"]["guided-api"]["issue"]
        )
        for name in ("late", "late_lead", "conflict", "wrong_scope", "stale"):
            self.assertEqual("blocked", result[name]["state"], name)

    def test_current_head_and_complete_resume_history(self):
        from acceptance.playground.rehearse import journey

        state = journey(self.lab)
        self.assertEqual(state["before"], state["after"])
        self.assertEqual(1, len(state["after"]))
        self.assertEqual("pair", state["resume"]["next"])
        self.assertEqual("blocked", state["stale"]["state"])
        self.assertEqual("blocked", state["takeover"]["state"])
        self.assertEqual("updated", state["released"]["state"])

    def test_scope_and_versions_cannot_be_extended_by_another_session(self):
        first = self.lab.call("lead", "acquire", "--only", "guided-api")
        attempt = first["reservation"]["attempt"]
        setup = ["--attempt", attempt, "--assignment", "base", "--writer", "lead"]
        self.assertEqual("blocked", self.lab.call("second", "assign", *setup)["state"])
        reserved = self.lab.call("lead", "assign", *setup)
        base = reserved["reservation"]["assignments"]["base"]["attempt"]
        self.lab.call("lead", "prepare", "--assignment", "base", "--attempt", base)
        self.assertEqual(
            "blocked",
            self.lab.call(
                "lead", "assign", "--attempt", attempt, "--assignment", "setup", "--writer", "lead"
            )["state"],
        )
        self.assertEqual(
            "blocked",
            self.lab.call(
                "lead",
                "assign",
                "--attempt",
                attempt,
                "--assignment",
                "guided-api",
                "--writer",
                "lead",
                "--candidate",
                "e" * 40,
            )["state"],
        )
