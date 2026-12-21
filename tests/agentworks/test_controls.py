# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Installed agentworks requests with simulated private and product services."""

import json

import pagination as bug
import test_checks
import test_factory
import test_parallel
from test_delivery import DeliveryFixture
from test_factory import FactoryFixture


class SetupAlerts(FactoryFixture):
    def test_receipt_requires_opt_in_and_reuses_closed_test_issue(self):
        path = self.home / "issues.json"
        self.assertIn("settings/notifications", self.cli(*self.setup))
        self.assertFalse(path.exists())
        for total in (1, 2):
            self.assertIn("unverified", self.cli(*self.setup, "--test-mention"))
            self.cli(*self.setup)
            (issue,) = json.loads(path.read_bytes())
            self.assertEqual("closed", issue["state"])
            self.assertEqual(total, len(issue["comments"]))
            self.assertTrue(
                issue["comments"][-1]["body"].startswith(
                    "Co-authored with agentworks AI agents.\n\n@dev"
                )
            )
        self.assertFalse((self.checkout / "runs").exists())

    def test_restore_only_failed_alert_and_reconcile_lost_mention(self):
        self.plan.write_text("Incomplete")
        denied = self.home / "deny-comment"
        denied.touch()
        link = self.cli("submit", *self.selection, "--plan", "plan.txt").strip()
        notice = json.loads(self.cli("status", link))["notification"]
        (event,) = notice["failures"]
        self.assertEqual(link, notice["failures"][event]["discussion"])
        count = len([call for call in self.requests() if call[0] == "codex"])
        denied.unlink()
        (self.home / "lost-comment").touch()
        self.cli("retry", link, "--notification", event)
        self.assertFalse(json.loads(self.cli("status", link))["notification"]["failures"])
        (issue,) = json.loads((self.home / "issues.json").read_bytes())
        (comment,) = issue["comments"]
        self.assertIn("@dev", comment["body"])
        self.assertIn(link, comment["body"])
        self.assertEqual(count, len([call for call in self.requests() if call[0] == "codex"]))


class Recovery(DeliveryFixture):
    invoke_skill = test_factory.Factory.invoke_skill

    def test_retry_denied_push_preserves_checkout_and_does_not_rerun_implementation(self):
        run = self.submit("denied")
        (self.home / "mode").write_text("")
        self.assertEqual(run["link"], self.cli("retry", run["link"]).strip())
        final = json.loads(self.cli("status", run["link"]))
        self.assertEqual("checks", final["stage"], final.get("error"))
        self.assertEqual(run["verification"]["tested"], final["draft"]["head"])
        self.assertEqual(1, len(self.events("implement")))
        self.assertEqual(1, len(self.events("push")))

    def test_retry_lost_checkout_reports_the_loss(self):
        import shutil

        run = self.submit("denied")
        shutil.rmtree(self.home / run["sandbox"])
        self.invoke_skill("retry", run["link"])
        final = json.loads(self.cli("status", run["link"]))
        self.assertIn("Missing checkout", final["error"])
        self.assertEqual(run["issue"], final["issue"])
        self.assertFalse(self.events("push"))

    def test_missing_checkout_uses_exact_tested_remote_without_another_push(self):
        import shutil
        import subprocess

        run = self.submit("denied")
        sandbox = self.home / run["sandbox"]
        subprocess.run(
            ["git", "clone", "-q", "--bare", sandbox / "product", self.home / "fork"], check=True
        )
        shutil.rmtree(sandbox)
        (self.home / "mode").write_text("")
        self.cli("retry", run["link"])
        final = json.loads(self.cli("status", run["link"]))
        self.assertEqual("checks", final["stage"], final.get("error"))
        self.assertEqual(run["verification"]["tested"], final["draft"]["head"])
        self.assertEqual(1, len(self.events("implement")))
        self.assertFalse(self.events("push"))


