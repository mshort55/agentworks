"""Exercise approved plans through the installed workflow and offline services."""

import json
from collections.abc import Mapping

from test_delivery import DeliveryFixture, Run


def ticket(name: str, kind: str = "Task", **fields: object) -> dict[str, object]:
    item = dict(
        id=name,
        type=kind,
        title=name,
        outcome="Expose " + name,
        target="team/app",
        push_target="dev/app",
        push_remote="team-fork",
        pr=name,
        base="main",
        branch="feature/" + name,
        required_checks=["git diff --check HEAD^ HEAD"],
        depends_on=[],
    )
    return dict(item, **fields)


class ParallelFixture(DeliveryFixture):
    def start(self, *items: Mapping[str, object]) -> Run:
        (self.home / "mode").write_text("")
        (self.home / "tickets.json").write_text(json.dumps(items))
        args = ["submit", "--file", "tickets.json", "--plan", "tickets.json", "--yes"]
        targets: set[str] = set()
        for item in items:
            target = item["target"]
            assert isinstance(target, str)
            targets.add(target)
        for repo in sorted(targets):
            args.extend(["--target", repo])
        return json.loads(self.cli("status", self.cli(*args).strip()))


class Parallel(ParallelFixture):
    def test_task_under_existing_epic_uses_full_delivery_path(self) -> None:
        run = self.start(ticket("config", epic="ENG-1"))
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertEqual("ENG-1", run["issue"]["parent"])
        self.assertEqual("feature/config", run["draft"]["branch"])
        self.assertEqual(run["implementation"]["tested"], run["review"]["reviewed"])

    def test_independent_changes_have_distinct_reviews_and_status(self) -> None:
        run = self.start(ticket("config", "Story"), ticket("options", "Story"))
        self.assertEqual("delivery", run["stage"], run.get("blocker"))
        self.assertEqual(["checks", "checks"], [r["stage"] for r in run["issues"].values()])
        self.assertEqual(2, len({r["draft"]["pr"] for r in run["issues"].values()}))
        self.assertEqual(2, len(self.events("Spec")))
        self.assertEqual(2, len(self.events("Standards")))

    def test_parallel_work_retests_stale_heads_before_releasing_dependent_once(self) -> None:
        story = ticket("config", "Story", epic="ENG-1")

        def child(name: str, *needs: str) -> dict[str, object]:
            return dict(
                story,
                type="Sub-task",
                id=name,
                parent="config",
                epic=None,
                depends_on=["integrate:" + identity for identity in needs],
            )

        children = [child("alpha"), child("beta"), child("combined", "alpha", "beta")]
        for item in children:
            del item["epic"]
        run = self.start(story, *children)
        self.assertEqual("delivery", run["stage"], run.get("error"))
        primary = run["issues"]["config"]
        self.assertEqual("checks", primary["stage"], primary.get("error", primary.get("blocker")))
        self.assertEqual(3, len(primary["children"]))
        self.assertEqual(4, len({r["reference"] for r in [primary, *primary["children"].values()]}))
        self.assertEqual(
            ["ENG-10"] * 3, [r["issue"]["parent"] for r in primary["children"].values()]
        )
        self.assertEqual(
            ["Review"] * 3, [r["transition"]["status"] for r in primary["children"].values()]
        )
        starts = self.events("work")
        self.assertEqual(4, len(starts))
        self.assertEqual(3, len({event["directory"] for event in starts}))
        self.assertEqual(starts[0]["start"], starts[1]["start"])
        self.assertNotEqual(starts[0]["start"], starts[2]["start"])
        self.assertEqual("combined", starts[-1]["name"])
        self.assertEqual(["alpha", "beta"], starts[-1]["present"])
        self.assertEqual(
            ["ENG-10", "ENG-11", "ENG-12", "ENG-13"], self.events("scope")[0]["issues"]
        )
        self.assertEqual(1, len(self.events("draft")))
        self.assertEqual(1, len(self.events("Spec")))
        self.assertEqual(["ENG-11", "ENG-12"], self.events("blocks")[0]["keys"])

    def test_upstream_key_after_resume_links_waiting_consumer(self) -> None:
        (self.home / "project").touch()
        run = self.start(ticket("library"), ticket("client", depends_on=["merge:library"]))
        self.assertFalse(self.events("links"))
        for _ in range(2):
            self.cli("resume", run["link"], "--issue", "library", "--answer", "ENG")
        current = json.loads(self.cli("status", run["run"]))["issues"]
        self.assertEqual([["ENG-10"]], [e["keys"] for e in self.events("blocks")])
        self.assertFalse(any(e["item"] == "client" for e in self.events("implement")))
        (self.home / "merged").touch()
        self.cli("check-pr", current["library"]["draft"]["pr"])
        self.assertEqual(["library", "client"], [e["item"] for e in self.events("implement")])

    def test_dependency_watch_never_executes_in_a_replacement_sandbox(self) -> None:
        run = self.start(ticket("library"), ticket("client", depends_on=["merge:library"]))
        client = run["issues"]["client"]
        name = client["sandbox"]
        metadata = self.home / name / "metadata"
        original = json.loads(metadata.read_bytes())
        replacement = dict(original, id="unrelated")
        metadata.write_text(json.dumps(replacement))
        before = len(self.requests())
        self.cli("check-pr", run["issues"]["library"]["draft"]["pr"], success=False)
        commands = [
            call for call in self.requests()[before:] if call[0] == "openshell" and name in call
        ]
        self.assertTrue(any("get" in call for call in commands))
        self.assertFalse(any("exec" in call or "delete" in call for call in commands))
        self.assertEqual(replacement, json.loads(metadata.read_bytes()))
        metadata.write_text(json.dumps(original))
        self.cli("check-pr", run["issues"]["library"]["draft"]["pr"])
        self.assertTrue(any("exec" in call and name in call for call in self.requests()[before:]))

    def test_verified_merge_releases_once_while_package_needs_manual_resume(self) -> None:
        run = self.start(
            ticket("library"),
            ticket("client", depends_on=["merge:library"]),
            ticket("package", depends_on=["release:library"]),
        )
        self.assertEqual(["library"], [r["item"] for r in self.events("implement")])
        self.assertEqual("prerequisite", run["issues"]["client"]["stage"])
        self.assertEqual("prerequisite", run["issues"]["package"]["stage"])
        pr = run["issues"]["library"]["draft"]["pr"]
        (self.home / "merged").touch()
        self.cli("check-pr", pr)
        self.cli("check-pr", pr, success=False)
        after = json.loads(self.cli("status", run["run"]))["issues"]
        self.assertEqual(["library", "client"], [r["item"] for r in self.events("implement")])
        self.assertEqual("checks", after["client"]["stage"])
        self.assertEqual("release", after["package"]["stage"])
        self.assertEqual("a" * 40, after["client"]["gates"]["library"]["merge"])
        self.assertFalse(self.events("release"))

    def resume(self, run: Run, target: str) -> Run:
        self.cli("resume", run["link"], "--issue", target)
        return json.loads(self.cli("status", run["run"]))["issues"][target]

    def test_unmerged_replacement_keeps_installable_release_condition(self) -> None:
        run = self.start(ticket("library"), ticket("client", depends_on=["release:library"]))
        pr = run["issues"]["library"]["draft"]["pr"]
        (self.home / "closed").touch()
        self.cli("check-pr", pr)
        after = json.loads(self.cli("status", run["run"]))["issues"]
        self.assertEqual("closed-dependency", after["client"]["stage"])
        self.assertIn("ENG-11", after["client"]["blocker"]["discussion"])
        self.assertEqual("disabled_manually", (self.home / "schedule").read_text())
        waiting = self.resume(run, "client")
        self.assertEqual("release", waiting["gates"]["library"]["condition"])
        self.assertEqual("active", (self.home / "schedule").read_text())
        self.cli("check-pr", pr[:-1] + "8")
        self.assertEqual("disabled_manually", (self.home / "schedule").read_text())
        waiting = self.resume(run, "client")
        self.assertEqual("waiting", waiting["status"])
        self.assertIn("1.4.2", waiting["blocker"]["reason"])
        (self.home / "installable").touch()
        self.assertEqual(1, len(self.events("implement")))
        ready = self.resume(run, "client")
        self.assertEqual("1.4.2", ready["gates"]["library"]["release"]["version"])
        self.assertEqual("checks", ready["stage"])
        self.resume(run, "client")
        self.assertEqual(2, len(self.events("implement")))

    def two_repos(self) -> Run:
        import shutil
        import subprocess

        site = self.home / "site"
        shutil.copytree(self.product, site)
        (site / "AGENTS.md").write_text("Run git status --porcelain. Use project UI.\n")
        for command in (["branch", "-m", "stable"], ["commit", "-qam", "Use site conventions"]):
            subprocess.run(["git", *command], cwd=site, env=self.env, check=True)
        return self.start(
            ticket("app"),
            ticket(
                "site",
                target="team/site",
                base="stable",
                push_target="team/site",
                push_remote="publish",
                required_checks=["git status --porcelain"],
            ),
        )

    def test_other_repository_keeps_its_base_push_target_and_commands(self) -> None:
        run = self.two_repos()
        primary = run["issues"]["site"]
        self.assertEqual("checks", primary["stage"], primary.get("error"))
        self.assertEqual("UI-11", primary["issue"]["key"])
        for k, value in dict(
            base="stable",
            push_target="team/site",
            destination="team/site",
            push_remote="publish",
            checks={"git status --porcelain": "passed"},
        ).items():
            self.assertEqual(value, primary["draft"][k])

    def test_malformed_grouping_or_cycle_blocks_all_jira_creation(self) -> None:
        one, two = ticket("one", depends_on=["merge:two"]), ticket("two", depends_on=["merge:one"])
        for other in (
            two,
            dict(two, depends_on=[], branch=one["branch"]),
            dict(two, type="Sub-task", parent="one"),
        ):
            run = self.start(one, other)
            self.assertEqual("failed", run["status"])
        self.assertFalse(self.events("jira"))

    def test_conflict_uses_fresh_resolver_and_tests_both_changes(self) -> None:
        story = ticket("commands", "Story")
        children = [
            dict(story, id=name, type="Sub-task", parent="commands") for name in ("alpha", "beta")
        ]
        (self.home / "conflicting").touch()
        run = self.start(story, *children)
        self.assertEqual(1, len(self.events("resolve")))
        self.assertEqual("checks", run["issues"]["commands"]["stage"])
        import subprocess

        data = subprocess.check_output(
            ["git", "show", "feature/commands:commands.txt"], cwd=self.home / "fork1"
        )
        self.assertEqual(b"alpha\nbeta\n", data)

    def test_child_retry_checks_the_retained_checkout_before_git_or_jira(self) -> None:
        story = ticket("commands", "Story")
        (self.home / "missing-checks").touch()
        run = self.start(story, dict(story, id="alpha", type="Sub-task", parent="commands"))
        held = run["issues"]["commands"]
        self.assertEqual("failed", held["children"]["alpha"]["status"])
        name = held["sandbox"]
        metadata = self.home / name / "metadata"
        metadata.write_text(
            json.dumps(dict(json.loads(metadata.read_bytes()), id="other-resource"))
        )
        before = len(self.requests())
        self.cli("retry", run["link"], "--issue", "alpha")
        commands = [call for call in self.requests()[before:] if call[0] == "openshell"]
        self.assertFalse(any("exec" in call for call in commands))
        self.assertTrue(any("get" in call and name in call for call in commands))

    def test_missing_evidence_holds_only_the_affected_work(self) -> None:
        story = ticket("commands", "Story")
        children = [
            dict(story, id=name, type="Sub-task", parent="commands") for name in ("alpha", "beta")
        ]
        (self.home / "missing-checks").touch()
        run = self.start(story, *children, ticket("independent"))
        held = run["issues"]["commands"]
        self.assertNotIn("draft", held)
        self.assertEqual("failed", held["children"]["alpha"]["status"])
        self.assertEqual("Review", held["children"]["beta"]["transition"]["status"])
        self.assertEqual("checks", run["issues"]["independent"]["stage"])
        self.assertEqual(["independent"], [e["item"] for e in self.events("draft")])

    def test_reject_direct_base_push_before_any_jira_work(self) -> None:
        story = ticket("unsafe", "Story", branch="main", push_target="team/app")
        run = self.start(story, dict(story, id="part", type="Sub-task", parent="unsafe"))
        self.assertEqual("failed", run["status"])
        self.assertFalse(self.events("jira"))

    def test_two_children_cannot_share_a_jira_key(self) -> None:
        (self.home / "duplicate-key").touch()
        story = ticket("flow", "Story")
        run = self.start(
            story,
            dict(story, id="first", type="Sub-task", parent="flow"),
            dict(
                story, id="second", type="Sub-task", parent="flow", depends_on=["integrate:first"]
            ),
        )
        primary = run["issues"]["flow"]
        self.assertEqual("failed", primary["children"]["second"]["status"])
        self.assertFalse(self.events("links"))
        self.assertFalse(self.events("draft"))

    def test_repeat_interruption_pauses_only_links_operation(self) -> None:
        (self.home / "interrupt-links").touch()
        run = self.start(ticket("first"), ticket("client", depends_on=["merge:first"]))
        self.assertEqual("failed", run["issues"]["client"]["status"])
        self.assertEqual("checks", run["issues"]["first"]["stage"])
        self.assertEqual(2, len(self.events("links")))

    def test_child_transition_failure_keeps_recovery_on_that_child(self) -> None:
        (self.home / "wrong-transition").touch()
        story = ticket("flow", "Story")
        run = self.start(story, dict(story, id="first", type="Sub-task", parent="flow"))
        primary = run["issues"]["flow"]
        self.assertEqual("failed", primary["children"]["first"]["status"])
        self.assertFalse(self.events("draft"))

    def test_bug_children_cannot_bypass_regression_evidence(self) -> None:
        story = ticket("flow", "Bug")
        run = self.start(story, dict(story, id="first", type="Sub-task", parent="flow"))
        primary = run["issues"]["flow"]
        self.assertEqual("failed", primary["status"])
        self.assertFalse(self.events("draft"))

    def test_wait_routes_to_verified_issue_and_continues_other_work(self) -> None:
        (self.home / "decision").touch()
        run = self.start(
            ticket("decision"), ticket("consumer", depends_on=["merge:decision"]), ticket("other")
        )
        first = run["issues"]["decision"]
        self.assertEqual("https://jira.invalid/browse/ENG-10", first["blocker"]["discussion"])
        self.assertEqual("checks", run["issues"]["other"]["stage"])
        self.assertEqual("prerequisite", run["issues"]["consumer"]["stage"])

    def test_overlapping_watches_release_the_consumer_only_once(self) -> None:
        import subprocess

        run = self.start(ticket("origin"), ticket("consumer", depends_on=["merge:origin"]))
        (self.home / "merged").touch()
        env = dict(
            self.job("schedule"),
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_SHA=run["revision"],
            GITHUB_REF="refs/heads/main",
            GITHUB_EVENT_NAME="schedule",
            GITHUB_RUN_ATTEMPT="1",
        )
        jobs = [
            subprocess.Popen(
                ["python3", "-m", "agentworks.actions"],
                cwd=self.checkout,
                env=dict(env, GITHUB_RUN_ID=attempt),
            )
            for attempt in ("40", "41")
        ]
        self.assertEqual([0, 0], [job.wait(timeout=60) for job in jobs])
        self.assertEqual(
            ["origin", "consumer"], [event["item"] for event in self.events("implement")]
        )

    def test_combined_bug_requires_verified_before_and_after(self) -> None:
        (self.home / "verified-bug").touch()
        bug = ticket("pages", "Bug")
        run = self.start(bug, dict(bug, id="count", type="Sub-task", parent="pages"))
        primary = run["issues"]["pages"]
        self.assertEqual("checks", primary["stage"], primary.get("error"))
        self.assertEqual("1", primary["implementation"]["before"])
        self.assertEqual("2", primary["implementation"]["after"])
        self.assertEqual("python3 pages.py 11 10", primary["implementation"]["regression"])

    def test_cross_primary_duplicate_jira_key_cannot_create_a_second_draft(self) -> None:
        (self.home / "duplicate-key").touch()
        a, b = ticket("left", "Story"), ticket("right", "Story")
        run = self.start(
            a,
            dict(a, id="first", type="Sub-task", parent="left"),
            b,
            dict(b, id="second", type="Sub-task", parent="right"),
        )
        statuses = [
            child["status"]
            for primary in run["issues"].values()
            for child in primary["children"].values()
        ]
        self.assertCountEqual(["complete", "failed"], statuses)
        self.assertEqual(1, len(self.events("draft")))

    def test_same_pr_number_keeps_watches_review_and_recovered_handoffs_separate(self) -> None:
        (self.home / "same-number").touch()
        signals = self.home / "signals"
        import time

        signals.write_text(json.dumps(dict(ci="SUCCESS", rabbit="Review skipped", at=time.time())))
        run = self.two_repos()
        app, site = ("https://github.com/team/" + name + "/pull/42" for name in ("app", "site"))
        self.assertEqual([app, site], [node["draft"]["pr"] for node in run["issues"].values()])
        signals.write_text(
            json.dumps(dict(promoted="SUCCESS", rabbit="Review completed", at=time.time()))
        )
        self.cli("check-pr", site)
        after = json.loads(self.cli("status", run["link"]))["issues"]
        self.assertEqual(run["issues"]["app"], after["app"])
        self.assertEqual(site, after["site"]["handoff"]["pr"])
        completed = signals.read_text()
        signals.write_text("{}")
        self.cli("review-pr", site)
        signals.write_text(completed)
        self.cli("check-pr", app)
        rows = json.loads(self.cli("status", run["link"]))["issues"]
        for name, key, pr in (("site", "UI-11", site), ("app", "ENG-10", app)):
            issue = json.loads((self.home / (key + ".json")).read_bytes())
            self.assertEqual([pr], issue["links"])
            self.assertEqual(1, len(issue["comments"]))
            self.assertIn(pr, issue["comments"][0])
            self.assertEqual({}, rows[name]["checks"]["retries"])
            self.assertTrue((self.checkout / "writers/team" / name / "42.json").exists())
        self.assertEqual(["site", "site", "app"], [row["item"] for row in self.events("handoff")])
