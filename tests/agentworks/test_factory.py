"""Exercise the terminal and installed Actions entry points with disposable services."""

from __future__ import annotations

import atexit
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from time import time
from typing import TYPE_CHECKING

import runner
from skill_inputs import expected as expected_inputs

if TYPE_CHECKING:
    from test_readiness import Readiness

ROOT = Path(__file__).resolve().parents[2]


class Installations:
    """Own one ready template for this worker and give each case a writable copy."""

    def __init__(self) -> None:
        self._template: Readiness | None = None
        self._inputs = b""
        self._environment = b""
        self._started = 0.0
        self.builds = 0
        self.misses = 0
        self.hits = 0

    def clear(self) -> None:
        previous, self._template = self._template, None
        if previous is not None and not previous.doCleanups():
            raise RuntimeError("Could not clean up the installation template")

    def _build(self) -> Readiness:
        from test_readiness import Readiness

        fixture = Readiness()
        try:
            fixture.setUp()
            fixture.setup()
            fixture.tick(400)
            (fixture.home / "advance").unlink()
            fixture.assertEqual("ready", fixture.setup("--plan")["capabilities"]["delivery"])
        except BaseException:
            fixture.doCleanups()
            raise
        return fixture

    @staticmethod
    def _stage_inputs() -> bytes:
        """Bind reuse to staged sources, Worker skills and synthetic service inputs."""
        digest = sha256()
        for directory in ("bin", "automation", "skills", "tests/agentworks"):
            for path in sorted((ROOT / directory).rglob("*")):
                if "__pycache__" in path.parts:
                    continue
                if path.is_symlink():
                    raise ValueError("Unsafe installation input")
                if path.is_file():
                    digest.update(str(path.relative_to(ROOT)).encode() + b"\0")
                    digest.update(sha256(path.read_bytes()).digest())
        return digest.digest()

    @staticmethod
    def _credentials(template: Readiness) -> bytes:
        return sha256(json.dumps(template.env, sort_keys=True).encode()).digest()

    def copy_to(self, home: Path) -> dict[str, str]:
        # Registry and permissions evidence use wall time and expire after one hour.
        now = time()
        template = self._template
        inputs = self._stage_inputs()
        if (
            template is None
            or not 0 <= now - self._started < 1800
            or self._inputs != inputs
            or self._environment != self._credentials(template)
        ):
            self.clear()
            self.misses += 1
            template = self._build()
            self._inputs = inputs
            self._environment = self._credentials(template)
            self._template = template
            self._started = now
            self.builds += 1
            reused = False
        else:
            reused = True
        shutil.copytree(template.home, home, symlinks=True, dirs_exist_ok=True)
        if reused:
            self.hits += 1
        return {
            key: value.replace(str(template.home), str(home)) for key, value in template.env.items()
        }


installations = Installations()
atexit.register(installations.clear)


class Commands(unittest.TestCase):
    root: Path
    home: Path
    env: dict[str, str]

    def advance_clock(self, seconds: int) -> None:
        (self.home / "advance").write_text(str(seconds))
        subprocess.run(
            ["gh", "dispatch", "schedule"],
            env=self.env,
            cwd=self.home,
            check=True,
            stdout=subprocess.DEVNULL,
        )

    def cli(self, *args: str, success: bool = True) -> str:
        p = subprocess.run(
            [ROOT / "bin/agentworks", *args],
            env=self.env,
            cwd=self.home,
            capture_output=True,
            text=True,
        )
        self.assertEqual(success, p.returncode == 0, p.stderr + p.stdout)
        return p.stdout if success or args[0] == "setup" else p.stderr

    def requests(self) -> list[list[str]]:
        return [json.loads(x) for x in (self.home / "history").read_text().splitlines()]

    def invoke_skill(self, *arguments: str, success: bool = True) -> str:
        # A controlled laptop agent follows the skill's documented command literally.
        skill = (ROOT / "skills/agentworks-automated/SKILL.md").read_text()
        templates = re.findall(r"`(agentworks [a-z-]+ [^`]+)`", skill)
        (prefix,) = [t.split()[:2] for t in templates if t.split()[1] == arguments[0]]
        p = subprocess.run(
            [*prefix, *arguments[1:]],
            cwd=self.home,
            capture_output=True,
            text=True,
            env=dict(self.env, PATH=str(ROOT / "bin") + ":" + self.env["PATH"]),
        )
        self.assertEqual(success, p.returncode == 0, p.stderr + p.stdout)
        return p.stdout if success else p.stderr


