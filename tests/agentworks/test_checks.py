"""Exercise installed monitors with a disposable CLI, source services and clock."""

import json
import subprocess

import pagination as bug
import test_delivery


class CheckFixture(test_delivery.DeliveryFixture):
    def notice(self) -> str:
        body = self.events("notice")[0]["body"]
        assert isinstance(body, str)
        return body

    def begin(self, **settings: object) -> test_delivery.Run:
        (self.home / "sitecustomize.py").write_text(
            "import time, os\ntime.time = lambda: float(os.environ['CLOCK'])\n"
        )
        self.env.update(PYTHONPATH=str(self.home), CLOCK=str(getattr(self, "epoch", 1800000000)))
        self.settings = self.home / "signals"
        self.settings.write_text(json.dumps(settings))
        self.schedule = self.home / "schedule"
        self.run_state = self.submit()
        return self.run_state

    def tick(self, elapsed: int = 0, **signals: object) -> test_delivery.Run:
        self.env["CLOCK"] = str(getattr(self, "epoch", 1800000000) + elapsed)
        signals.setdefault("promoted", "SUCCESS")
        self.settings.write_text(json.dumps(signals))
        env = dict(
            self.job("schedule"),
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_REF="refs/heads/main",
            GITHUB_EVENT_NAME="schedule",
            GITHUB_RUN_ID="13",
            GITHUB_RUN_ATTEMPT="1",
        )
        subprocess.run(
            ["python3", "-m", "agentworks.actions"],
            env=env,
            cwd=self.checkout,
            check=True,
            capture_output=True,
        )
        return json.loads(self.cli("status", self.run_state["link"]))