class Decisions(DeliveryFixture):
    start = test_parallel.Parallel.start
    invoke_skill = test_factory.Factory.invoke_skill

    def test_recheck_only_one_decision_with_remote_evidence(self):
        marker = self.home / "decision"
        marker.touch()
        run = self.start(test_parallel.ticket("decision"), test_parallel.ticket("other"))
        link = run["link"]
        self.cli("resume", link, "--issue", "decision")
        marker.unlink()
        self.assertEqual(1, len(self.events("draft")))
        self.assertEqual(link, self.invoke_skill("resume", link, "--issue", "decision").strip())
        self.cli("resume", link, "--issue", "decision")
        self.assertEqual(["other", "decision"], [e["item"] for e in self.events("draft")])
        self.assertEqual(2, len(self.events("answer")))
        final = json.loads(self.cli("status", link))
        self.assertEqual(
            "Use the new field", final["issues"]["decision"]["clarifications"][0]["answer"]
        )


class LaterReview(DeliveryFixture):
    invoke_skill = test_factory.Factory.invoke_skill
    begin = test_checks.Checks.begin
    tick = test_checks.Checks.tick

    def test_review_only_factory_pr_from_handoff_then_explicit_full_scope(self):
        import subprocess

        self.begin(ci="SUCCESS", rabbit="Review skipped")
        run = self.tick(30, rabbit="Review completed")
        self.assertEqual("handoff", run["stage"])
        alerts = self.home / "issues.json"
        self.assertEqual("closed", json.loads(alerts.read_bytes())[0]["state"])
        for call in (self.cli, self.invoke_skill):
            self.assertIn("code-review", call("review-pr", bug.DRAFT + "3", success=False))
        peer = self.home / "peer"
        subprocess.run(["git", "clone", "-qb", bug.BRANCH, self.home / "fork", peer], check=True)
        (peer / "later").write_text("Developer change")
        for cmd in (
            ["add", "."],
            [
                "-c",
                "user.name=dev",
                "-c",
                "user.email=dev@example.invalid",
                "commit",
                "-qm",
                "Developer change",
            ],
            ["push", "-q"],
        ):
            subprocess.run(["git", *cmd], cwd=peer, check=True)
        path = self.home / "draft.json"
        latest = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=peer, text=True).strip()
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), head=latest)))
        self.settings.write_text("{}")
        self.assertEqual(run["link"], self.cli("review-pr", bug.DRAFT).strip())
        self.assertEqual("open", json.loads(alerts.read_bytes())[0]["state"])
        self.assertEqual(
            [["later"], ["later"]], [e["files"] for e in self.events("review-diff")[-2:]]
        )
        self.tick(60, rabbit="Review completed")
        self.assertEqual(run["link"], self.invoke_skill("review-pr", bug.DRAFT, "--full").strip())
        for e in self.events("review-diff")[-2:]:
            self.assertIn("later", e["files"])
            self.assertIn("pages.py", e["files"])
        self.assertEqual(3, len(self.events("Spec")))


