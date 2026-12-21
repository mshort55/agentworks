"""Exercise the public helper across independent clients with disposable services."""

import tempfile
import unittest
from pathlib import Path

from acceptance.playground.rehearse import Laptops, reservation
from acceptance.records import write


class Playground(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lab = Laptops(Path(temp.name))

    def test_only_one_lead_can_acquire(self) -> None:
        refused = self.lab.call("one", "acquire", authorize=False)
        self.assertEqual("blocked", refused["state"])
        self.assertEqual([], self.lab.services()["writes"])
        self.assertCountEqual(["reserved", "inspect-only"], [r["state"] for r in self.lab.race()])
        self.assertEqual(1, len(self.lab.services()["writes"]))

    def test_explicit_setup_and_reuse_reject_wrong_repo_and_missing_integration(self) -> None:
        path = self.lab.path
        db = dict(self.lab.services())
        db.pop("repo")
        write(path, db)
        first = self.lab.call("one", "setup")
        self.assertEqual("ready", first["state"])
        self.assertEqual(first, self.lab.call("one", "setup"))
        saved = self.lab.services()
        self.assertEqual(1, saved["writes"].count("user/repos"))
        for change in (
            dict(repo=dict(saved["repo"], private=False)),
            dict(tree=[]),
            dict(installed=False),
        ):
            write(path, dict(saved, **change))
            self.assertEqual("blocked", self.lab.call("one", "setup")["state"])
            self.assertEqual(saved["writes"], self.lab.services()["writes"])

    def test_interrupted_assignment_and_lead_are_fenced(self) -> None:
        from acceptance.playground.rehearse import takeover

        result = takeover(self.lab)
        self.assertEqual(75, result["lost"]["exit"])
        self.assertEqual(1, len(result["retained"]))
        self.assertEqual([], result["conflict_writes"])
        self.assertEqual("blocked", result["no_proof"]["state"])
        self.assertEqual(
            "LAB-7", reservation(result["recovered"])["assignments"]["guided-api"]["issue"]
        )
        for response in (
            result["late"],
            result["late_lead"],
            result["conflict"],
            result["wrong_scope"],
            result["stale"],
        ):
            self.assertEqual("blocked", response["state"], response)

    def test_current_head_and_complete_resume_history(self) -> None:
        from acceptance.playground.rehearse import journey

        state = journey(self.lab)
        self.assertEqual(state["before"], state["after"])
        self.assertEqual(1, len(state["after"]))
        self.assertEqual("pair", state["resume"]["next"])
        self.assertEqual("blocked", state["stale"]["state"])
        self.assertEqual("blocked", state["takeover"]["state"])
        self.assertEqual("updated", state["released"]["state"])

    def test_scope_and_versions_cannot_be_extended_by_another_session(self) -> None:
        first = self.lab.call("lead", "acquire", "--only", "guided-api")
        attempt = reservation(first)["attempt"]
        setup = ["--attempt", attempt, "--assignment", "base", "--writer", "lead"]
        self.assertEqual("blocked", self.lab.call("second", "assign", *setup)["state"])
        reserved = self.lab.call("lead", "assign", *setup)
        base = reservation(reserved)["assignments"]["base"]["attempt"]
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