class Checks(CheckFixture):
    def test_draft_waits_and_only_eligible_prs_can_be_checked(self) -> None:
        run = self.begin()
        self.assertEqual("active", self.schedule.read_text())
        self.assertEqual("pending", run["checks"]["ci"])
        count = len([c for c in self.requests() if c[0] == "codex"])
        for call in (self.cli, self.invoke_skill):
            self.assertIn("watched", call("check-pr", bug.DRAFT + "2", success=False))
            self.assertEqual(run["link"], call("check-pr", bug.DRAFT).strip())
        self.assertTrue(json.loads((self.home / "draft.json").read_bytes())["draft"])
        self.assertEqual(count, len([c for c in self.requests() if c[0] == "codex"]))
        self.assertEqual(
            1, len([c for c in self.requests() if c[0] == "gh" and c[2].endswith("/enable")])
        )

    def test_safe_promotion_observes_newly_required_ci_and_draft_skip(self) -> None:
        run = self.begin(ci="SUCCESS", rabbit="Review skipped")
        self.assertEqual(1, len(self.events("promote")))
        self.assertEqual("pending", run["checks"]["ci"])
        self.assertEqual("Review skipped", run["checks"]["before"]["description"])
        self.assertFalse(json.loads((self.home / "draft.json").read_bytes())["draft"])
        self.assertNotIn("handoff", run)

    def test_auto_merge_keeps_draft_and_ends_watch(self) -> None:
        run = self.begin(ci="SUCCESS", auto=True)
        self.assertFalse(self.events("promote"))
        self.assertIn("manual", run["blocker"]["reason"])
        self.assertEqual("disabled_manually", self.schedule.read_text())

    def test_missing_review_requests_once_then_blocks(self) -> None:
        self.begin(ci="SUCCESS", rabbit="Review skipped")
        self.tick(1799)
        self.assertFalse(self.events("notice"))
        self.tick(1800)
        self.assertEqual(1, len(self.events("notice")))
        self.assertIn("@coderabbitai review", self.notice())
        self.invoke_skill("check-pr", bug.DRAFT)
        self.tick(3599)
        run = self.tick(3600)
        self.assertEqual(2, len(self.events("notice")))
        self.assertIn("start", run["blocker"]["reason"])
        self.assertEqual(0, run["checks"]["batches"])

    def test_rate_limit_retry_uses_report_time_and_spent_retry_survives_restart(self) -> None:
        self.begin(ci="SUCCESS")
        report = dict(rabbit="Rate limit exceeded", at=1800000010)
        self.tick(100, **report)
        self.tick(1809, **report)
        self.assertFalse(self.events("notice"))
        self.tick(1810, **report)
        self.assertEqual(1, len(self.events("notice")))
        run = self.tick(1820, rabbit="Rate limit exceeded")
        self.assertEqual("waiting", run["status"])
        self.assertIn("rate", run["blocker"]["reason"])

    def test_delay_notice_measured_from_start_not_promotion(self) -> None:
        self.begin(ci="SUCCESS")
        report = dict(rabbit="Review in progress", at=1800001200)
        self.tick(1200, **report)
        self.tick(3600, **report)
        self.assertFalse(self.events("notice"))
        self.tick(4800, **report)
        run = self.tick(5000, **report)
        self.assertEqual(1, len(self.events("notice")))
        self.assertIn(run["review"]["tested"], self.notice())
        self.assertEqual("queued", run["status"])

    def test_disconnected_runner_is_retried_only_three_times_on_the_same_commit(self) -> None:
        run = self.begin(runner=1)
        for attempt in (2, 3, 4):
            run = self.tick(30 * attempt, runner=attempt)
        self.assertIn("tests never ran", run["blocker"]["reason"])
        self.assertEqual([1, 2, 3], [e["job"] for e in self.events("rerun")])
        self.assertEqual(1, len(self.events("notice")))
        self.assertEqual(1, len(self.events("push")))

    def test_new_thread_after_checks_blocks_the_separate_jira_handoff(self) -> None:
        self.begin(ci="SUCCESS")
        (self.home / "late-finding").touch()
        run = self.tick(90, rabbit="Review completed")
        self.assertNotIn("handoff", run)
        self.assertFalse(self.events("jira-handoff"))

    def test_complete_current_pass_recovers_one_jira_handoff_and_stops(self) -> None:
        self.begin(ci="SUCCESS", rabbit="Review skipped")
        self.assertNotIn("handoff", self.tick(30, rabbit="Review skipped"))
        (self.home / "lose-handoff").touch()
        run = self.tick(90, rabbit="Review completed")
        self.assertEqual("handoff", run["stage"], run.get("error"))
        self.assertEqual("Review", run["handoff"]["status"])
        self.assertEqual(run["review"]["tested"], run["handoff"]["tested"])
        self.assertEqual(1, len(self.events("jira-handoff")))
        self.assertEqual(2, len(self.events("handoff")))
        body = self.events("jira-handoff")[0]["body"]
        assert isinstance(body, str)
        self.assertIn("ready for final review", body)
        self.assertIn(run["handoff"]["tested"], body)
        self.assertIn(bug.DRAFT, body)
        self.assertEqual("disabled_manually", self.schedule.read_text())
        self.tick(900, rabbit="Review completed", findings=["new"])
        self.assertEqual(1, len(self.events("review")))
        self.assertEqual(1, len(self.events("jira-handoff")))

    def test_fix_batches_are_grouped_recovered_once_and_limit_checked_after_third(self) -> None:
        self.begin(ci="SUCCESS")
        (self.home / "lose-fix").touch()
        for batch in range(1, 4):
            run = self.tick(batch * 100, rabbit="Review completed", findings=[batch, batch + 10])
            self.assertEqual(batch, run["checks"]["batches"], run.get("error"))
            self.assertNotIn("handoff", run)
        run = self.tick(400, rabbit="Review completed", findings=[4])
        self.assertEqual("waiting", run["status"])
        self.assertIn("discussion_r4", run["blocker"]["reason"])
        self.assertEqual(3, len(self.events("fix-push")))
        self.assertEqual(1, len(self.events("review")))
        self.assertEqual(4, len({event["execution"] for event in self.events("batch")}))
        self.assertEqual(6, len(self.events("reply")))
        self.assertEqual([], self.events("jira-handoff"))

    def test_revision_keeps_the_same_pr_fix_budget(self) -> None:
        run = self.begin(ci="SUCCESS")
        for batch in range(1, 4):
            self.tick(batch * 100, rabbit="Review completed", findings=[batch])
        (self.home / "plan.md").write_text(bug.PLAN + "Also test 1 10.")
        self.settings.write_text(json.dumps(dict(ci="SUCCESS")))
        self.cli(
            "revise",
            run["link"],
            "--revision",
            run["revision"],
            "--file",
            "spec.md",
            "--file",
            "plan.md",
            "--plan",
            "plan.md",
            "--target",
            bug.TARGET,
            "--yes",
        )
        current = self.tick(500, rabbit="Review completed", findings=[4])["issues"]["primary"]
        self.assertEqual("checks", current["stage"], current.get("error"))
        self.assertEqual(3, len(self.events("fix-push")))
        self.assertEqual(3, current["checks"]["batches"])
        self.assertIn("discussion_r4", current["blocker"]["reason"])

    def test_defer_only_costs_no_batch_and_handoff_requires_reply(self) -> None:
        self.begin(ci="SUCCESS")
        run = self.tick(100, rabbit="Review completed", findings=[0])
        self.assertEqual(1, len(self.events("reply")), run.get("error"))
        self.assertEqual(0, run["checks"]["batches"])
        self.assertEqual(1, len(self.events("jira-handoff")))
        self.assertEqual(0, len(self.events("fix-push")))

    def test_ci_diagnosis_pauses_before_repeating_a_prediction(self) -> None:
        run = self.begin(ci="FAILURE")
        self.assertEqual(1, len(self.events("fix-push")), run.get("error"))
        run = self.tick(100, ci="FAILURE")
        self.assertEqual("waiting", run["status"])
        self.assertEqual(1, len(self.events("fix-push")))
        self.assertIn("https://ci.invalid", self.notice())
        self.assertEqual(0, run["checks"]["batches"])

    def test_developer_push_waits_for_resume_and_retests_current_head_once(self) -> None:
        self.begin(ci="FAILURE")
        run = self.tick(100, ci="FAILURE")
        self.assertEqual("waiting", run["status"])
        peer = self.home / "peer"
        subprocess.run(["git", "clone", "-qb", bug.BRANCH, self.home / "fork", peer], check=True)
        (peer / "later").write_text("Developer fix")
        for command in (
            ["add", "."],
            [
                "-c",
                "user.name=dev",
                "-c",
                "user.email=dev@example.invalid",
                "commit",
                "-qm",
                "Fix CI",
            ],
            ["push", "-q"],
        ):
            subprocess.run(["git", *command], cwd=peer, check=True)
        latest = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=peer, text=True).strip()
        path = self.home / "draft.json"
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), head=latest)))
        self.settings.write_text(json.dumps(dict(ci="SUCCESS")))
        self.assertFalse(self.events("retest"))
        for _ in range(2):
            self.cli("resume", run["link"])
        final = json.loads(self.cli("status", run["link"]))
        self.assertEqual("queued", final["status"], final.get("error"))
        self.assertEqual([latest], [e["head"] for e in self.events("retested")])
        self.assertEqual(latest, final["checks"]["head"])
        self.assertEqual(1, len(self.events("answer")))
        self.assertEqual(1, len(self.events("Spec")))
        self.assertEqual(1, len(self.events("promote")))

    def test_monitor_reuses_pinned_workflow_after_upgrade(self) -> None:
        import time

        # Isolated Python restoration ignores PYTHONPATH, including a fixture clock.
        self.epoch = int(time.time()) - 120
        run = self.begin(ci="SUCCESS")
        with (self.checkout / "agentworks/checks.py").open("a") as f:
            f.write("\ndef advance(*args, **kwargs): raise AssertionError('new runtime')\n")
        # An edit is not an authorized release. First verify that the job is rejected.
        with self.assertRaises(subprocess.CalledProcessError):
            self.tick(30, rabbit="Review completed")
        self.assertFalse(self.events("handoff"))
        # Simulate a separately approved new installation while retaining A's manifest.
        from hashlib import sha1, sha256

        path = self.home / ".config/agentworks/installation-11.json"
        history = json.loads(path.read_bytes())
        managed = history["managed"]
        blob = (self.checkout / "agentworks/checks.py").read_bytes()
        managed["agentworks/checks.py"] = sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest()
        digests = {
            name: sha256((self.checkout / name).read_bytes()).hexdigest() for name in managed
        }
        history["release"] = sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()
        history["releases"][history["release"]] = managed
        path.write_text(json.dumps(history))
        final = self.tick(60, rabbit="Review completed")
        self.assertEqual("handoff", final["stage"])
        self.assertEqual(run["release"], final["release"])

    def test_rate_limit_supplied_deadline_and_deduplicated_feedback(self) -> None:
        self.begin(ci="SUCCESS")
        signal = dict(rabbit="Rate limit exceeded. Retry in 5 minutes", at=1800000050)
        self.tick(349, **signal)
        self.assertFalse(self.events("notice"))
        self.tick(350, **signal)
        self.assertEqual(1, len(self.events("notice")))
        self.tick(380, rabbit="Review completed", summary=9, findings=[9])
        self.assertEqual(1, len(self.events("reply")))
        final = self.tick(410, rabbit="Review completed")
        self.assertEqual("handoff", final["stage"], final.get("error"))
        self.assertEqual(1, final["checks"]["batches"])

    def test_clean_review_after_third_fix_uses_new_head_and_records_status_warning(self) -> None:
        run = self.begin(ci="SUCCESS")
        for number in range(1, 4):
            run = self.tick(number * 100, rabbit="Review completed", findings=[number])
            self.assertEqual(number, run["checks"]["batches"], run.get("error"))
        self.assertNotIn("handoff", self.tick(350, rabbit="Review in progress"))
        (self.home / "no-review").touch()
        final = self.tick(400, rabbit="Review completed")
        self.assertEqual(run["checks"]["head"], final["handoff"]["tested"])
        self.assertIn(bug.ISSUE, final["handoff"]["warning"])
        self.assertEqual("In Progress", final["handoff"]["status"])
        self.assertEqual(1, len(self.events("jira-handoff")))

    def test_failed_cleanup_never_repeats_handoff_or_loses_the_checkout(self) -> None:
        self.begin(ci="SUCCESS")
        (self.home / "fail-cleanup").touch()
        with self.assertRaises(subprocess.CalledProcessError):
            self.tick(100, rabbit="Review completed")
        (self.home / "fail-cleanup").unlink()
        (self.home / "previous").write_text("completed")
        final = self.tick(150, rabbit="Review completed")
        self.assertEqual("handoff", final["stage"])
        self.assertEqual(1, len(self.events("jira-handoff")))
        self.assertFalse(list(self.home.glob("aw-*")))

    def test_completed_check_started_before_promotion_is_stale(self) -> None:
        old = 1799999900
        self.begin(ci="SUCCESS", check_start=old, rabbit="Review in progress")
        run = self.tick(100, rabbit="Review completed", check_start=old)
        self.assertNotIn("handoff", run)
        self.assertEqual([], self.events("jira-handoff"))
        run = self.tick(300, rabbit="Review completed", check_start=1800000200)
        self.assertEqual("handoff", run["stage"])

    def test_latest_started_review_controls_handoff(self) -> None:
        self.begin(ci="SUCCESS")
        run = self.tick(210, rabbit="Review completed", check_start=1800000060, second=1800000180)
        self.assertEqual([], self.events("jira-handoff"))
        self.assertEqual("active", self.schedule.read_text())
        self.assertEqual("Review in progress", run["checks"]["signal"]["description"])
        self.tick(240, rabbit="Review completed", check_start=1800000060)
        self.assertEqual([], self.events("jira-handoff"))
        run = self.tick(300, rabbit="Review completed", check_start=1800000180)
        self.assertEqual("handoff", run["stage"])

    def test_draft_check_in_promotion_second_cannot_finish_new_review(self) -> None:
        self.begin(ci="SUCCESS", check_start=1800000000, rabbit="Review in progress")
        self.tick(90, rabbit="Review completed", check_start=1800000000)
        self.assertEqual([], self.events("jira-handoff"))
        run = self.tick(180, rabbit="Review completed", check_start=1800000095)
        self.assertEqual("handoff", run["stage"])

    def test_replacement_review_gets_its_own_hour(self) -> None:
        self.begin(ci="SUCCESS")
        self.tick(500, rabbit="Review in progress", check_start=1800000400)
        replacement = dict(rabbit="Review in progress", check_start=1800003500)
        self.tick(3800, **replacement)
        self.tick(4100, **replacement)
        self.assertEqual([], self.events("notice"))
        self.tick(7100, **replacement)
        self.assertEqual(1, len(self.events("notice")))
        self.assertIn("hour", self.notice())

    def test_missing_signal_preserves_supplied_retry_time(self) -> None:
        self.begin(ci="SUCCESS")
        self.tick(300, rabbit="Rate limit exceeded. Retry in 90 minutes", at=1800000200)
        self.tick(2000)
        self.assertEqual([], self.events("notice"))
        self.tick(5600)
        self.tick(5601)
        self.assertEqual(1, len(self.events("notice")))
        self.assertIn("Retry after rate limit", self.notice())
        run = self.tick(5700, rabbit="Rate limit exceeded")
        self.assertIn("rate limit repeated", run["blocker"]["reason"])

    def test_unchanged_deferred_thread_keeps_its_reply_after_fix_push(self) -> None:
        self.begin(ci="SUCCESS")
        self.tick(50, rabbit="Review completed", findings=[0, 1])
        run = self.tick(250, rabbit="Review completed", findings=[0])
        self.assertEqual(2, len(self.events("reply")))
        self.assertEqual(1, len(self.events("batch")))
        self.assertEqual(1, run["checks"]["batches"])
        self.assertEqual("handoff", run["stage"])

    def test_handoff_warning_cannot_mask_a_changed_jira_status(self) -> None:
        self.begin(ci="SUCCESS")
        (self.home / "no-review").touch()
        (self.home / "closed-status").touch()
        run = self.tick(50, rabbit="Review completed")
        self.assertEqual("failed", run["status"])
        self.assertNotIn("handoff", run)
        self.assertIn("Unverified Jira handoff", run["error"])

    def test_manual_merge_permission_cannot_move_between_installations(self) -> None:
        (self.home / "fault").write_text("different-installation")
        error = self.cli(
            "submit",
            "--file",
            "plan.md",
            "--plan",
            "plan.md",
            "--target",
            "team/app",
            "--yes",
            success=False,
        )
        self.assertIn("manual merge", error)
        self.assertFalse((self.checkout / "runs").exists())
        self.assertFalse(self.events("promote"))