class Revisions(DeliveryFixture):
    start = test_parallel.Parallel.start
    invoke_skill = test_factory.Factory.invoke_skill

    def wait_for_pause(self, worker, marker):
        import time

        deadline = time.monotonic() + 360
        while not marker.exists():
            if worker.done():
                worker.result()
                self.fail(f"Worker finished before reaching {marker.name}")
            if time.monotonic() >= deadline:
                self.fail(f"Timed out waiting for {marker.name}")
            time.sleep(0.05)

    def replace(self, run, items):
        (self.home / "tickets.json").write_text(json.dumps(items))
        args = [
            "revise",
            run["link"],
            "--revision",
            run["revision"],
            "--file",
            "tickets.json",
            "--plan",
            "tickets.json",
            "--target",
            "team/app",
            "--yes",
        ]
        self.assertEqual(run["link"], self.invoke_skill(*args).strip())
        return json.loads(self.cli("status", run["link"]))

    def test_competing_replacements_report_loser_and_ignore_replay(self):
        from concurrent.futures import ThreadPoolExecutor
        import hashlib
        import shutil
        import subprocess

        run = json.loads(
            self.cli("status", self.cli("submit", *self.selection, "--plan", "plan.txt").strip())
        )
        (self.home / "project").touch()
        (self.home / "mode").write_text("")
        (self.home / "offline").touch()
        for title in ("Option A", "Option B"):
            self.replace(run, [test_parallel.ticket("library", title=title)])
        (self.home / "offline").unlink()
        commits = []
        for path in self.checkout.glob("requests/*.json"):
            request = json.loads(path.read_bytes())
            if request["operation"] != "revise":
                continue
            self.assertEqual(run["revision"], request["revision"])
            sha = hashlib.sha1(path.read_bytes()).hexdigest()
            commits.append(sha)
            (self.home / sha).write_text("requests/" + path.name)
            shutil.copytree(self.checkout, self.home / "snapshots" / sha)

        def dispatch(sha):
            subprocess.run(
                ["python3", "-m", "agentworks.actions"],
                cwd=self.checkout,
                env=dict(self.job(), GITHUB_SHA=sha),
                check=True,
            )

        self.assertEqual(2, len(commits))
        with ThreadPoolExecutor() as pool:
            list(pool.map(dispatch, commits))
        current = json.loads(self.cli("status", run["link"]))
        self.assertEqual([run["revision"]], [x["revision"] for x in current["snapshots"]])
        (loser,) = set(commits) - {current["revision"]}
        (conflict,) = current["conflicts"]
        self.assertEqual(loser, conflict["request"])
        self.assertIn("approval", conflict["next_action"])
        dispatch(loser)
        dispatch(run["revision"])
        self.assertEqual(current, json.loads(self.cli("status", run["link"])))
        self.assertEqual(1, len(self.events("jira")))
        self.assertFalse(self.events("draft"))

    def test_upstream_change_stops_active_client_and_holds_its_consumers(self):
        from concurrent.futures import ThreadPoolExecutor

        items = [
            test_parallel.ticket("library"),
            test_parallel.ticket("client", depends_on=["merge:library"]),
            test_parallel.ticket("consumer", depends_on=["merge:client"]),
            test_parallel.ticket("unrelated"),
        ]
        run = self.start(*items)
        (self.home / "merged").touch()
        (self.home / "pause-client").touch()
        started = self.home / "client-started"
        with ThreadPoolExecutor() as workers:
            old = workers.submit(self.cli, "check-pr", run["issues"]["library"]["draft"]["pr"])
            try:
                self.wait_for_pause(old, started)
                # The original library already merged. Its revised contract needs its own PR.
                items.append(test_parallel.ticket("updated-library", outcome="Use the new field"))
                items[1] = dict(items[1], depends_on=["merge:updated-library"])
                replacement = self.replace(run, items)
            finally:
                (self.home / "release-client").touch()
            old.result(timeout=30)
        current = json.loads(self.cli("status", run["link"]))["issues"]
        self.assertEqual(run["issues"]["unrelated"], current["unrelated"])
        self.assertIn("client", replacement["impact"]["consumer"])
        self.assertEqual(
            ["prerequisite", "prerequisite"], [current[k]["stage"] for k in ("client", "consumer")]
        )
        self.assertTrue((self.home / "old-result").exists())
        self.assertNotIn("client", [e["item"] for e in self.events("draft")])
        (self.home / "merged-5").touch()
        self.cli("check-pr", current["updated-library"]["draft"]["pr"])
        latest = json.loads(self.cli("status", run["link"]))["issues"]
        self.assertEqual("checks", latest["client"]["stage"])
        self.assertEqual("prerequisite", latest["consumer"]["stage"])
        self.assertEqual(2, [e["item"] for e in self.events("implement")].count("client"))
        self.assertEqual(1, [e["item"] for e in self.events("draft")].count("client"))
        self.assertEqual(replacement["revision"], latest["client"]["revision"])

    def test_replacement_validated_and_existing_draft_retested_across_dependencies(self):
        items = [
            test_parallel.ticket("library"),
            test_parallel.ticket("client", depends_on=["merge:library"]),
            test_parallel.ticket("unrelated"),
        ]
        run = self.start(*items)
        previous = run["issues"]
        items[0]["outcome"] = "Expose the new field"
        revised = self.replace(run, items)
        current = revised["issues"]
        self.assertNotEqual(run["revision"], revised["revision"])
        self.assertEqual(run["revision"], revised["snapshots"][0]["revision"])
        self.assertEqual(previous["unrelated"], current["unrelated"])
        for key in ("library", "client"):
            self.assertEqual(previous[key]["issue"]["key"], current[key]["issue"]["key"])
            self.assertEqual(revised["revision"], current[key]["revision"])
        self.assertIn("library", current["client"]["reason"])
        self.assertEqual("checks", current["library"]["stage"], current["library"].get("error"))
        self.assertEqual(previous["library"]["draft"]["pr"], current["library"]["draft"]["pr"])
        self.assertNotEqual(
            previous["library"]["draft"]["head"], current["library"]["draft"]["head"]
        )
        self.assertEqual(3, len(self.events("Spec")))
        self.assertEqual(3, len(self.events("jira")))

    def test_removed_pr_is_left_open_until_jira_decision_and_resume(self):
        items = [test_parallel.ticket("old"), test_parallel.ticket("keep")]
        run = self.start(*items)
        revised = self.replace(run, items[1:])
        removed = revised["issues"]["old"]
        self.assertEqual("waiting", removed["status"])
        self.assertIn("/browse/ENG-10", removed["blocker"]["discussion"])
        (self.home / "close-pr").touch()
        self.assertFalse(self.events("closed"))
        self.cli("resume", run["link"], "--issue", "old")
        self.cli("resume", run["link"], "--issue", "old")
        self.assertEqual(1, len(self.events("closed")))
        self.assertEqual(2, len(self.events("implement")))

    def test_removal_decision_cannot_close_a_pr_after_jira_visibility_changes(self):
        items = [test_parallel.ticket("old"), test_parallel.ticket("keep")]
        run = self.start(*items)
        self.replace(run, items[1:])
        (self.home / "close-pr").touch()
        issue = self.home / "ENG-10.json"
        issue.write_text(json.dumps(dict(json.loads(issue.read_bytes()), visibility="unknown")))
        self.cli("resume", run["link"], "--issue", "old")
        self.assertFalse(self.events("closed"))

    def test_merged_requirement_stays_private_until_separate_approval(self):
        items = [test_parallel.ticket("old"), test_parallel.ticket("keep")]
        run = self.start(*items)
        (self.home / "merged").touch()
        revised = self.replace(run, items[1:])
        removed = revised["issues"]["old"]
        self.assertEqual(run["link"], removed["blocker"]["discussion"])
        self.assertIn(removed["draft"]["pr"], removed["blocker"]["reason"])
        self.cli("resume", run["link"], "--issue", "old", "--answer", "decline")
        self.assertEqual(2, len(self.events("jira")))
        self.assertFalse(self.events("closed"))

    def test_approved_merged_followup_reuses_neither_key_nor_pr(self):
        items = [test_parallel.ticket("old"), test_parallel.ticket("keep")]
        run = self.start(*items)
        (self.home / "merged").touch()
        self.replace(run, items[1:])
        for _ in range(2):
            self.cli("resume", run["link"], "--issue", "old", "--answer", "approve follow-up")
        after = json.loads(self.cli("status", run["link"]))["issues"]
        self.assertEqual(3, len(self.events("jira")))
        self.assertEqual(3, len(self.events("Spec")))
        self.assertEqual("checks", after["old-followup"]["stage"])
        self.assertNotEqual(after["old"]["issue"]["key"], after["old-followup"]["issue"]["key"])
        self.assertNotEqual(after["old"]["draft"]["pr"], after["old-followup"]["draft"]["pr"])

    def test_stopped_publisher_cannot_push_after_revision(self):
        from concurrent.futures import ThreadPoolExecutor

        ready = self.home / "before-push"
        release = self.home / "resume-push"
        (self.home / "pause-draft").touch()
        items = [test_parallel.ticket("library"), test_parallel.ticket("keep")]
        with ThreadPoolExecutor() as workers:
            previous = workers.submit(self.start, *items)
            try:
                self.wait_for_pause(previous, ready)
                run = json.loads(self.cli("status", ready.read_text()))
                revised = self.replace(run, [dict(items[0], outcome="Use a new field"), items[1]])
            finally:
                release.touch()
            previous.result(timeout=30)
        self.assertEqual("checks", revised["issues"]["library"]["stage"])
        self.assertTrue((self.home / "old-push-attempt").exists())
        self.assertFalse(self.events("stale-push"))
        self.assertEqual(1, len(self.events("blocked-push")))
        self.assertEqual(2, len(self.events("jira")))
        self.assertEqual(2, len(self.events("Spec")))