class FactoryFixture(Commands):
    def setUp(self) -> None:
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.env = installations.copy_to(self.home)
        (self.home / "delivery").touch()
        (self.home / "git").symlink_to(Path(__file__).with_name("service.py").resolve())
        self.setup = ["setup", "--github-user", "dev", "--target", "team/app"]
        self.checkout = self.home / "checkout"
        runner.serve(self, self.home)
        self.plan = self.home / "plan.txt"
        self.plan.write_text("Approved Bug ENG-42")
        self.selection = ["--file", "plan.txt", "--target", "team/app", "--yes"]

    def job(self, event: str = "push") -> dict[str, str]:
        return runner.job(self.env, event)

    def interrupted_validation(
        self, operation: str = "submit", plan: str = "plan.txt"
    ) -> tuple[str, dict[str, str], Path, dict[str, str]]:
        (self.home / "crash").touch()
        self.cli(operation, *self.selection, "--plan", plan, success=False)
        collection = "validations" if operation == "validate" else "runs"
        (run,) = (self.checkout / collection).glob("*.json")
        original = json.loads(run.read_bytes())
        self.plan.write_text("Not the approved plan")
        event = self.home / "completed.json"
        event.write_text(
            json.dumps(
                dict(
                    workflow_run=dict(
                        id=12,
                        run_attempt=1,
                        event="push",
                        name="agentworks",
                        path=".github/workflows/agentworks.yml",
                        head_repository={"full_name": "dev/agentworks-actions", "id": 22},
                        head_branch="main",
                        head_sha=original["revision"],
                        actor={"login": "dev", "id": 11},
                        triggering_actor={"login": "dev", "id": 11},
                        status="completed",
                        conclusion="failure",
                    )
                )
            )
        )
        (self.home / "origin").write_bytes(event.read_bytes())
        env = dict(
            self.job("workflow_run"),
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_SHA="f" * 40,
            GITHUB_REF="refs/heads/main",
            GITHUB_RUN_ID="13",
            GITHUB_RUN_ATTEMPT="1",
            GITHUB_EVENT_NAME="workflow_run",
            GITHUB_EVENT_PATH=str(event),
        )
        listener = self.checkout / ".github/workflows/agentworks-recover.yml"
        self.assertTrue(listener.exists(), "No workflow completion listener")
        command = next(
            line.split("run: ")[1]
            for line in listener.read_text().splitlines()
            if line.strip().startswith("- run: ")
        )
        return command, env, run, original


