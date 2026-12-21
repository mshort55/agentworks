"""Submission through the installed workflow, with disposable Jira and GitHub."""

from __future__ import annotations

import json
import os
import subprocess
from typing import TypedDict

import pagination as bug
import test_factory


class Review(TypedDict):
    reports: dict[str, dict[str, dict[str, list[str]]]]
    reviewed: str
    tested: str
    comment: str
    start: str
    pending: dict[str, object]


class Checks(TypedDict):
    ci: str
    head: str
    signal: dict[str, str]
    before: dict[str, str]
    batches: int


class Notification(TypedDict):
    error: str
    failures: dict[str, dict[str, str]]


class Gate(TypedDict):
    condition: str
    release: dict[str, str]


class HistoryEntry(TypedDict, total=False):
    recovery: bool


class Run(TypedDict):
    """Fields asserted by delivery fixtures across the stages of a run."""

    item: dict[str, str]
    gates: dict[str, Gate]
    impact: dict[str, list[str]]
    snapshots: list[dict[str, object]]
    reason: str
    saved_key: str
    recovery: bool
    runtime: list[str]
    files: list[str]
    image: str
    run: str
    link: str
    revision: str
    release: str
    matt: str
    reference: str
    stage: str
    status: str
    error: str
    github: str
    history: list[HistoryEntry]
    sandbox: str
    review_sandbox: str
    verification: dict[str, str]
    implementation: dict[str, str]
    draft: dict[str, str]
    issue: dict[str, str]
    blocker: dict[str, str]
    notification: Notification
    review: Review
    checks: Checks
    handoff: dict[str, str]
    issues: dict[str, Run]
    children: dict[str, Run]
    transition: dict[str, str]