class AlertFailures(FactoryFixture):
    def test_creation_retry_only_repairs_issue_after_two_read_failures(self):
        (self.home / "issue-outage").touch()
        link = self.cli("submit", *self.selection, "--plan", "plan.txt").strip()
        run = json.loads(self.cli("status", link))
        self.assertEqual("waiting", run["status"])
        self.assertIn("503", run["notification"]["error"])
        self.assertEqual(
            2, sum("issues?state=all" in c[2] for c in self.requests() if c[0] == "gh")
        )
        (self.home / "issue-outage").unlink()
        self.cli("retry", link, "--notification", "create")
        self.assertIn("url", json.loads(self.cli("status", link))["notification"])
        self.assertEqual(3, sum(c[:2] == ["codex", "exec"] for c in self.requests()))

    def test_failed_test_mention_does_not_block_setup(self):
        (self.home / "deny-comment").touch()
        output = self.cli(*self.setup, "--test-mention")
        self.assertIn("denied", output)
        self.assertIn("unverified", output)
        self.assertEqual("closed", json.loads((self.home / "issues.json").read_bytes())[0]["state"])


class DirectReview(DeliveryFixture):
    begin = test_checks.Checks.begin
    tick = test_checks.Checks.tick

    def test_direct_actions_reject_foreign_pr_and_explain_changed_history(self):
        import subprocess

        self.begin(ci="SUCCESS", rabbit="Review skipped")
        run = self.tick(30, rabbit="Review completed")
        env = dict(
            self.job("workflow_dispatch"),
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_REF="refs/heads/main",
            GITHUB_SHA=run["revision"],
            GITHUB_EVENT_NAME="workflow_dispatch",
            GITHUB_RUN_ID="23",
            GITHUB_RUN_ATTEMPT="1",
            FULL="false",
            REVIEW_PR=bug.DRAFT + "2",
        )
        command = ["python3", "-m", "agentworks.actions"]
        denied = subprocess.run(command, cwd=self.checkout, env=env, capture_output=True, text=True)
        self.assertIn("code-review", denied.stderr)
        self.assertEqual(1, len(self.events("Spec")))
        peer = self.home / "rebased"
        subprocess.run(["git", "clone", "-q", self.product, peer], check=True)
        (peer / "rebased").write_text("Developer change")
        for cmd in (
            ["add", "."],
            [
                "-c",
                "user.name=dev",
                "-c",
                "user.email=dev@example.invalid",
                "commit",
                "-qm",
                "Developer change",
            ],
        ):
            subprocess.run(["git", *cmd], cwd=peer, check=True)
        latest = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=peer, text=True).strip()
        subprocess.run(["git", "-C", self.home / "fork", "fetch", "-q", peer, "HEAD"], check=True)
        subprocess.run(
            ["git", "-C", self.home / "fork", "update-ref", "refs/heads/" + bug.BRANCH, latest],
            check=True,
        )
        path = self.home / "draft.json"
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), head=latest)))
        self.settings.write_text("{}")
        subprocess.run(command, cwd=self.checkout, env=dict(env, REVIEW_PR=bug.DRAFT), check=True)
        self.assertEqual(2, len(self.events("Spec")))
        self.assertIn("no longer an ancestor", json.loads(path.read_bytes())["comments"][-1])

    def test_closure_retry_and_failed_handoff_alert_preserve_jira_handoff(self):
        self.begin(ci="SUCCESS")
        (self.home / "deny-comment").touch()
        (self.home / "deny-close").touch()
        run = self.tick(30, rabbit="Review completed")
        self.assertEqual("handoff", run["stage"])
        failures = run["notification"]["failures"]
        self.assertIn("closed", failures)
        (event,) = set(failures) - {"closed"}
        self.assertEqual(run["handoff"]["comment"], failures[event]["discussion"])
        count = len(self.requests())
        (self.home / "deny-comment").unlink()
        (self.home / "deny-close").unlink()
        for name in (event, "closed"):
            self.cli("retry", run["link"], "--notification", name)
        self.assertFalse(any(c[0] == "openshell" for c in self.requests()[count:]))
        self.assertEqual(1, len(self.events("jira-handoff")))
        (issue,) = json.loads((self.home / "issues.json").read_bytes())
        self.assertEqual("closed", issue["state"])
        self.assertEqual(1, len(issue["comments"]))