class Factory(FactoryFixture):
    def test_unverified_controls_never_dispatch_or_upload_an_answer(self) -> None:
        self.plan.write_text("Unresolved first plan")
        link = self.cli("submit", *self.selection, "--plan", "plan.txt").strip()
        before = self.requests()
        (self.home / "fault").write_text("missing-controls")
        for args in (
            ("resume", link, "--answer", "private"),
            ("retry", link),
            ("review-pr", "https://github.com/team/app/pull/1"),
            ("check-pr", "https://github.com/team/app/pull/1"),
        ):
            self.assertIn("AGENTWORKS_CONTROLS", self.cli(*args, success=False))
        self.assertFalse(any("PUT" in c for c in self.requests()[len(before) :]))
        self.assertEqual(link, json.loads(self.cli("status", link))["link"])

    def test_revise_requires_the_approved_revision(self) -> None:
        link = self.cli("submit", *self.selection, "--plan", "plan.txt").strip()
        self.plan.write_text("Replacement")
        before = list(self.checkout.glob("requests/*.json"))
        args = ["revise", link, *self.selection, "--plan", "plan.txt"]
        self.assertIn("--revision", self.cli(*args, success=False))
        self.assertIn("fresh approval", self.cli(*args, "--revision", "f" * 40, success=False))
        self.assertEqual(before, list(self.checkout.glob("requests/*.json")))

    def test_idle_schedule_never_opens_a_worker_registration(self) -> None:
        workflows = self.checkout / ".github/workflows"
        schedule = (workflows / "agentworks-watch.yml").read_text()
        recovery = (workflows / "agentworks-recover.yml").read_text()
        self.assertNotIn("self-hosted", schedule + recovery)
        self.assertNotIn(
            "AGENTWORKS_WORKER_CLIENT_SECRET", recovery.split("record-interruption:")[1]
        )
        before = len(self.requests())
        subprocess.run(
            ["python3", "-m", "agentworks.actions"],
            env=self.job("schedule"),
            cwd=self.checkout,
            check=True,
        )
        self.assertFalse(any(c[0] == "openshell" for c in self.requests()[before:]))

    def test_schedule_requires_current_exclusive_access_and_a_running_job(self) -> None:
        for fault in (
            "invitation",
            "key",
            "settings",
            "writer",
            "job-stopped",
            "job-runner",
            "job-duplicate",
            "environment",
            "app-writer",
        ):
            with self.subTest(fault=fault):
                (self.home / "fault").write_text(fault)
                before = len(self.requests())
                job = subprocess.run(
                    ["python3", "-m", "agentworks.actions"],
                    env=self.job("schedule"),
                    cwd=self.checkout,
                    capture_output=True,
                )
                self.assertNotEqual(0, job.returncode)
                calls = self.requests()[before:]
                self.assertFalse(any(c[0] == "openshell" or "PUT" in c for c in calls))

    def test_check_now_cannot_follow_a_replaced_or_future_watch(self) -> None:
        import hashlib

        run = "a" * 64
        pr = "https://github.com/team/app/pull/42"
        path = self.checkout / "runs" / (run + ".json")
        path.parent.mkdir()
        watch = dict(
            run=run,
            stage="checks",
            status="queued",
            draft=dict(pr=pr),
            revision="b" * 40,
            execution="d" * 32,
            watch_due=9999999999,
        )
        path.write_text(json.dumps(watch))
        old = set(self.checkout.glob("requests/*.json"))
        (self.home / "offline").touch()
        self.cli("check-pr", pr)
        (request,) = set(self.checkout.glob("requests/*.json")) - old
        sha = hashlib.sha1(request.read_bytes()).hexdigest()
        (self.home / sha).write_text("requests/" + request.name)
        snapshot = self.home / "snapshots" / sha / "requests" / request.name
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(request.read_bytes())
        watch.update(execution="e" * 32)
        path.write_text(json.dumps(watch))
        before = len(self.requests())
        for env in (self.job("schedule"), dict(self.job(), GITHUB_SHA=sha)):
            subprocess.run(
                ["python3", "-m", "agentworks.actions"], env=env, cwd=self.checkout, check=True
            )
        self.assertEqual(watch, json.loads(path.read_bytes()))
        self.assertFalse(any(c[0] == "openshell" for c in self.requests()[before:]))

    def test_previous_setup_cannot_authorize_another_release(self) -> None:
        (self.checkout / "agentworks/gateway.py").write_text("# unexpected installation")
        self.assertIn(
            "setup", self.cli("submit", *self.selection, "--plan", "plan.txt", success=False)
        )
        self.assertEqual(1, len(list(self.checkout.glob("requests/*"))))

    def test_only_approved_bytes_travel_and_lost_receipt_is_reusable(self) -> None:
        source = self.home / "source"
        source.mkdir()
        subprocess.run(["git", "init", "-q", source], env=self.env, check=True)
        (source / ".gitignore").write_text("*.rst\n")
        note = source / "ignored.rst"
        note.write_bytes(b"\x00\xff\r\n")
        (source / "private").write_text("secret")
        args = ["submit", *self.selection, "--file", "source/ignored.rst", "--plan", "plan.txt"]
        (self.home / "offline").touch()
        (self.home / "lost-receipt").touch()
        self.cli(*args, success=False)
        url = self.cli(*args).strip()
        self.assertTrue(url.startswith("https://github.com/dev/agentworks-actions/"))
        self.assertTrue((self.checkout / "runs" / url.split("/")[-1]).is_file())
        note.write_bytes(b"edited")
        self.plan.unlink()
        requests = list(self.checkout.glob("requests/*.json"))
        self.assertEqual(2, len(requests))
        snapshot = next(x for x in requests if json.loads(x.read_bytes())["operation"] == "submit")
        value = json.loads(snapshot.read_bytes())["selection"]
        self.assertEqual(["plan.txt"], value["plans"])
        self.assertEqual(["team/app"], value["targets"])
        self.assertEqual({"plan.txt", "source/ignored.rst"}, set(value["files"]))
        self.assertEqual("AP8NCg==", value["files"]["source/ignored.rst"])
        self.assertEqual(b"", subprocess.check_output(["git", "-C", source, "ls-files"]))
        before = len(self.requests())
        self.assertIn("queued", self.cli("status", url))
        self.assertTrue(all("GET" in call for call in self.requests()[before:]))

    def test_explicit_validation_saves_private_report_and_replay_starts_nothing(self) -> None:
        url = self.cli("validate", *self.selection, "--plan", "plan.txt").strip()
        self.assertIn("/validations/", url)
        self.assertFalse((self.checkout / "runs").exists())
        self.assertFalse((self.home / "issues.json").exists())
        self.assertFalse((self.home / "jira.json").exists())
        receipt = json.loads(self.cli("status", url))
        self.assertEqual("validated", receipt["stage"])
        self.assertEqual("ENG-42", receipt["plan"][0]["key"])
        self.assertEqual(40, len(receipt["revision"]))
        self.assertEqual(url, receipt["link"])
        env = dict(
            self.job(),
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_SHA=receipt["revision"],
            GITHUB_REF="refs/heads/main",
        )
        subprocess.run(
            ["python3", "-m", "agentworks.actions"], env=env, cwd=self.checkout, check=True
        )
        self.assertEqual(3, sum(call[:2] == ["codex", "exec"] for call in self.requests()))
        self.assertFalse(list(self.home.glob("aw-*")))

    def test_validation_saves_ownership_and_full_execution_before_cleanup(self) -> None:
        url = self.cli("validate", *self.selection, "--plan", "plan.txt").strip()
        receipt = json.loads(self.cli("status", url))
        self.assertEqual("validated", receipt["stage"])
        (worker,) = (self.checkout / "workers" / receipt["validation"]).glob("*.json")
        actual = json.loads(worker.read_bytes())["worker"]
        name = actual["name"]
        self.assertRegex(name, r"^aw-[a-z0-9]{1,16}$")
        saved = json.loads((self.checkout / "sandboxes" / (name + ".json")).read_bytes())
        self.assertEqual(receipt["execution"], saved["execution"])
        self.assertEqual(name, saved["name"])
        self.assertEqual("read-only", saved["role"])
        self.assertEqual(actual["id"], saved["id"])
        self.assertEqual(actual["image"], saved["image"])
        calls = self.requests()
        (create,) = [
            call for call in calls if "create" in call and "--name" in call and name in call
        ]
        self.assertIn("agentworks=" + saved["marker"], create)
        writes = [
            i
            for i, call in enumerate(calls)
            if "PUT" in call and call[2].endswith("/sandboxes/" + name + ".json")
        ]
        self.assertLess(min(writes), calls.index(create))
        self.assertFalse((self.home / name).exists())

    def test_non_fork_must_not_be_approved_for_push(self) -> None:
        (self.home / "target-fault").write_text("team/app parent")
        error = self.cli("submit", *self.selection, "--plan", "plan.txt", success=False)
        self.assertIn("fork", error)
        self.assertFalse((self.checkout / "runs").exists())

    def test_each_delivery_target_must_pass_before_queueing(self) -> None:
        fault = self.home / "target-fault"
        args = [*self.selection, "--plan", "plan.txt", "--target", "team/site"]
        before = list(self.checkout.glob("requests/*.json"))
        for failure, remedy in (
            ("signing", "protected signing"),
            ("access", "grant"),
            ("identity", "commit identity"),
            ("tools", "toolchain"),
            ("project", "Jira"),
            ("base", "base"),
            ("manual", "manual merge"),
        ):
            fault.write_text("team/site " + failure)
            error = self.cli("submit", *args, success=False)
            self.assertIn("team/site", error)
            self.assertIn(remedy, error)
            self.assertEqual(before, list(self.checkout.glob("requests/*.json")))
            self.assertFalse((self.checkout / "runs").exists())

    def test_protected_target_grants_and_effective_rules_must_both_allow_manual_merge(self) -> None:
        for fault in ("stale-proof", "wrong-source-id", "auto-merge", "queue", "no-review", "bot"):
            with self.subTest(fault=fault):
                (self.home / "fault").write_text(fault)
                args = ["submit", *self.selection, "--plan", "plan.txt"]
                self.assertIn("team/app", self.cli(*args, success=False))
                self.assertFalse((self.checkout / "runs").exists())

    def test_conflicting_delivery_receipt_stops_submission_and_preserves_history(self) -> None:
        (self.home / "offline").touch()
        args = ["submit", *self.selection, "--plan", "plan.txt"]
        link = self.cli(*args).strip()
        (receipt,) = self.checkout.glob("runs/*.json")
        run = receipt.stem
        before = len(self.requests())
        for record in (
            dict(run=run, delivery_enabled=False, stage="validated", status="stopped"),
            dict(run=run, delivery_enabled=False, stage="queued", status="queued"),
            dict(run=run, stage="queued", status="running"),
        ):
            with self.subTest(record=record):
                receipt.write_text(json.dumps(record))
                self.assertIn("Inspect", self.cli(*args, success=False))
                self.assertEqual(dict(link=link, **record), json.loads(self.cli("status", link)))
        receipt.unlink()
        self.assertIn("Inspect", self.cli("status", link, success=False))
        self.assertFalse(any("PUT" in call for call in self.requests()[before:]))

    def test_playground_retries_recover_only_the_same_approved_base_and_scenario(self) -> None:
        args = [
            "submit",
            "--file",
            "plan.txt",
            "--plan",
            "plan.txt",
            "--yes",
            "--target",
            "dev/agentworks-playground",
        ]
        self.assertIn("playground-run", self.cli(*args, success=False))
        (self.home / "offline").touch()
        links: list[str] = []
        for name in ("first", "second"):
            selected = [
                *args,
                "--playground-run",
                name,
                "--scenario",
                "automated-api",
                "--base",
                "acceptance/" + name,
            ]
            (self.home / "lost-receipt").touch()
            self.cli(*selected, success=False)
            link = self.invoke_skill(*selected).strip()
            self.assertEqual(link, self.cli(*selected).strip())
            links.append(link)
            request = json.loads((self.checkout / "requests" / link.split("/")[-1]).read_bytes())
            self.assertEqual(name, request["selection"]["playground"]["run"])
            self.assertEqual(
                "acceptance/" + name, request["destinations"]["dev/agentworks-playground"]["base"]
            )
        self.assertNotEqual(*links)
        self.assertEqual(2, len(list(self.checkout.glob("runs/*.json"))))

    def test_validation_requires_a_matching_report_and_request_on_retry(self) -> None:
        (self.home / "offline").touch()
        args = ["validate", *self.selection, "--plan", "plan.txt"]
        link = self.cli(*args).strip()
        (report,) = self.checkout.glob("validations/*.json")
        request = self.checkout / "requests" / report.name
        queued = report.read_bytes()
        before = len(self.requests())
        report.unlink()
        self.assertIn("Inspect", self.cli(*args, success=False))
        request.unlink()
        report.write_text(
            json.dumps(dict(validation=report.stem, stage="validated", status="stopped"))
        )
        self.assertIn("Inspect", self.cli(*args, success=False))
        self.assertFalse(any("PUT" in call for call in self.requests()[before:]))
        report.write_bytes(queued)
        self.assertEqual(link, self.cli(*args).strip())

    def test_pending_validation_is_visible_without_a_delivery_receipt(self) -> None:
        (self.home / "offline").touch()
        report = self.cli("validate", *self.selection, "--plan", "plan.txt").strip()
        queued = json.loads(self.cli("status", report))
        self.assertEqual("queued", queued["status"])
        self.assertEqual(report, queued["link"])
        self.assertNotIn("run", queued)
        self.assertFalse((self.checkout / "runs").exists())

    def test_private_issue_precedes_validation_and_recovers_lost_response(self) -> None:
        self.plan.write_text("Desired outcome only")
        (self.home / "lost-notice").touch()
        url = self.cli("submit", *self.selection, "--plan", "plan.txt").strip()
        receipt = json.loads(self.cli("status", url))
        self.assertEqual("waiting", receipt["status"])
        (issue,) = json.loads((self.home / "issues.json").read_bytes())
        self.assertEqual(issue["html_url"], receipt["notification"]["url"])
        self.assertEqual("Co-authored with agentworks AI agents.\n\n" + url, issue["body"])
        self.assertIn(receipt["run"], issue["title"])
        self.assertNotIn("@", issue["body"])
        calls = self.requests()
        (posted,) = [
            i for i, call in enumerate(calls) if "POST" in call and call[2].endswith("/issues")
        ]
        self.assertLess(
            posted, max(i for i, call in enumerate(calls) if call[:2] == ["codex", "exec"])
        )

    def test_every_worker_receives_the_same_release_and_supporting_files(self) -> None:
        (self.home / "failure").write_text("lost")
        url = self.cli("submit", *self.selection, "--plan", "plan.txt").strip()
        receipt = json.loads(self.cli("status", url))
        workers = [json.loads(line) for line in (self.home / "workers").read_text().splitlines()]
        self.assertEqual(4, len(workers))
        expected = expected_inputs()
        for worker in workers:
            self.assertEqual(expected["worker"], worker["skills"])
            self.assertEqual(expected["files"], worker["files"])
            self.assertEqual(receipt["release"], worker["release"])
            self.assertEqual(receipt["matt"], worker["matt"])
            for name in (
                "writing-for-agents/SKILL-MECHANICS.md",
                "diagnosing-bugs/LICENSE",
                "tdd/tests.md",
            ):
                self.assertEqual(
                    sha256((ROOT / "skills" / name).read_bytes()).hexdigest(), worker["files"][name]
                )

    def test_missing_scope_or_ordering_waits_privately_for_whole_plan(self) -> None:
        for text in ("Desired outcome only", "Library plus consumer missing order"):
            with self.subTest(plan=text):
                self.plan.write_text(text)
                url = self.cli("submit", *self.selection, "--plan", "plan.txt").strip()
                receipt = json.loads(self.cli("status", url))
                self.assertEqual("waiting", receipt["status"])
                self.assertEqual(url, receipt["blocker"]["discussion"])
                self.assertIn("missing", receipt["blocker"]["reason"])
                self.assertNotIn("plan", receipt)
                self.assertFalse(list(self.home.glob("aw-*")))

    def test_only_one_recovery_after_confirmed_stop(self) -> None:
        for failure, attempts, expected in (
            ("lost", 2, "stopped"),
            ("twice", 2, "failed"),
            ("denied", 1, "failed"),
            ("prose", 1, "failed"),
        ):
            with self.subTest(failure=failure):
                (self.home / "failure").write_text(failure)
                target = self.home / failure
                target.write_bytes(self.plan.read_bytes())
                url = self.cli(
                    "validate",
                    "--file",
                    failure,
                    "--plan",
                    failure,
                    "--target",
                    "team/app",
                    "--yes",
                ).strip()
                record = json.loads(self.cli("status", url))
                self.assertEqual(expected, record["status"])
                executions = [entry["started"] for entry in record["history"] if "started" in entry]
                self.assertEqual(attempts, len(set(executions)))
                self.assertFalse(list(self.home.glob("aw-*")))
        self.assertEqual(8, sum(call[:2] == ["codex", "exec"] for call in self.requests()))

    def test_skill_and_terminal_share_receipts_and_invalid_plan_checks(self) -> None:
        self.assertIn("verified", self.invoke_skill(*self.setup))
        for extra in ([], ["--plan", "missing"]):
            self.assertEqual(
                self.cli("submit", *self.selection, *extra, success=False),
                self.invoke_skill("submit", *self.selection, *extra, success=False),
            )
        args = ["submit", *self.selection, "--plan", "plan.txt"]
        (self.home / "lost-receipt").touch()
        self.cli(*args, success=False)
        url = self.invoke_skill(*args).strip()
        self.assertEqual(self.cli("status", url), self.invoke_skill("status", url))
        self.assertEqual(3, sum(call[:2] == ["codex", "exec"] for call in self.requests()))

    def test_direct_job_guards_origin_and_uses_same_plan_validation(self) -> None:
        sha = "a" * 40
        path = "requests/" + "b" * 64 + ".json"
        (self.home / sha).write_text(path)
        selection = dict(plans=["not-selected"], files={}, targets=["team/app"])
        (self.checkout / path).write_text(json.dumps(dict(operation="submit", selection=selection)))
        baseline = dict(
            self.job(),
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_SHA=sha,
            GITHUB_REF="refs/heads/main",
        )
        for override, reason in (
            (dict(GITHUB_ACTOR="other"), "Unauthorized"),
            (dict(GITHUB_TRIGGERING_ACTOR="other"), "Unauthorized"),
            (dict(GITHUB_REF="refs/heads/topic"), "default branch"),
            ({}, "plan"),
        ):
            result = subprocess.run(
                ["python3", "-m", "agentworks.actions"],
                env=baseline | override,
                cwd=self.checkout,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(0, result.returncode)
            self.assertIn(reason, result.stderr)
        self.assertFalse((self.checkout / "runs").exists())
        self.assertEqual(2, sum(call[:2] == ["codex", "exec"] for call in self.requests()))

    def test_submit_rechecks_actions_permissions_before_queueing(self) -> None:
        (self.home / "fault").write_text("settings")
        self.assertIn(
            "setup", self.cli("submit", *self.selection, "--plan", "plan.txt", success=False)
        )
        self.assertFalse((self.checkout / "runs").exists())

    def test_local_candidate_needs_the_same_pin_as_the_protected_workflow(self) -> None:
        (self.home / "fault").write_text("release-drift")
        self.assertIn(
            "setup", self.cli("validate", *self.selection, "--plan", "plan.txt", success=False)
        )
        self.assertFalse((self.checkout / "validations").exists())

    def test_expired_or_revoked_app_review_blocks_queueing(self) -> None:
        for problem in ("app-expired", "app-writer"):
            with self.subTest(problem=problem):
                (self.home / "fault").write_text(problem)
                error = self.cli("submit", *self.selection, "--plan", "plan.txt", success=False)
                self.assertIn("GitHub Apps", error)
                self.assertFalse((self.checkout / "runs").exists())

    def test_submit_refuses_new_deploy_key(self) -> None:
        (self.home / "fault").write_text("key")
        self.assertIn(
            "deploy key", self.cli("submit", *self.selection, "--plan", "plan.txt", success=False)
        )
        self.assertFalse((self.checkout / "runs").exists())

    def test_cancelled_delivery_retires_the_claim_without_restarting_work(self) -> None:
        command, env, run, original = self.interrupted_validation()
        event = Path(env["GITHUB_EVENT_PATH"])
        value = json.loads(event.read_bytes())
        value["workflow_run"]["conclusion"] = "cancelled"
        event.write_text(json.dumps(value))
        (self.home / "origin").write_bytes(event.read_bytes())
        (self.home / "previous").write_text("completed")
        before = len(self.requests())
        for _ in range(2):
            subprocess.run(command.split(), env=env, cwd=self.checkout, check=True)
            saved = json.loads(self.cli("status", run.stem))
            self.assertEqual("failed", saved["status"])
            self.assertIn("cancelled", saved["error"])
            self.assertEqual(original["execution"], saved["execution"])
        self.assertFalse(any(c[0] == "codex" for c in self.requests()[before:]))

    def test_failed_explicit_validation_recovers_only_its_private_report(self) -> None:
        command, env, report, original = self.interrupted_validation("validate")
        (self.home / "previous").write_text("completed")
        for _ in range(2):
            subprocess.run(command.split(), env=env, cwd=self.checkout, check=True)
            saved = json.loads(self.cli("status", report.stem))
            self.assertEqual("validated", saved["stage"])
            self.assertEqual(original["revision"], saved["revision"])
            self.assertEqual("ENG-42", saved["plan"][0]["key"])
            self.assertFalse((self.checkout / "runs").exists())
            self.assertFalse((self.home / "issues.json").exists())
            self.assertFalse((self.home / "jira.json").exists())
        self.assertEqual(4, sum(call[:2] == ["codex", "exec"] for call in self.requests()))

    def test_second_explicit_validation_interruption_records_failure_without_access(self) -> None:
        command, env, report, _ = self.interrupted_validation("validate")
        (self.home / "previous").write_text("completed")
        (self.home / "crash").touch()
        failure = subprocess.run(command.split(), env=env, cwd=self.checkout, capture_output=True)
        self.assertNotEqual(0, failure.returncode)
        before = len(self.requests())
        env.pop("AGENTWORKS_WORKER_CLIENT_SECRET")
        subprocess.run(
            command.split(),
            env=dict(env, RECOVERY_FAILED="true", GITHUB_JOB="record-interruption"),
            cwd=self.checkout,
            check=True,
        )
        self.assertEqual("failed", json.loads(self.cli("status", report.stem))["status"])
        self.assertFalse(any(c[0] == "openshell" for c in self.requests()[before:]))
        self.assertFalse((self.checkout / "runs").exists())

    def test_unrelated_recovery_never_obtains_access(self) -> None:
        command, env, run, original = self.interrupted_validation()
        (self.home / "previous").write_text("completed")
        event = Path(env["GITHUB_EVENT_PATH"])
        value = json.loads(event.read_text())
        value["workflow_run"]["head_sha"] = "d" * 40
        event.write_text(json.dumps(value))
        before = len(self.requests())
        subprocess.run(command.split(), env=env, cwd=self.checkout, check=True)
        event.write_bytes((self.home / "origin").read_bytes())
        (self.home / "retried").touch()
        subprocess.run(command.split(), env=env, cwd=self.checkout, check=True)
        self.assertEqual(original, json.loads(run.read_bytes()))
        self.assertFalse(any(call[0] == "openshell" for call in self.requests()[before:]))

    def test_validation_recovery_interruption_waits_for_retry(self) -> None:
        command, env, run, _ = self.interrupted_validation()
        (self.home / "previous").write_text("completed")
        (self.home / "crash").touch()
        failure = subprocess.run(command.split(), env=env, cwd=self.checkout, capture_output=True)
        self.assertNotEqual(0, failure.returncode)
        before = len(self.requests())
        env.pop("AGENTWORKS_WORKER_CLIENT_SECRET")
        subprocess.run(
            command.split(),
            env=dict(env, RECOVERY_FAILED="true", GITHUB_JOB="record-interruption"),
            cwd=self.checkout,
            check=True,
        )
        self.assertFalse(any(c[0] == "openshell" for c in self.requests()[before:]))
        subprocess.run(command.split(), env=env, cwd=self.checkout, check=True)
        saved = json.loads(self.cli("status", run.stem))
        self.assertEqual("failed", saved["status"])
        self.assertIn("Retry", saved["error"])
        self.assertEqual(4, sum(call[:2] == ["codex", "exec"] for call in self.requests()))

    def test_failed_workflow_completion_recovers_validation_once(self) -> None:
        command, env, run, original = self.interrupted_validation()
        for state, expected in (
            ("in_progress", "running"),
            ("completed", "waiting"),
            ("completed", "waiting"),
        ):
            (self.home / "previous").write_text(state)
            subprocess.run(command.split(), env=env, cwd=self.checkout, check=True)
            saved = json.loads(self.cli("status", run.stem))
            self.assertEqual(expected, saved["status"])
            self.assertEqual(original["revision"], saved["revision"])
        self.assertEqual(4, sum(call[:2] == ["codex", "exec"] for call in self.requests()))

    def test_fresh_job_after_interrupted_action_uses_original_snapshot(self) -> None:
        (self.home / "crash").touch()
        self.cli("submit", *self.selection, "--plan", "plan.txt", success=False)
        self.plan.write_text("Later edits must not travel")
        (run,) = (self.checkout / "runs").glob("*.json")
        original = json.loads(run.read_bytes())
        env = dict(
            self.job(),
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_SHA=original["revision"],
            GITHUB_REF="refs/heads/main",
            GITHUB_RUN_ID="12",
            GITHUB_RUN_ATTEMPT="2",
        )
        for previous, expected in (("in_progress", "running"), ("completed", "waiting")):
            (self.home / "previous").write_text(previous)
            subprocess.run(
                ["python3", "-m", "agentworks.actions"], env=env, cwd=self.checkout, check=True
            )
            saved = json.loads(self.cli("status", run.stem))
            self.assertEqual(expected, saved["status"])
            self.assertEqual(original["revision"], saved["revision"])
            self.assertEqual(original["release"], saved["release"])
        self.assertEqual(4, sum(call[:2] == ["codex", "exec"] for call in self.requests()))

    def test_plan_required_before_any_request(self) -> None:
        before = self.requests()
        for extra in ([], ["--plan", "secret"], ["--file", "missing", "--plan", "missing"]):
            with self.subTest(extra=extra):
                self.assertIn("plan", self.cli("submit", *self.selection, *extra, success=False))
        self.assertEqual(before, self.requests())


class FactorySetup(Commands):
    def setUp(self) -> None:
        from test_hosted import HostedFixture

        hosted = HostedFixture()
        self.addCleanup(hosted.doCleanups)
        hosted.setUp()
        hosted.absent()
        self.home, self.checkout, self.env = hosted.home, hosted.checkout, hosted.env
        self.fault = self.home / "fault"
        self.fault.write_text("lost-create")

    def test_setup_interruption_and_new_writer(self) -> None:
        self.assertIn("installation", self.cli("setup", "--apps-reviewed", success=False))
        self.fault.write_text("writer")
        self.assertIn("writer", self.cli("setup", success=False))
        self.assertEqual(1, sum("user/repos" in call for call in self.requests()))
        self.assertFalse(any("PUT" in call or call[0] == "codex" for call in self.requests()))

    def test_remote_setup_reuses_repo_and_checks_workspace(self) -> None:
        self.cli("setup", "--apps-reviewed", success=False)
        self.fault.unlink()
        result = json.loads(self.cli("setup", "--json"))
        self.advance_clock(400)
        for _ in range(2):
            ready = json.loads(self.cli("setup", "--json"))
            self.assertEqual(result["execution"], ready["execution"])
            self.assertEqual("ready", ready["capabilities"]["delivery"])
            self.assertEqual(1, sum("user/repos" in call for call in self.requests()))
            self.assertFalse(list(self.home.glob("aw-*")))
        self.assertEqual(3, len(list(self.checkout.glob(".github/workflows/*.yml"))))
        self.assertEqual(2, sum(call[:2] == ["codex", "exec"] for call in self.requests()))
