"""Interaction cases at the CLI and installed GitHub Actions entry points."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject
    from test_parallel import Parallel
import hashlib
import json
import os
import shlex
import subprocess
import time
from pathlib import Path

import guided_codex
import pagination
from test_checks import Checks
from test_controls import SupersededAlert
from test_guided import CHECK, Publication
from test_parallel import Parallel, ticket
from test_upgrade import Upgrade

from ..records import ROOT, read, write


class Concurrent(Parallel):
    def test_independent_retry_and_resume(self) -> None:
        denied, decision = self.home / "denied", self.home / "decision"
        denied.touch()
        decision.touch()
        write(self.home / "signals", dict(ci="SUCCESS", rabbit="Review skipped", at=time.time()))
        run = self.start(ticket("denied"), ticket("decision"), ticket("complete"))
        write(
            self.home / "signals",
            dict(promoted="SUCCESS", rabbit="Review completed", at=time.time()),
        )
        self.cli("check-pr", run["issues"]["complete"]["draft"]["pr"])

        def status() -> dict[str, JsonObject]:
            return json.loads(self.cli("status", run["link"]))["issues"]

        first = status()
        self.assertEqual("failed", first["denied"]["status"])
        self.assertEqual("waiting", first["decision"]["status"])
        self.assertEqual("handoff", first["complete"]["stage"])
        self.assertEqual("open", json.loads((self.home / "issues.json").read_text())[0]["state"])
        denied.unlink()
        write(self.home / "signals", {})
        self.cli("retry", run["link"], "--issue", "denied")
        second = status()
        self.assertEqual("checks", second["denied"]["stage"])
        self.assertEqual(first["decision"], second["decision"])
        decision.unlink()
        self.cli("resume", run["link"], "--issue", "decision")
        third = status()
        self.assertEqual("checks", third["decision"]["stage"])
        self.assertEqual(second["denied"], third["denied"])
        self.assertEqual(first["complete"], third["complete"])
        self.assertEqual(
            ["complete", "denied", "decision"], [e["item"] for e in self.events("draft")]
        )


class Pagination(Checks):
    def test_later_ci_failure(self) -> None:
        failed = self.begin(ci="SUCCESS", required="FAILURE", truncate="checks")
        self.assertEqual("failed", failed["status"])
        self.assertFalse(self.events("promote"))
        write(self.settings, dict(ci="SUCCESS", required="FAILURE"))
        self.cli("retry", failed["link"])
        self.assertEqual(1, len(self.events("fix-push")))
        self.assertFalse(self.events("promote"))

    def test_unresolved_later_thread(self) -> None:
        self.begin(ci="SUCCESS")
        failed = self.tick(30, rabbit="Review completed", findings=[1, 2], truncate="threads")
        self.assertEqual("failed", failed["status"])
        self.assertFalse(self.events("jira-handoff"))
        write(self.settings, dict(promoted="SUCCESS", rabbit="Review completed", findings=[1, 2]))
        self.cli("retry", failed["link"])
        self.assertEqual(2, len(self.events("reply")))
        self.assertEqual(1, len(self.events("fix-push")))

    def test_interrupted_reference_lookup(self) -> None:
        marker = self.home / "truncate-search"
        marker.touch()
        run = self.submit("paged")
        self.assertEqual("failed", run["status"])
        self.assertFalse(self.events("implement"))
        marker.unlink()
        self.cli("retry", run["link"])
        self.assertEqual(1, len(self.events("create")))
        self.assertEqual(1, len(self.events("implement")))

    def test_new_required_status(self) -> None:
        self.begin(ci="SUCCESS")
        waiting = self.tick(30, rabbit="Review completed", required="PENDING")
        self.assertEqual("pending", waiting["checks"]["ci"])
        self.assertFalse(self.events("jira-handoff"))
        done = self.tick(60, rabbit="Review completed", required="SUCCESS")
        self.assertEqual("handoff", done["stage"])
        self.assertEqual(1, len(self.events("jira-handoff")))


class CheckNow(Parallel):
    def test_watched_check_from_installed_skill(self) -> None:
        self.dispatches: list[JsonObject] = []
        run = self.start(ticket("watch"))
        self.root = self.home
        from ..staging import install

        install()
        for selection in ("installed", "repeat"):
            (skill,) = Path(os.environ["CODEX_HOME"]).glob(
                "plugins/cache/*/*/*/skills/agentworks-automated/SKILL.md"
            )
            command = "check-pr " + run["draft"]["pr"]
            prefix = (
                'export HOME="$PWD" '
                'PYTHONDONTWRITEBYTECODE=1 PATH="$PWD:' + str(ROOT / "bin") + ':/usr/bin:/bin"; '
            )
            # Defer dispatch, then drive the recorded event after Codex exits.
            requests = self.checkout / "requests"
            before = set(requests.glob("*.json"))
            (self.home / "offline").touch()
            (result,) = self.invoke(
                skill,
                guided_codex.PLUGIN + ":agentworks-automated",
                command,
                [prefix + "agentworks " + command],
            )
            self.assertEqual(run["link"], result.strip())
            (request,) = set(requests.glob("*.json")) - before
            # Two checks of the same watch can have identical bodies but distinct request paths.
            sha = hashlib.sha1(request.name.encode() + request.read_bytes()).hexdigest()
            (self.home / sha).write_text("requests/" + request.name)
            snapshot = self.home / "snapshots" / sha / "requests" / request.name
            snapshot.parent.mkdir(parents=True)
            snapshot.write_bytes(request.read_bytes())
            (self.home / "offline").unlink()
            subprocess.run(
                ["python3", "-m", "agentworks.actions"],
                cwd=self.checkout,
                env=dict(self.job(), GITHUB_SHA=sha),
                check=True,
            )
            self.dispatches.append(
                dict(
                    selection=selection,
                    request=read(request),
                    event=sha,
                    end=time.time(),
                    schedule=(self.home / "schedule").read_text(),
                )
            )
            self.assertEqual("active", (self.home / "schedule").read_text())
            self.assertEqual(1, len(self.events("review")))
            self.assertEqual(run["review"], json.loads(self.cli("status", run["link"]))["review"])

    invoke = guided_codex.Guided.invoke


class ReviewHead(Checks):
    def test_previous_head_and_open_thread(self) -> None:
        first = self.begin(ci="SUCCESS")
        old = first["review"]["tested"]
        corrected = self.tick(50, rabbit="Review completed", findings=[0, 1])
        self.assertNotEqual(old, corrected["checks"]["head"])
        waiting = self.tick(
            100,
            rabbit="Review completed",
            check_start=1800000010,
            second=1800000080,
            findings=[0],
            summary=17,
            old_head=old,
        )
        self.assertNotIn("handoff", waiting)
        final = self.tick(
            140,
            rabbit="Review completed",
            check_start=1800000080,
            findings=[0],
            summary=17,
            old_head=old,
        )
        self.assertEqual("handoff", final["stage"])
        self.assertEqual(2, len(self.events("reply")))
        self.assertEqual(1, len(self.events("fix-push")))
        self.assertEqual(1, len(self.events("batch")))

    def test_published_guide_replaces_original(self) -> None:
        import subprocess

        guide = self.product / "REVIEW.md"
        guide.write_text("Required: python3 -m unittest test_pages.Pagination.test_page_count\n")
        with (self.product / "AGENTS.md").open("a") as rules:
            rules.write("Also follow REVIEW.md.\n")
        for args in (["add", "."], ["commit", "-qm", "Link review guide"]):
            subprocess.run(["git", *args], cwd=self.product, env=self.env, check=True)
        run = self.submit("branch-rules")
        self.assertEqual("checks", run["stage"])
        self.assertNotEqual(run["implementation"]["tested"], run["review"]["reviewed"])
        self.assertEqual(2, len(self.events("guide")))
        self.assertIn("test_pages.Pagination.test_page_count", guide.read_text())
        write(self.home / "signals", dict(ci="SUCCESS", rabbit="Review skipped", at=time.time()))
        self.cli("check-pr", pagination.DRAFT)
        write(
            self.home / "signals",
            dict(promoted="SUCCESS", rabbit="Review completed", at=time.time() + 2),
        )
        self.cli("check-pr", pagination.DRAFT)
        final = json.loads(self.cli("status", run["link"]))
        self.assertEqual(run["review"]["reviewed"], final["handoff"]["tested"])


class Delivered(SupersededAlert):
    def test_old_comment_links_to_the_superseded_decision(self) -> None:
        self.plan.write_text("Unresolved first plan")
        link = self.cli("submit", *self.selection, "--plan", "plan.txt").strip()
        old = json.loads(self.cli("status", link))
        previous = json.loads((self.home / "issues.json").read_text())[0]["comments"]
        self.assertTrue(previous)
        pagination.seed(self.home)
        (self.home / "mode").write_text("")
        write(self.home / "tickets.json", [ticket("replacement")])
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
            pagination.TARGET,
            "--yes",
        )
        final = json.loads(self.cli("status", link))
        self.assertNotEqual(old["revision"], final["revision"])
        self.assertEqual(
            previous, json.loads((self.home / "issues.json").read_text())[0]["comments"]
        )


class Retested(Publication):
    def test_retest_and_approve_the_new_head(self) -> None:
        self.implement()
        old = self.call("preview")["digest"]
        (self.work / "pages.py").write_text(pagination.FIX + "\n# Include partial pages.\n")
        self.git("commit", "--amend", "--no-edit", "-a")
        self.call("draft", old, ok=False)
        self.preview["head"] = self.git("rev-parse", "HEAD")
        subprocess.run(CHECK.split(), cwd=self.work, env=self.env, check=True, capture_output=True)
        current = self.call("preview")["digest"]
        self.assertNotEqual(old, current)
        self.assertEqual(pagination.DRAFT, self.call("draft", current)["url"])


class InstalledRecovery(Upgrade):
    invoke = guided_codex.Guided.invoke

    def invoke_skill(self, *arguments: str, success: bool = True) -> str:
        assert success
        self.root = self.home
        (skill,) = Path(os.environ["CODEX_HOME"]).glob(
            "plugins/cache/*/*/*/skills/agentworks-automated/SKILL.md"
        )
        command = shlex.join(arguments)
        prefix = (
            'export HOME="$PWD" PYTHONDONTWRITEBYTECODE=1 PATH="$PWD:$PWD/new/bin:/usr/bin:/bin"; '
        )
        (result,) = self.invoke(
            skill,
            guided_codex.PLUGIN + ":agentworks-automated",
            command,
            [prefix + "agentworks " + command],
        )
        return result