class RevisionRecovery(DeliveryFixture):
    start = test_parallel.Parallel.start
    replace = Revisions.replace
    invoke_skill = test_factory.Factory.invoke_skill
    begin = test_checks.Checks.begin
    tick = test_checks.Checks.tick

    def test_revision_recovers_unverified_jira_key(self):
        item = test_parallel.ticket("app")
        (self.home / "unverified").touch()
        first = self.start(item)
        self.assertEqual("ENG-10", first["saved_key"])
        after = self.replace(first, [dict(item, outcome="Revised")])["issues"]["app"]
        self.assertEqual(first["reference"], after["reference"])
        self.assertEqual("checks", after["stage"], after.get("error"))
        self.assertEqual(["ENG-10"], [e["key"] for e in self.events("recovered")])
        self.assertEqual(1, len(self.events("create")))

    def test_revision_releases_changed_dependent_after_retained_child(self):
        story = test_parallel.ticket("group", "Story")
        first = dict(story, id="one", parent="group", type="Sub-task")
        second = dict(first, id="two", depends_on=["integrate:one"])
        run = self.start(story, first, second)
        revised = self.replace(run, [story, first, dict(second, outcome="Updated second child")])
        group = revised["issues"]["group"]
        self.assertEqual(["one", "two", "two"], [e["name"] for e in self.events("work")])
        self.assertEqual("checks", group["stage"], group.get("error"))
        self.assertEqual(2, len(self.events("Spec")))

    def test_changed_child_keeps_all_jira_keys_and_prior_integration(self):
        story = test_parallel.ticket("group", "Story")
        children = [
            dict(story, id=name, parent="group", type="Sub-task") for name in ("alpha", "beta")
        ]
        first = self.start(story, *children)
        revised = self.replace(first, [story, dict(children[0], outcome="New alpha"), children[1]])
        before, after = [run["issues"]["group"] for run in (first, revised)]
        self.assertEqual(3, len(self.events("jira")))
        self.assertEqual("checks", after["stage"], after.get("error"))
        for name in ("alpha", "beta"):
            self.assertEqual(before["children"][name]["issue"], after["children"][name]["issue"])
        self.assertNotEqual(before["draft"]["head"], after["draft"]["head"])

    def test_missing_private_issue_does_not_lose_the_handoff_alert(self):
        outage = self.home / "issue-outage"
        outage.touch()
        self.begin(ci="SUCCESS")
        run = self.tick(30, rabbit="Review completed")
        self.assertEqual("handoff", run["stage"])
        outage.unlink()
        self.cli("retry", run["link"], "--notification", "create")
        notice = json.loads(self.cli("status", run["link"]))["notification"]
        (event,) = set(notice["failures"]) - {"closed"}
        for name in (event, "closed"):
            self.cli("retry", run["link"], "--notification", name)
        (issue,) = json.loads((self.home / "issues.json").read_bytes())
        self.assertEqual("closed", issue["state"])
        self.assertEqual(1, len(issue["comments"]))
        self.assertEqual(1, len(self.events("jira-handoff")))

    def test_revision_branch_change_requires_distinct_identity_before_writes(self):
        item = test_parallel.ticket("app")
        run = self.start(item)
        result = self.replace(run, [dict(item, branch="other")])
        self.assertEqual("failed", result["status"])
        self.assertIn("distinct", result["error"])
        self.assertEqual(1, len(self.events("jira")))
        self.assertEqual(1, len(self.events("draft")))

    def test_interrupted_revision_validation_recovers_on_action_replay(self):
        import subprocess

        item = test_parallel.ticket("app")
        run = self.start(item)
        (self.home / "tickets.json").write_text(json.dumps([dict(item, outcome="New behavior")]))
        (self.home / "crash-validation").touch()
        self.cli(
            "revise",
            run["link"],
            "--revision",
            run["revision"],
            "--file",
            "tickets.json",
            "--plan",
            "tickets.json",
            "--target",
            "team/app",
            "--yes",
            success=False,
        )
        interrupted = json.loads(self.cli("status", run["link"]))
        self.assertEqual("running", interrupted["status"])
        (self.home / "previous").write_text("completed")
        env = dict(
            self.job(),
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_REF="refs/heads/main",
            GITHUB_SHA=interrupted["revision"],
            GITHUB_RUN_ID="12",
            GITHUB_RUN_ATTEMPT="2",
        )
        subprocess.run(
            ["python3", "-m", "agentworks.actions"], env=env, cwd=self.checkout, check=True
        )
        after = json.loads(self.cli("status", run["link"]))
        self.assertEqual("delivery", after["stage"])
        self.assertEqual("checks", after["issues"]["app"]["stage"])
        self.assertEqual(1, len(self.events("jira")))


