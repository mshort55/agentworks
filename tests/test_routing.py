import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from automation.agentworks import intake, release
from tools.staging import ROOT, stage_runtime


class Routing(unittest.TestCase):
    def test_playground(self) -> None:
        target = "dev/agentworks-playground"
        plan: intake.Selection = {"files": {"p": "YQ=="}, "plans": ["p"], "targets": [target]}
        scope: intake.Playground = {
            "run": "first",
            "scenario": "automated-api",
            "base": "acceptance/first",
        }
        with self.assertRaises(ValueError):
            intake.identifier(dict(plan, playground=scope))
        with (
            patch.object(intake, "PLAYGROUND", target),
            patch.object(intake, "PLAYGROUND_PROJECT", "LAB"),
        ):
            with self.assertRaises(ValueError):
                intake.identifier(plan)
            plan["playground"] = scope
            accepted = intake.identifier(plan)
            self.assertEqual(accepted, intake.identifier(plan))
            second = dict(scope, run="second", base="acceptance/second")
            self.assertNotEqual(accepted, intake.identifier(dict(plan, playground=second)))
            for names in [[target, "team/app"], ["other/playground"], [target.upper()]]:
                with self.assertRaises(ValueError):
                    intake.identifier(dict(plan, targets=names))

    def test_worker_integrity(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            inputs = Path(temp) / "inputs"
            cli = Path(temp) / "cli"
            for name in (*release.WORKER, "agentworks-guided"):
                folder = inputs / name
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text("Synthetic " + name)
            digest = stage_runtime(ROOT, cli, inputs)
            with patch.object(release, "WORKER_SHA256", digest):
                self.assertEqual(release.worker(cli / "skills"), release.worker(inputs))
                (cli / "skills/tdd/SKILL.md").write_text("tampered")
                with self.assertRaises(ValueError):
                    release.worker(cli / "skills")
