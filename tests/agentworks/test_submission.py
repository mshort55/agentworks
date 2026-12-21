# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Keep one installation from initial preview to a controlled publication."""

import json
import subprocess
import unittest

import pagination
import test_factory
import test_hosted
import test_readiness


class Submission(unittest.TestCase):
    codex = "controlled"
    project = None
    setUp = test_hosted.Hosted.setUp
    setup = test_hosted.Hosted.setup
    absent = test_hosted.Hosted.absent
    tick = test_readiness.Readiness.tick
    cli = test_factory.FactoryFixture.cli
    invoke_skill = test_factory.Factory.invoke_skill

    def test_disabled_workflow_cannot_queue_an_approved_submission(self):
        self.setup()
        self.tick(400)
        (self.home / "plan.txt").write_text("Approved Bug ENG-42")
        (self.home / "fault").write_text("disabled")
        error = self.cli(
            "submit",
            "--file",
            "plan.txt",
            "--plan",
            "plan.txt",
            "--target",
            "team/app",
            "--yes",
            success=False,
        )
        self.assertIn("dispatch", error)
        self.assertFalse((self.checkout / "runs").exists())

    def test_blank_install_separate_approvals_and_one_delivery(self):
        self.absent()
        (self.home / "registry").write_text("{}")
        (self.home / "no-workspace").touch()
        fault = self.home / "fault"
        selection = ["--registry", "registry.test/dev/worker", "--apps-reviewed"]
        fault.write_text("worker-expired")
        self.assertIn(
            "AGENTWORKS_WORKER_CLIENT_SECRET", self.setup(*selection, success=False)["next_action"]
        )
        self.assertFalse((self.home / "repo.json").exists())
        fault.write_text("before-request")
        self.assertEqual("verified", self.setup("--plan", *selection)["steps"]["gateway"])
        self.setup(*selection, success=False)
        fault.unlink()
        saved = self.setup("--plan")
        self.assertEqual(saved["execution"], self.setup()["execution"])
        self.tick(400)
        self.assertEqual("ready", self.setup("--plan")["capabilities"]["delivery"])

        pagination.seed(self.home)
        (self.home / "private.md").write_text("Unselected")
        args = [
            "--file",
            "plan.md",
            "--file",
            "spec.md",
            "--plan",
            "plan.md",
            "--target",
            "team/app",
        ]
        fault.write_text("role-denial-missing")
        link = self.cli("validate", *args, "--yes").strip()
        report = json.loads(self.invoke_skill("status", link))
        self.assertEqual("validated", report["stage"], report)
        self.assertEqual(link, self.invoke_skill("validate", *args, "--yes").strip())
        self.assertFalse((self.checkout / "runs").exists())
        self.assertFalse((self.home / "issues.json").exists())
        self.assertFalse((self.home / "jira.json").exists())
        self.assertFalse((self.home / "fork").exists())
        self.assertIn("setup", self.cli("submit", *args, "--yes", success=False))
        fault.unlink()
        result = subprocess.run(
            [test_factory.ROOT / "bin/agentworks", "submit", *args],
            input="n\n",
            cwd=self.home,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertIn("cancelled", result.stderr)
        self.assertFalse((self.checkout / "runs").exists())

        (self.home / "mode").write_text("")
        fault.write_text("lost-dispatch")
        self.invoke_skill("submit", *args, "--yes", success=False)
        fault.unlink()
        receipt = self.cli("submit", *args, "--yes").strip()
        self.assertEqual(receipt, self.invoke_skill("submit", *args, "--yes").strip())
        (self.home / "spec.md").write_text("Later draft")
        run = json.loads(self.cli("status", receipt))
        self.assertNotEqual(report["validation"], run["run"])
        self.assertEqual("checks", run["stage"], run.get("error"))
        self.assertEqual(run["verification"]["tested"], run["draft"]["head"])
        saved = [json.loads(p.read_bytes()) for p in self.checkout.glob("requests/*.json")]
        plans = [r["selection"] for r in saved if "selection" in r]
        self.assertEqual(2, len(plans))
        self.assertEqual(*plans)
        self.assertEqual({"plan.md", "spec.md"}, set(plans[0]["files"]))
        self.assertEqual(1, len(list(self.checkout.glob("runs/*.json"))))
        self.assertEqual(1, len(list(self.checkout.glob("validations/*.json"))))
        events = [
            json.loads(row)["operation"]
            for row in (self.home / "events.jsonl").read_text().splitlines()
        ]
        for event in ("create", "push", "draft-open"):
            self.assertEqual(1, events.count(event))
