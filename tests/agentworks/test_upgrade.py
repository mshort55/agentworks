"""Delivery continuity across managed release upgrades."""

import json
import shutil
import subprocess

import test_checks
import test_factory
from skill_inputs import expected as expected_inputs


class Upgrade(test_checks.CheckFixture):
    def setUp(self) -> None:
        super().setUp()
        self.new = self.home / "new"
        for name in ("bin", "automation", "skills"):
            shutil.copytree(test_factory.ROOT / name, self.new / name)
        with (self.new / "automation/agentworks/delivery.py").open("a") as out:
            out.write("\n# Upgraded runtime\n")

    def updated(self, *args: str, success: bool = True) -> str:
        result = subprocess.run(
            [self.new / "bin/agentworks", *args],
            env=self.env,
            cwd=self.home,
            capture_output=True,
            text=True,
        )
        self.assertEqual(success, result.returncode == 0, result.stdout + result.stderr)
        return result.stdout if success or args[0] == "setup" else result.stderr

    def upgrade(self) -> None:

        # Use two distinct hosted setup jobs before dispatching on the new release.
        self.env.pop("CLOCK", None)
        self.env.pop("PYTHONPATH", None)
        (self.home / "worker.env").unlink(missing_ok=True)
        (self.home / "delivery").unlink()
        self.updated(*self.setup)
        self.advance_clock(400)
        (self.home / "advance").unlink()
        (self.home / "delivery").touch()

    def test_upgrade_defers_paused_work_and_watches(self) -> None:
        (self.home / "sitecustomize.py").write_text(
            "import time, os\ntime.time = lambda: float(os.environ['CLOCK'])\n"
        )
        # Start the synthetic CI clock inside the approved registry observation.
        observed = json.loads((self.home / "approved-registry.json").read_bytes())["observed"]
        self.env.update(PYTHONPATH=str(self.home), CLOCK=str(observed + 1))
        self.settings = self.home / "signals"
        self.settings.write_text(json.dumps(dict(ci="SUCCESS", rabbit="Review skipped")))
        paused = self.submit("duplicate")
        self.assertEqual("waiting", paused["status"])
        self.assertIn("active work", self.updated(*self.setup, success=False))
        (self.home / "mode").write_text("")
        self.updated("resume", paused["link"], "--answer", "create separately")
        self.run_state = json.loads(self.updated("status", paused["link"]))
        self.assertEqual("checks", self.run_state["stage"])
        self.assertIn("active work", self.updated(*self.setup, success=False))
        completed = self.tick(30, rabbit="Review completed")
        self.assertEqual("handoff", completed["stage"])
        for key in ("release", "revision", "runtime", "files"):
            self.assertEqual(paused[key], completed[key])
        self.assertEqual(1, len(self.events("push")))
        self.assertEqual(1, len(self.events("draft-open")))
        self.upgrade()
        self.plan.write_text("Incomplete plan")
        new = self.updated("submit", *self.selection, "--plan", "plan.txt").strip()
        self.assertNotEqual(paused["release"], json.loads(self.updated("status", new))["release"])
        self.assertEqual(completed, json.loads(self.updated("status", completed["link"])))
        self.assertEqual(1, len(self.events("push")))
        self.assertEqual(1, len(self.events("draft-open")))

    def test_resume_after_upgrade_reconciles_remote_under_original_release(self) -> None:
        stopped = self.submit("lost-push-twice")
        self.assertEqual("failed", stopped["status"])
        self.assertTrue(stopped["recovery"])
        link = stopped["link"]
        request = self.checkout / "requests" / (stopped["run"] + ".json")
        original = request.read_bytes()
        self.assertEqual(1, len(self.events("push")))
        self.assertFalse(self.events("draft-open"))
        self.upgrade()
        (self.home / "mode").write_text("")

        def refused(reason: str) -> None:
            refusal = self.updated("retry", link, success=False)
            self.assertIn("Recovery unsupported", refusal)
            self.assertIn(reason, refusal)
            self.assertIn("Reconcile", refusal)
            self.assertEqual(stopped, json.loads(self.updated("status", link)))
            self.assertEqual(original, request.read_bytes())
            self.assertEqual(1, len(self.events("push")))
            self.assertFalse(self.events("draft-open"))

        (self.home / "fault").write_text("withdrawn")
        refused("pinned runtime lacks current approval")
        (self.home / "fault").unlink()
        saved = self.home / "snapshots" / stopped["revision"] / "agentworks/delivery.py"
        saved.rename(saved.with_suffix(".missing"))
        refused("Missing pinned runtime files")
        self.assertTrue((self.home / stopped["sandbox"] / "product").exists())
        saved.with_suffix(".missing").rename(saved)
        self.assertEqual(link, self.updated("retry", link).strip())
        self.assertEqual(link, self.invoke_skill("retry", link).strip())
        final = json.loads(self.updated("status", link))
        self.assertEqual("checks", final["stage"])
        self.assertEqual(original, request.read_bytes())
        self.assertEqual(stopped["history"], final["history"][: len(stopped["history"])])
        for key in ("release", "revision", "runtime", "files", "image", "verification"):
            self.assertEqual(stopped[key], final[key])
        self.assertEqual(stopped["verification"]["tested"], final["draft"]["head"])
        self.assertEqual(1, len(self.events("push")))
        self.assertEqual(1, len(self.events("draft-open")))
        self.assertEqual(1, len(self.events("implement")))

    def test_worker_pins_follow_replacement(self) -> None:
        first = self.submit("duplicate")
        self.assertEqual("waiting", first["status"])
        (self.home / "mode").write_text("")
        registry = self.home / "registry"
        registry.write_text(
            json.dumps(dict(json.loads(registry.read_bytes()), latest="sha256:" + "b" * 64))
        )
        (self.home / "signals").write_text(json.dumps(dict(ci="FAILURE")))
        self.updated("resume", first["link"], "--answer", "create separately")
        final = json.loads(self.updated("status", first["link"]))
        self.assertEqual(1, len(self.events("fix-push")))
        self.assertEqual("checks", final["stage"])
        saved = self.checkout / "workers" / first["run"]
        records = [json.loads(p.read_bytes()) for p in saved.glob("*.json")]
        self.assertTrue(
            {"Spec", "Standards", "implement", "verify", "validate", "ci", "publish-fix"}
            <= {r["stage"] for r in records}
        )
        for record in records:
            self.assertEqual(first["release"], record["release"])
            self.assertEqual(first["image"], record["worker"]["image"])
            self.assertEqual(first["matt"], record["worker"]["matt"])
            self.assertEqual(expected_inputs()["worker"], record["worker"]["skills"])
            self.assertEqual("read", record["worker"]["permissions"]["protected"])
            self.assertIn("tdd/tests.md", record["worker"]["files"])
            worker = record["worker"]
            for service in ("github", "jira"):
                attached = any(name.startswith(service + "-") for name in worker["providers"])
                self.assertEqual(attached, service in worker["bindings"])
                self.assertEqual(attached, worker["permissions"][service] != "none")

    def test_unrestorable_worker_blocks_before_jira(self) -> None:
        (self.home / "restore-denied").touch()
        failed = self.submit()
        self.assertEqual("failed", failed["status"])
        self.assertEqual("validate", failed["stage"])
        self.assertIn("worker digest", failed["error"])
        self.assertFalse(self.events("jira"))
        self.assertFalse(self.events("create"))
        self.assertFalse(self.events("push"))
