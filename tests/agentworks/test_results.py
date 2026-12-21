# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Replay recorded worker output through Actions coordination without an agent."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "automation"))
from agentworks.results import accept


class RecordedDraft(unittest.TestCase):
    def setUp(self):
        ids = dict(run="factory", revision="a" * 40, stage="draft", execution="worker")
        self.record = dict(ids, history=[], status="running", targets=["team/app"])
        self.evidence = dict(
            key="ENG-42",
            destination="team/app",
            base="main",
            branch="fix",
            pr="https://github.com/team/app/pull/2",
            tested="b" * 40,
            checks={"python3 -m unittest test_pages.Pagination.test_page_count": "passed"},
            jira_link_verified=True,
        )
        self.reply = dict(ids, outcome="complete", evidence=self.evidence)

    def test_review_once_for_verified_draft(self):
        raw = json.dumps(self.reply)
        accept(self.record, raw)
        self.assertEqual("review", self.record["stage"])
        self.assertEqual("queued", self.record["status"])
        self.assertEqual(self.evidence, self.record["draft"])
        with self.assertRaises(ValueError):
            accept(self.record, raw)
        self.assertEqual(1, len(self.record["history"]))

    def test_no_review_on_invalid_result(self):
        for raw in (
            "success",
            "{}",
            "{",
            '["complete"]',
            json.dumps(dict(self.reply, revision="old")),
            json.dumps(dict(self.reply, execution="previous")),
            *[
                json.dumps(dict(self.reply, evidence=dict(self.evidence, **fields)))
                for fields in (
                    dict(tested=""),
                    dict(checks={"lint": "failed"}),
                    dict(destination="dev/another"),
                    dict(jira_link_verified=False),
                )
            ],
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                accept(self.record, raw)
        self.assertEqual("draft", self.record["stage"])
        self.assertEqual([], self.record["history"])

    def test_extra_payload_never_enters_draft_history(self):
        for result in (
            dict(self.reply, patch="source"),
            dict(self.reply, evidence=dict(self.evidence, patch="source")),
        ):
            with self.subTest(result=result), self.assertRaises(ValueError):
                accept(self.record, json.dumps(result))
        self.assertEqual([], self.record["history"])

    def test_wait_cannot_bypass_evidence_checks(self):
        self.record["url"] = "https://github.com/dev/agentworks-actions"
        problem = dict(
            reason="Missing scope", needed="Clarification", affected=[{"patch": "source"}]
        )
        with self.assertRaises(ValueError):
            accept(self.record, json.dumps(dict(self.reply, outcome="wait", evidence=problem)))
        self.assertEqual([], self.record["history"])