class DeliveryFixture(test_factory.FactoryFixture):
    def setUp(self) -> None:
        super().setUp()
        self.product = bug.seed(self.home)

    def submit(self, mode: str = "", reuse: bool = False) -> Run:
        (self.home / "mode").write_text(mode)
        if reuse:
            (self.home / "plan.md").write_text(bug.PLAN + "Reuse ENG-42.")
        url = self.cli(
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
        ).strip()
        return json.loads(self.cli("status", url))

    def events(self, operation: str) -> list[dict[str, object]]:
        return [event for event in self.log() if event["operation"] == operation]

    def log(self) -> list[dict[str, object]]:
        path = self.home / "events.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class Delivery(DeliveryFixture):
    def test_delivery_and_review_persist_distinct_owned_workers_for_each_authority(self) -> None:
        run = self.submit()
        self.assertEqual("checks", run["stage"], run.get("error"))
        workers = [
            json.loads(file.read_bytes())
            for file in (self.checkout / "workers" / run["run"]).glob("*.json")
        ]
        by_role: dict[str, set[str]] = {}
        for proof in workers:
            worker = proof["worker"]
            name = worker["name"]
            self.assertRegex(name, r"^aw-[a-z0-9]{1,16}$")
            saved = json.loads((self.checkout / "sandboxes" / (name + ".json")).read_bytes())
            self.assertEqual(worker["role"], saved["role"])
            self.assertEqual(worker["id"], saved["id"])
            self.assertEqual(worker["image"], saved["image"])
            self.assertFalse((self.home / name).exists())
            by_role.setdefault(worker["role"], set()).add(name)
        self.assertTrue({"read-only", "coding", "jira", "publisher"} <= by_role.keys())
        self.assertGreaterEqual(len(by_role["read-only"]), 3)
        self.assertEqual(2, len(by_role["coding"]))

    def test_transfer_must_be_verified_before_queueing_and_again_before_writes(self) -> None:
        fault = self.home / "target-fault"
        fault.write_text("team/app transfer")
        error = self.cli(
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
        self.assertIn("transfer", error)
        self.assertFalse((self.checkout / "runs").exists())
        fault.rename(self.home / "after-validation")
        run = self.submit()
        self.assertEqual("failed", run["status"])
        self.assertIn("transfer", run["error"])
        self.assertFalse(self.events("create"))

    def test_recovery_stops_when_delivery_controls_expire_during_plan_validation(self) -> None:
        self.selection = ["--file", "spec.md", "--file", "plan.md", "--target", bug.TARGET, "--yes"]
        (self.home / "mode").write_text("")
        command, env, run, _ = self.interrupted_validation(plan="plan.md")
        (self.home / "previous").write_text("completed")
        (self.home / "expire-delivery").touch()
        subprocess.run(command.split(), env=env, cwd=self.checkout, check=True)
        self.assertEqual("failed", json.loads(run.read_bytes())["status"])
        self.assertFalse(self.events("create"))
        self.assertFalse(self.events("push"))

    def test_permission_change_after_approval_stops_before_jira_and_retry_rechecks(self) -> None:
        (self.home / "after-validation").write_text("team/app access")
        run = self.submit()
        self.assertEqual("failed", run["status"])
        self.assertIn("grant", run["error"])
        self.assertFalse(self.events("create"))
        self.cli("retry", run["link"])
        self.assertFalse(self.events("create"))
        (self.home / "target-fault").unlink()
        self.cli("retry", run["link"])
        self.assertEqual(1, len(self.events("create")))
        self.assertEqual(1, len(self.events("push")))

    def test_product_code_in_an_extra_field_never_reaches_run_history(self) -> None:
        run = self.submit("patch")
        self.assertNotIn("print((count", json.dumps(run))
        self.assertEqual("failed", run["status"])
        self.assertEqual([], self.events("verify"))
        self.assertEqual([], self.events("push"))

    def test_nested_failure_details_cannot_smuggle_a_patch_to_history(self) -> None:
        run = self.submit("failure-patch")
        self.assertEqual("failed", run["status"])
        self.assertNotIn("print((count", json.dumps(run))
        self.assertEqual([], self.events("draft"))

    def test_new_bug_created_once_with_initial_fields_and_repaired_on_original_key(self) -> None:
        run = self.submit("repair")
        self.assertEqual(1, len(self.events("create")), run)
        request = self.events("create")[0]
        assert isinstance(request["description"], str)
        self.assertIn(run["reference"], request["description"])
        self.assertEqual("90001", request["visibility"])
        self.assertEqual("developer", request["assignee"])
        self.assertEqual("Quality", request["activity"])
        self.assertEqual("Normal", request["priority"])
        self.assertEqual(1, request["points"])
        (repair,) = self.events("repair")
        self.assertEqual((bug.ISSUE, request["activity"]), (repair["key"], repair["activity"]))
        self.assertEqual(repair["activity"], run["issue"]["activity"])
        self.assertEqual(bug.ISSUE, run["issue"]["key"])
        self.assertGreaterEqual(len(self.events("read")), 2)

    def assert_before_publication(self, mode: str) -> None:
        run = self.submit(mode)
        self.assertEqual("implement", run["stage"])
        self.assertEqual("failed", run["status"])
        self.assertEqual([], self.events("verify"))
        self.assertEqual([], self.events("push"))

    def test_changed_fork_rejected_before_publication(self) -> None:
        self.assert_before_publication("changed-fork")

    def test_changed_base_rejected_before_publication(self) -> None:
        self.assert_before_publication("changed-base")

    def test_checkout_with_a_changed_push_url_stops_even_if_report_is_unchanged(self) -> None:
        self.assert_before_publication("changed-remote")

    def test_passing_diff_check_cannot_replace_repository_required_tests(self) -> None:
        run = self.submit("omit-final")
        self.assertEqual([], self.events("final"))
        self.assertEqual("verify", run["stage"])
        self.assertEqual("failed", run["status"])
        self.assertEqual([], self.events("push"))

    def test_unexplained_new_assignee_stops_before_implementation(self) -> None:
        run = self.submit("foreign-owner")
        self.assertEqual("failed", run["status"])
        self.assertEqual([], self.events("implement"))
        self.assertEqual(1, len(self.events("create")))

    def test_unresolved_grade_cannot_pass_as_an_a(self) -> None:
        run = self.submit("wrong-grade")
        self.assertEqual("failed", run["status"])
        self.assertEqual([], self.events("implement"))

    def test_verified_intervening_assignment_is_preserved(self) -> None:
        run = self.submit("reassigned")
        self.assertEqual("developer", self.events("create")[0]["assignee"])
        self.assertEqual("teammate", run["issue"]["assignee"])
        self.assertEqual("teammate", json.loads((self.home / "jira.json").read_bytes())["assignee"])
        self.assertEqual(1, len(self.events("implement")))

    def test_corrected_metadata_is_retested_on_the_replacement_head(self) -> None:
        run = self.submit("rewrite")
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertNotEqual(run["implementation"]["tested"], run["draft"]["head"])
        self.assertEqual(run["draft"]["head"], self.events("final")[-1]["head"])
        self.assertEqual(1, len(self.events("push")))

    def test_replacement_cannot_change_tree(self) -> None:
        run = self.submit("rewrite-tree")
        self.assertEqual("failed", run["status"])
        self.assertIn("changed contents", run["error"])
        self.assertFalse(self.events("push"))

    def test_replacement_must_meet_repository_signing_requirements(self) -> None:
        run = self.submit("rewrite-sign")
        self.assertEqual("failed", run["status"])
        self.assertIn("verify-commit", run["error"])
        self.assertFalse(self.events("push"))

    def test_controlled_bug_retests_corrected_head_and_links_one_fork_draft(self) -> None:
        if "OFFLINE_CODEX" in os.environ:
            self.env.update(
                OFFLINE_CODEX=os.environ["OFFLINE_CODEX"],
                GIT_CONFIG_NOSYSTEM="1",
                GIT_ALLOW_PROTOCOL="file",
                LANG="C.UTF-8",
                TMPDIR=str(self.home),
            )
        run = self.submit("final-failure")
        if (self.home / "probe-error").exists():
            self.fail((self.home / "probe-error").read_text())
        self.assertEqual("checks", run["stage"], run.get("error"))
        draft = run["draft"]
        self.assertEqual(bug.DRAFT, draft["pr"])
        self.assertEqual(bug.FORK, draft["push_target"])
        self.assertEqual(bug.BRANCH, draft["branch"])
        self.assertEqual(bug.TARGET, draft["destination"])
        self.assertEqual("main", draft["base"])
        self.assertEqual(["1", "2"], [e["actual"] for e in self.events("scenario")])
        self.assertEqual([1, 0], [e["exit"] for e in self.events("regression")])
        self.assertEqual([1, 0], [e["exit"] for e in self.events("final")])
        self.assertNotEqual(run["implementation"]["tested"], draft["tested"])
        self.assertEqual(draft["tested"], self.events("final")[-1]["head"])
        for op in ("implement", "verify", "push", "draft-open", "link"):
            self.assertEqual(1, len(self.events(op)), op)
        self.assertNotEqual(
            self.events("implement")[0]["execution"], self.events("verify")[0]["execution"]
        )
        tip = subprocess.check_output(
            ["git", "rev-parse", bug.BRANCH], cwd=self.home / "fork", text=True
        ).strip()
        self.assertEqual(draft["tested"], tip)
        issue = json.loads((self.home / "jira.json").read_bytes())
        self.assertEqual([bug.DRAFT], issue["links"])
        self.assertIn("Root Cause", issue["description"])
        self.assertIn("Fix", issue["description"])
        self.assertIn(run["reference"], issue["description"])
        saved = json.loads((self.home / "draft.json").read_bytes())
        self.assertEqual(
            (bug.TARGET, "main", bug.FORK, bug.BRANCH, tip),
            (
                saved["destination"],
                saved["base"],
                saved["push_target"],
                saved["branch"],
                saved["head"],
            ),
        )
        self.assertEqual(bug.TITLE, saved["title"])
        self.assertIn("https://jira.invalid/browse/ENG-42", saved["body"])
        for body in (issue["description"], saved["body"]):
            self.assertIn(tip, body)
            self.assertIn("python3 -m unittest test_pages.Pagination.test_page_count", body)
            self.assertTrue(body.startswith("Co-authored with agentworks AI agents.\n\n"))
            self.assertEqual(1, body.count("Co-authored"))
        self.assertFalse((self.home / run["sandbox"]).exists())
        self.assertFalse(list(self.checkout.rglob("pages.py")))
        self.assertNotIn("print((count", json.dumps(run))

    def test_validation_recovery_does_not_spend_jira_recovery(self) -> None:
        (self.home / "failure").write_text("lost")
        run = self.submit("lost-create")
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertEqual(1, len(self.events("create")))
        self.assertEqual(1, len(self.events("search")))

    def test_recovery_uses_exact_reference_and_replays_no_writes(self) -> None:
        run = self.submit("lost-create")
        self.assertEqual("checks", run["stage"])
        self.assertEqual([run["reference"]], [e["reference"] for e in self.events("search")])
        self.assertEqual(1, len(self.events("create")))
        self.assertEqual(2, len(self.events("jira")))
        self.assertEqual(1, len(self.events("implement")))
        self.assertEqual(1, sum(h.get("recovery", False) for h in run["history"]))

    def assert_private_wait(self, mode: str) -> Run:
        run = self.submit(mode)
        self.assertEqual(int(mode != "duplicate"), len(self.events("create")))
        self.assertEqual([], self.events("implement"))
        self.assertEqual([], self.events("repair"))
        self.assertEqual([], self.events("draft-open"))
        self.assertEqual("waiting", run["status"])
        self.assertEqual(run["link"], run["blocker"]["discussion"])
        return run

    def test_empty_search_never_authorizes_a_second_create(self) -> None:
        self.assert_private_wait("empty")

    def test_ambiguous_reference_pauses_privately(self) -> None:
        self.assert_private_wait("ambiguous")

    def test_wrong_visibility_preserves_key(self) -> None:
        self.assertEqual(bug.ISSUE, self.assert_private_wait("visibility")["saved_key"])

    def test_likely_duplicate_stops_before_any_assignment(self) -> None:
        self.assert_private_wait("duplicate")

    def test_duplicate_can_be_reused_without_creation_evidence(self) -> None:
        original = dict(
            key=bug.ISSUE,
            type="Bug",
            assignee="teammate",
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
        run = self.assert_private_wait("duplicate")
        self.cli("resume", run["link"], "--answer", "reuse ENG-7")
        self.assertFalse(self.events("implement"))
        self.cli("resume", run["link"], "--answer", "reuse ENG-42")
        done = json.loads(self.cli("status", run["link"]))
        self.assertEqual("checks", done["stage"], done.get("error"))
        self.assertNotIn("reference", done)
        self.assertEqual("teammate", done["issue"]["assignee"])
        self.assertEqual(
            bug.REPORT, json.loads((self.home / "jira.json").read_bytes())["description"]
        )
        self.assertFalse(self.events("create"))

    def test_separate_creation_ignores_replayed_answer(self) -> None:
        run = self.assert_private_wait("duplicate")
        for _ in range(2):
            self.cli("resume", run["link"], "--answer", "create separately")
        self.assertEqual(1, len(self.events("create")))
        self.assertEqual(1, len(self.events("implement")))
        description = self.events("create")[0]["description"]
        assert isinstance(description, str)
        self.assertIn(run["reference"], description)

    def test_a_second_interruption_requires_retry(self) -> None:
        run = self.submit("twice")
        self.assertEqual("failed", run["status"])
        self.assertIn("Retry", run["error"])
        self.assertEqual(1, sum(h.get("recovery", False) for h in run["history"]))
        self.assertEqual(1, len(self.events("create")))
        self.assertEqual([], self.events("implement"))

    def test_reused_bug_keeps_human_text_and_one_verified_comment_after_interruption(self) -> None:
        original = dict(
            key=bug.ISSUE,
            type="Bug",
            assignee="teammate",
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
        run = self.submit("lost-findings", reuse=True)
        self.assertEqual("checks", run["stage"])
        issue = json.loads((self.home / "jira.json").read_bytes())
        self.assertEqual(bug.REPORT, issue["description"])
        self.assertEqual("teammate", issue["assignee"])
        self.assertEqual(5, issue["points"])
        self.assertNotIn("reference", run)
        self.assertEqual([], self.events("create"))
        self.assertEqual(1, len(self.events("findings")))
        self.assertEqual(2, len(self.events("verify")))
        (comment,) = issue["comments"]
        self.assertTrue(comment.startswith("Co-authored with agentworks AI agents.\n\n"))

    def test_review_correction_edits_only_the_verified_reused_bug_findings(self) -> None:
        original = dict(
            key=bug.ISSUE,
            type="Bug",
            assignee="teammate",
            project="ENG",
            links=[],
            parent=None,
            description=bug.REPORT,
            points=5,
            activity="Quality",
            visibility="90001",
            priority="Normal",
        )
        jira = self.home / "jira.json"
        jira.write_text(json.dumps(original))
        run = self.submit("lost-review-push", reuse=True)
        self.assertEqual("checks", run["stage"], run.get("error"))
        saved = json.loads(jira.read_bytes())
        self.assertEqual(bug.REPORT, saved["description"])
        (comment,) = saved["comments"]
        self.assertEqual(1, comment.count("Co-authored with agentworks AI agents."))
        for text in ("Root Cause", "single item", "CLI regression passed", run["review"]["tested"]):
            self.assertIn(text, comment)
        (created,) = self.events("findings")
        (edited,) = self.events("edit-findings")
        self.assertEqual(created["id"], edited["id"])

    def assert_one_draft(self, mode: str) -> None:
        run = self.submit(mode)
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertEqual(2, len(self.events("draft")))
        for op in ("push", "draft-open", "link"):
            self.assertEqual(1, len(self.events(op)), op)

    def test_recover_push(self) -> None:
        self.assert_one_draft("lost-push")

    def test_recover_pr(self) -> None:
        self.assert_one_draft("lost-pr")

    def test_recover_link(self) -> None:
        self.assert_one_draft("lost-link")

    def test_denied_push_retains_the_tested_checkout_for_manual_retry(self) -> None:
        run = self.submit("denied")
        self.assertEqual("failed", run["status"])
        self.assertEqual("dev", run["github"])
        self.assertIn("Retry", run["error"])
        self.assertEqual(bug.FORK, run["implementation"]["push_target"])
        checkout = self.home / run["sandbox"] / "product"
        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, cwd=checkout
        ).strip()
        self.assertEqual(run["verification"]["tested"], head)
        self.assertEqual(1, len(self.events("draft")))
        self.assertEqual([], self.events("push"))
        self.assertEqual([], self.events("link"))

    def assert_assignment_rejected(self, mode: str) -> None:
        run = self.submit(mode)
        self.assertEqual("failed", run["status"])
        self.assertEqual("review", run["stage"])
        for operation in ("Spec", "Standards", "assess", "comment"):
            self.assertFalse(self.events(operation), operation)

    def test_cannot_review_the_head_against_itself(self) -> None:
        self.assert_assignment_rejected("empty-diff")

    def test_cannot_substitute_unapproved_scope(self) -> None:
        self.assert_assignment_rejected("wrong-scope")

    def test_cannot_add_an_unrelated_issue_to_the_review(self) -> None:
        self.assert_assignment_rejected("extra-issue")

    def test_cannot_discard_repository_instructions(self) -> None:
        self.assert_assignment_rejected("no-rules")

    def test_cannot_invent_repository_instructions(self) -> None:
        self.assert_assignment_rejected("invented-rules")

    def test_clean_review_waits_for_two_isolated_workers_on_the_published_commit(self) -> None:
        run = self.submit()
        self.assertEqual("checks", run["stage"], run.get("error"))
        draft = run["draft"]
        review = run["review"]
        self.assertEqual(draft["tested"], review["reviewed"])
        self.assertEqual(draft["tested"], review["tested"])
        self.assertEqual({"Spec", "Standards"}, set(review["reports"]))
        self.assertEqual(f"{bug.DRAFT}#issuecomment-1", review["comment"])
        (body,) = json.loads((self.home / "draft.json").read_bytes())["comments"]
        self.assertEqual(
            "Co-authored with agentworks AI agents.\n\n"
            + draft["head"]
            + " — Both reviewers found no issues.",
            body,
        )
        events = [e["operation"] for e in self.log()]
        self.assertLess(events.index("link"), events.index("review"))
        self.assertLess(events.index("Spec"), events.index("assess"))
        self.assertLess(events.index("Standards"), events.index("assess"))
        for stage in ("review", "Spec", "Standards", "assess", "review-post", "comment"):
            self.assertEqual(1, events.count(stage))
        reviewers = self.events("Spec") + self.events("Standards")
        self.assertEqual(3, len({p["sandbox"] for p in self.events("review") + reviewers}))
        self.assertNotIn(run["sandbox"], {p["sandbox"] for p in self.events("review") + reviewers})
        workers = [json.loads(x) for x in (self.home / "workers").read_text().splitlines()]
        for worker in workers:
            self.assertEqual(workers[0]["files"], worker["files"])
            self.assertEqual(run["matt"], worker["matt"])
            self.assertEqual(run["release"], worker["release"])

    def test_simultaneous_actions_claim_one_pr_writer_across_runs(self) -> None:
        # Replay two verified draft receipts in separate Actions processes.
        run = self.submit()
        for key in ("review", "review_sandbox", "link"):
            run.pop(key)
        import hashlib

        jobs: list[subprocess.Popen[bytes]] = []
        ids: list[str] = []
        for number in ("2", "3"):
            request = json.loads((self.checkout / "requests" / (run["run"] + ".json")).read_bytes())
            request["selection"]["files"]["note" + number] = ""
            ident = hashlib.sha256(
                json.dumps(request["selection"], sort_keys=True).encode()
            ).hexdigest()
            ids.append(ident)
            request["destinations"]["team/app"]["selection"] = ident
            url = f"https://github.com/dev/agentworks-actions/blob/main/runs/{ident}.json"
            path = f"requests/{ident}.json"
            data = json.dumps(request).encode()
            revision = hashlib.sha1(data).hexdigest()
            (self.checkout / path).write_bytes(data)
            (self.home / revision).write_text(path)
            snapshot = self.home / "snapshots" / revision / path
            snapshot.parent.mkdir(parents=True)
            snapshot.write_bytes(data)
            record = dict(
                run,
                run=ident,
                url=url,
                stage="review",
                status="queued",
                revision=revision,
                destinations=request["destinations"],
            )
            (self.checkout / "runs" / f"{ident}.json").write_text(json.dumps(record))
            jobs.append(
                subprocess.Popen(
                    ["python3", "-m", "agentworks.actions"],
                    cwd=self.checkout,
                    env=dict(self.job(), GITHUB_RUN_ID=number, GITHUB_SHA=revision),
                )
            )
        for job in jobs:
            self.assertEqual(0, job.wait(timeout=30))
        attempts = [json.loads(self.cli("status", ident)) for ident in ids]
        self.assertCountEqual(["queued", "busy"], [a["status"] for a in attempts])
        (winner,) = [a for a in attempts if a["stage"] == "checks"]
        (loser,) = [a for a in attempts if a["status"] == "busy"]
        self.assertEqual(winner["link"], loser["writer"]["url"])
        self.assertEqual(
            2, len(self.events("review"))
        )  # Initial submission, then exactly one replay.

    def test_stopped_parent_cleanup_releases_the_writer_without_repeating_review(self) -> None:
        import fcntl

        (self.home / "mode").write_text("")
        failure = self.home / "fail-cleanup"
        failure.touch()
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
        (saved,) = (self.checkout / "runs").glob("*.json")
        run = json.loads(self.cli("status", saved.stem))
        (writer,) = (self.checkout / "writers").rglob("*.json")
        sandbox = self.home / run["review_sandbox"]
        failure.unlink()
        env = dict(
            self.job(),
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_SHA=run["revision"],
            GITHUB_REF="refs/heads/main",
            GITHUB_RUN_ID="12",
            GITHUB_RUN_ATTEMPT="2",
        )
        (self.home / "previous").write_text("completed")
        command = ["python3", "-m", "agentworks.actions"]
        with (sandbox / ".worker.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            subprocess.run(command, env=env, cwd=self.checkout, capture_output=True)
            self.assertTrue(json.loads(writer.read_bytes())["active"])
            self.assertTrue(sandbox.exists())
        subprocess.run(command, env=env, cwd=self.checkout, check=True)
        self.assertFalse(json.loads(writer.read_bytes())["active"])
        self.assertFalse(sandbox.exists())
        self.assertEqual("checks", json.loads(self.cli("status", saved.stem))["stage"])
        for operation in ("Spec", "Standards", "review-post", "comment"):
            self.assertEqual(1, len(self.events(operation)), operation)

    def test_lost_comment_receipt_finishes_without_another_review_or_post(self) -> None:
        run = self.submit("lost-comment")
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertEqual(2, len(self.events("review-post")))
        self.assertEqual(1, len(self.events("comment")))
        self.assertEqual(1, len(self.events("review")))
        self.assertEqual(1, len(self.events("Spec")))
        self.assertEqual(1, len(self.events("Standards")))
        self.assertFalse(run["review"]["pending"])
        self.assertEqual(bug.DRAFT + "#issuecomment-1", run["review"]["comment"])

    def test_recover_after_review_fix_push_even_without_the_original_sandbox(self) -> None:
        run = self.submit("lost-review-push")
        self.assertEqual("checks", run["stage"], run.get("error"))
        review = run["review"]
        self.assertEqual(run["draft"]["head"], review["reviewed"])
        self.assertNotEqual(review["reviewed"], review["tested"])
        self.assertEqual([1, 0], [event["exit"] for event in self.events("review-test")])
        self.assertEqual(1, len(self.events("review-push")))
        self.assertTrue(self.events("review-push")[0]["pending_saved"])
        self.assertEqual(3, len({e["sandbox"] for e in self.events("review-post")}))
        self.assertEqual(1, len(self.events("Spec")))
        self.assertEqual(1, len(self.events("Standards")))
        saved = json.loads((self.home / "draft.json").read_bytes())
        (body,) = saved["comments"]
        for text in (
            review["reviewed"],
            review["tested"],
            "single item",
            "unrelated rename",
            "deferred",
            "python3 -m unittest test_pages.Pagination.test_page_count",
            "passed",
        ):
            self.assertIn(text, body)
        self.assertIn("single item", saved["body"])
        self.assertEqual(review["tested"], saved["head"])
        self.assertEqual(
            "In Progress", json.loads((self.home / "jira.json").read_bytes())["status"]
        )

    def test_developer_edit_is_included_and_retested_without_repeating_review(self) -> None:
        run = self.submit("compatible")
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertEqual(2, len(self.events("assess")))
        self.assertEqual(1, len(self.events("review")))
        self.assertEqual(1, len(self.events("review-push")))
        self.assertEqual(1, len(self.events("comment")))
        self.assertEqual(run["review"]["tested"], self.events("review-test")[-1]["head"])
        developer_head = self.events("developer")[0]["head"]
        assert isinstance(developer_head, str)
        subprocess.run(
            [
                "git",
                "merge-base",
                "--is-ancestor",
                developer_head,
                run["review"]["tested"],
            ],
            cwd=self.home / "fork",
            check=True,
        )

    def test_replacement_parent_reuses_reports_and_retests_the_saved_developer_edit(self) -> None:
        (self.home / "interrupt-reassessment").touch()
        run = self.submit("compatible")
        self.assertEqual("checks", run["stage"], run.get("error"))
        (edit,) = self.events("developer")
        original, interrupted, replacement = self.events("assess")
        self.assertEqual(original["sandbox"], interrupted["sandbox"])
        self.assertNotEqual(interrupted["sandbox"], replacement["sandbox"])
        self.assertEqual(edit["head"], replacement["head"])
        self.assertEqual(edit["head"], run["review"]["start"])
        self.assertEqual(run["review"]["tested"], self.events("review-test")[-1]["head"])
        for operation in ("Spec", "Standards", "review-push", "comment"):
            self.assertEqual(1, len(self.events(operation)), operation)

    def test_developer_fix_is_tested_without_another_push(self) -> None:
        run = self.submit("resolved")
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertEqual(self.events("developer")[0]["head"], run["review"]["tested"])
        self.assertEqual(run["review"]["tested"], self.events("review-test")[-1]["head"])
        self.assertFalse(self.events("review-push"))
        self.assertEqual(1, len(self.events("comment")))

    def test_conflicting_intent_preserves_the_edit_and_asks_once_on_jira(self) -> None:
        run = self.submit("conflict")
        self.assertEqual("waiting", run["status"])
        self.assertIn("ENG-42", run["blocker"]["discussion"])
        self.assertEqual(1, len(self.events("question")))
        self.assertFalse(self.events("review-push"))
        self.assertFalse(self.events("comment"))

    def test_discussion_for_a_similarly_named_issue_stays_private(self) -> None:
        (self.home / "wrong-discussion").touch()
        run = self.submit("conflict")
        self.assertEqual("waiting", run["status"])
        self.assertEqual(run["link"], run["blocker"]["discussion"])
        self.assertIn(bug.ISSUE, run["blocker"]["needed"])
        self.assertFalse(self.events("review-push"))
        self.assertFalse(self.events("comment"))

    def test_stale_review_cannot_authorize_assessment_or_comment(self) -> None:
        run = self.submit("stale-report")
        self.assertEqual("failed", run["status"])
        self.assertFalse(self.events("assess"))
        self.assertFalse(self.events("comment"))
        self.assertEqual(1, len(self.events("push")))

    def test_reply_cannot_promote_unresolved_findings(self) -> None:
        run = self.submit("ineffective")
        (self.home / "signals").write_text(json.dumps({"ci": "SUCCESS"}))
        self.cli("resume", run["link"])
        after = json.loads(self.cli("status", run["link"]))
        self.assertFalse(self.events("promote"))
        self.assertEqual("waiting", after["status"], after.get("error"))
        self.assertEqual(run["blocker"], after["blocker"])
        self.assertEqual(2, len(self.events("assess")))
        self.assertEqual(1, len(self.events("Spec")))
        self.assertEqual(1, len(self.events("comment")))

    def test_ineffective_regression_cites_current_rule_and_stops_on_exhausted_evidence(
        self,
    ) -> None:
        run = self.submit("ineffective")
        self.assertEqual("waiting", run["status"])
        review = run["review"]
        self.assertIn("AGENTS.md", review["reports"]["Standards"]["evidence"]["findings"][0])
        self.assertEqual(review["comment"], run["blocker"]["discussion"])
        self.assertEqual(1, len(self.events("comment")))
        self.assertEqual(1, len(self.events("Standards")))
        self.assertFalse(self.events("review-push"))
        draft = json.loads((self.home / "draft.json").read_bytes())
        self.assertTrue(draft["draft"])
        self.assertIn("unresolved", draft["comments"][0])
        self.assertIn("need help", draft["comments"][0])
