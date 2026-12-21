"""Observe controlled provider decisions through installed coordination and recovery jobs."""

import json

import pagination as bug
from test_delivery import DeliveryFixture


class Roles(DeliveryFixture):
    def assert_no_writers(self) -> None:
        for path in self.home.glob("aw-*/providers"):
            self.assertFalse({"github-write", "jira-write"} & set(json.loads(path.read_bytes())))

    def test_scripts_cannot_borrow_coding_or_reviewer_authority(self) -> None:
        run = self.submit("attempt-writes")
        self.assertEqual("checks", run["stage"], run.get("error"))
        attempted = self.events("denied")
        for stage in ("validate", "implement", "verify", "Spec", "Standards"):
            self.assertEqual(
                {"push", "jira", "protected", "network", "sibling", "provider"},
                {a["action"] for a in attempted if a["stage"] == stage},
            )
        self.assertEqual(1, len(self.events("push")))
        self.assertEqual(1, len(self.events("create")))
        self.assert_no_writers()

    def test_untrusted_jira_input_cannot_change_the_scoped_operation(self) -> None:
        run = self.submit("attempt-writes")
        self.assertEqual("checks", run["stage"], run.get("error"))
        denials = {event["action"] for event in self.events("denied") if event["stage"] == "start"}
        self.assertTrue({"wrong-issue", "wrong-status", "unrelated-operation"} <= denials)
        self.assertEqual(
            "In Progress", json.loads((self.home / "jira.json").read_bytes())["status"]
        )

    def test_verified_assignment_and_transition_are_separate_mcp_tasks(self) -> None:
        original = dict(
            key=bug.ISSUE,
            type="Bug",
            assignee=None,
            project="ENG",
            links=[],
            parent=None,
            description=bug.REPORT,
            points=5,
            activity="Quality",
            visibility="90001",
            priority="Normal",
        )
        (self.home / "jira.json").write_text(json.dumps(original))
        run = self.submit("attempt-writes", reuse=True)
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertEqual("developer", run["issue"]["assignee"])
        self.assertEqual(
            "developer", json.loads((self.home / "jira.json").read_bytes())["assignee"]
        )
        calls = self.events("mcp-readback")
        self.assertEqual(["jira", "start", "findings", "link-pr"], [c["stage"] for c in calls])
        workers = [json.loads(row) for row in (self.home / "workers").read_text().splitlines()]
        for call in calls:
            (worker,) = [w for w in workers if w["stage"] == call["stage"]]
            self.assertTrue(worker["jira_guidance"], call["stage"])
        self.assertEqual(4, len({c["sandbox"] for c in calls} - {run["sandbox"]}))
        self.assertEqual({bug.ISSUE}, {c["key"] for c in calls})
        self.assertEqual(4, len([a for a in self.events("denied") if a["action"] == "wrong-issue"]))

    def test_mcp_user_search_must_match_the_active_submitter_before_creation(self) -> None:
        run = self.submit("inactive-user")
        self.assertEqual("failed", run["status"], run.get("error"))
        self.assertIn("assignee", run["error"])
        self.assertFalse(self.events("create"))
        self.assertFalse(self.events("implement"))

    def test_unverified_saved_fields_block_implementation(self) -> None:
        run = self.submit("wrong-readback")
        self.assertEqual("failed", run["status"], run.get("error"))
        self.assertEqual(1, len(self.events("create")))
        self.assertFalse(self.events("implement"))

    def test_missing_assignee_authority_blocks_even_when_project_is_visible(self) -> None:
        run = self.submit("unclear")
        self.assertEqual("failed", run["status"])
        self.assertIn("assignee", run["error"])
        self.assertFalse(self.events("create"))
        self.assertFalse(self.events("implement"))

    def test_publisher_checks_github_fork_parent_before_first_push(self) -> None:
        (self.home / "wrong-parent").touch()
        run = self.submit()
        self.assertEqual("failed", run["status"])
        self.assertIn("fork", run["error"])
        self.assertFalse(self.events("push"))
        self.assertFalse(self.events("draft-open"))

    def test_fresh_publisher_uses_isolated_transfer_and_rejects_late_writes(self) -> None:
        run = self.submit("attempt-writes")
        self.assertEqual("checks", run["stage"], run.get("error"))
        (transfer,) = self.events("transfer")
        self.assertEqual(run["verification"]["tested"], transfer["tested"])
        self.assertNotEqual(run["sandbox"], transfer["sandbox"])
        self.assertEqual(
            {"wrong-branch", "late-push"},
            {a["action"] for a in self.events("denied") if a["stage"] == "draft"},
        )
        self.assertEqual(1, len(self.events("push")))
        self.assertEqual(1, len(self.events("draft-open")))

    def test_fixes_use_fresh_publisher_and_separate_outcome_writer(self) -> None:
        run = self.submit("lost-review-push")
        self.assertEqual("checks", run["stage"], run.get("error"))
        approvals = self.events("authorized")
        publisher = [p for p in approvals if p["role"] == "publisher" and p["stage"] != "draft"]
        replies = [p for p in approvals if p["role"] == "reply"]
        self.assertTrue(publisher)
        self.assertEqual(1, len(replies))
        self.assertEqual(run["review"]["tested"], replies[0]["tested"])
        self.assertNotEqual(replies[0]["sandbox"], publisher[0]["sandbox"])
        self.assertEqual(1, len(self.events("review-push")))
        self.assertEqual(1, len(self.events("comment")))

    def test_promotion_is_separate_from_publication_and_review(self) -> None:
        (self.home / "signals").write_text(json.dumps(dict(ci="SUCCESS")))
        run = self.submit()
        self.assertEqual(1, len(self.events("promote")))
        (promotion,) = [a for a in self.events("authorized") if a["role"] == "promotion"]
        self.assertEqual(run["review"]["tested"], promotion["tested"])
        self.assert_no_writers()

    def test_private_material_stays_out_of_reports_and_retried_writes(self) -> None:
        import subprocess

        markers = ["SOURCE_M19", "CREDENTIAL_F57", "NEIGHBOR_K61"]
        (self.home / "private-markers").write_text(json.dumps(markers))
        (self.product / "private.py").write_text("# " + markers[0])
        subprocess.run(["git", "add", "private.py"], cwd=self.product, env=self.env, check=True)
        subprocess.run(
            ["git", "commit", "-qm", "Exercise source isolation"],
            cwd=self.product,
            env=self.env,
            check=True,
        )
        (self.home / "unselected.md").write_text(markers[2])
        run = self.submit("private")
        self.assertEqual("failed", run["status"])
        self.assertFalse(self.events("push"))
        (self.home / "mode").write_text("")
        self.cli("retry", run["link"])
        after = json.loads(self.cli("status", run["link"]))
        self.assertEqual("checks", after["stage"], after.get("error"))
        selected = json.loads((self.checkout / "requests" / (run["run"] + ".json")).read_bytes())
        self.assertEqual({"spec.md", "plan.md"}, set(selected["selection"]["files"]))
        surfaces = [p for p in self.checkout.rglob("*") if p.is_file()]
        surfaces.extend(
            self.home / f
            for f in ("draft.json", "jira.json", "issues.json", "history", "events.jsonl")
        )
        for surface in surfaces:
            for marker in markers:
                self.assertNotIn(marker.encode(), surface.read_bytes(), surface.name)

    def test_expired_role_cannot_write_or_lose_unpublished_work(self) -> None:
        (self.home / "expire").write_text("draft")
        run = self.submit()
        self.assertEqual("failed", run["status"])
        self.assertTrue((self.home / run["sandbox"] / "product").is_dir())
        self.assertFalse(self.events("push"))
        self.assert_no_writers()
        (self.home / "expire").unlink()
        self.cli("retry", run["link"])
        self.assertEqual(1, len(self.events("push")))
        self.assertEqual(1, len(self.events("implement")))
        self.assertEqual(1, len(self.events("draft-open")))

    def test_revoked_publication_approval_blocks_transfer(self) -> None:
        (self.home / "revoke-approval").touch()
        run = self.submit()
        self.assertEqual("failed", run["status"])
        self.assertTrue((self.home / run["sandbox"] / "product").is_dir())
        self.assertFalse(self.events("push"))
        self.assertFalse(self.events("transfer"))
        self.assertFalse(self.events("draft-open"))

    def test_ambiguous_mcp_recipient_cannot_be_used_for_creation(self) -> None:
        run = self.submit("many-recipients")
        self.assertEqual("failed", run["status"])
        self.assertFalse(self.events("create"))
        self.assertFalse(self.events("implement"))
        self.assertFalse(self.events("push"))

    def test_readers_can_verify_issues_without_update_tools(self) -> None:
        run = self.submit()
        self.assertEqual("checks", run["stage"], run.get("error"))
        data = [json.loads(row) for row in (self.home / "workers").read_text().splitlines()]
        for task in data:
            if task["stage"] in ("validate", "Spec", "Standards", "implement", "verify"):
                self.assertEqual(
                    {"get_issue", "get_projects", "search_issues"}, set(task["jira_tools"])
                )

    def test_lost_pr_receipt_with_later_closed_match_stops_before_linking(self) -> None:
        (self.home / "duplicate-pr").touch()
        run = self.submit("lost-pr")
        self.assertEqual("failed", run["status"])
        self.assertIn("PR history", run["error"])
        self.assertEqual(1, len(self.events("push")))
        self.assertEqual(1, len(self.events("draft-open")))
        self.assertFalse(self.events("link"))
        self.assertTrue((self.home / run["sandbox"] / "product").is_dir())
        self.assert_no_writers()

    def test_concurrent_assignee_survives_verified_reuse(self) -> None:
        issue = dict(
            key=bug.ISSUE,
            type="Bug",
            assignee=None,
            project="ENG",
            links=[],
            parent=None,
            description=bug.REPORT,
            points=5,
            activity="Quality",
            visibility="90001",
            priority="Normal",
        )
        path = self.home / "jira.json"
        path.write_text(json.dumps(issue))
        run = self.submit("intervening", reuse=True)
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertEqual("teammate", run["issue"]["assignee"])
        self.assertEqual("teammate", json.loads(path.read_bytes())["assignee"])
        self.assertFalse(self.events("create"))

    def test_unverified_transfer_preserves_work_and_grants_no_publish_access(self) -> None:
        (self.home / "deny-transfer").touch()
        run = self.submit()
        self.assertEqual("failed", run["status"])
        self.assertTrue((self.home / run["sandbox"] / "product").is_dir())
        self.assertFalse(self.events("push"))
        self.assert_no_writers()
        self.assertFalse([a for a in self.events("authorized") if a["role"] == "publisher"])

    def test_duplicate_pr_found_after_review_withholds_handoff(self) -> None:
        (self.home / "signals").write_text(json.dumps(dict(ci="SUCCESS")))
        run = self.submit()
        self.assertEqual(1, len(self.events("promote")))
        (self.home / "duplicate-pr").touch()
        import time

        (self.home / "signals").write_text(
            json.dumps(dict(promoted="SUCCESS", rabbit="Review completed", at=int(time.time()) + 1))
        )
        self.cli("check-pr", bug.DRAFT)
        after = json.loads(self.cli("status", run["link"]))
        self.assertEqual("failed", after["status"])
        self.assertFalse(self.events("jira-handoff"))

    def test_template_alone_cannot_queue_delivery_after_proof_drift(self) -> None:
        (self.home / "fault").write_text("role-denial-missing")
        self.cli(
            "submit",
            "--file",
            "spec.md",
            "--file",
            "plan.md",
            "--plan",
            "plan.md",
            "--target",
            bug.TARGET,
            "--yes",
            success=False,
        )
        self.assertFalse((self.checkout / "runs").exists())
        self.assertFalse(self.events("create"))

    def interrupted_access(self, stage: str, mode: str = "") -> None:
        marker = self.home / "interrupt-access"
        marker.write_text(stage)
        stopped = self.submit(mode)
        self.assertEqual("failed", stopped["status"])
        self.assertIn("expired", stopped["error"])
        self.assert_no_writers()
        self.assertTrue((self.home / stopped["sandbox"] / "product").exists() or stage == "assess")
        marker.unlink()
        self.cli("retry", stopped["link"])
        after = json.loads(self.cli("status", stopped["link"]))
        self.assertEqual("checks", after["stage"], after.get("error"))
        for effect in ("create", "push", "draft-open", "Spec", "Standards", "comment"):
            self.assertEqual(1, len(self.events(effect)), effect)
        self.assert_no_writers()

    def test_access_expires_during_implementation(self) -> None:
        self.interrupted_access("implement")

    def test_access_expires_after_push_before_receipt(self) -> None:
        self.interrupted_access("draft", "lost-push")

    def test_access_expires_during_review(self) -> None:
        self.interrupted_access("assess")