class SupersededAlert(FactoryFixture):
    def test_replacement_suppresses_the_delayed_alert_and_stale_answer(self):
        self.plan.write_text("Unresolved first plan")
        (self.home / "deny-comment").touch()
        link = self.cli("submit", *self.selection, "--plan", "plan.txt").strip()
        old = json.loads(self.cli("status", link))
        (alert,) = old["notification"]["failures"]
        (self.home / "deny-comment").unlink()
        (self.home / "offline").touch()
        self.cli("resume", link, "--answer", "stale reply")
        (request,) = [
            p
            for p in (self.checkout / "requests").glob("*.json")
            if json.loads(p.read_bytes())["operation"] == "resume"
        ]
        (self.home / "offline").unlink()
        bug.seed(self.home)
        (self.home / "mode").write_text("")
        (self.home / "tickets.json").write_text(json.dumps([test_parallel.ticket("replacement")]))
        self.cli(
            "revise",
            link,
            "--revision",
            old["revision"],
            "--file",
            "tickets.json",
            "--plan",
            "tickets.json",
            "--target",
            bug.TARGET,
            "--yes",
        )
        current = json.loads(self.cli("status", link))
        self.cli("retry", link, "--notification", alert)
        import hashlib
        import subprocess

        sha = hashlib.sha1(request.read_bytes()).hexdigest()
        (self.home / sha).write_text("requests/" + request.name)
        snapshot = self.home / "snapshots" / sha / "requests" / request.name
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(request.read_bytes())
        subprocess.run(
            ["python3", "-m", "agentworks.actions"],
            cwd=self.checkout,
            env=dict(self.job(), GITHUB_SHA=sha),
            check=True,
        )
        after = json.loads(self.cli("status", link))
        self.assertEqual(current, after)
        self.assertIn(alert, after["notification"]["superseded"])
        self.assertFalse(json.loads((self.home / "issues.json").read_bytes())[0]["comments"])
