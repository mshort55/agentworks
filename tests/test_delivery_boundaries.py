"""Focused checks with no GitHub, Jira or gateway credentials."""

import base64
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class Boundaries(unittest.TestCase):
    def test_declined_publication(self) -> None:
        with patch.object(sys, "path", [str(ROOT / "skills/agentworks-guided"), *sys.path]):
            import publish

        with (
            patch.object(publish, "verify", return_value="https://github.com/test/repo.git"),
            patch.object(publish, "publish") as write,
            patch.object(sys, "argv", ["publish.py", "draft"]),
            patch.object(sys, "stdin", io.StringIO("{}")),
            self.assertRaisesRegex(ValueError, "missing preview"),
        ):
            publish.main()
        write.assert_not_called()

    def test_validation_replay(self) -> None:
        from automation import agentworks

        # The release bundles these two Guided helpers alongside the hosted modules.
        with patch.object(
            agentworks, "__path__", [*agentworks.__path__, str(ROOT / "skills/agentworks-guided")]
        ):
            from automation.agentworks import actions, intake, readiness

        selection = intake.Selection(
            files={"plan": base64.b64encode(b"change").decode()},
            plans=["plan"],
            targets=["test/repo"],
        )
        pin = "a" * 64
        run = intake.validation_id(selection, pin)
        request = actions.Submission(operation="validate", selection=selection, release=pin)
        repo = Mock()
        config = Mock(spec=dict)
        receipt = dict(
            validation=run,
            run=run,
            revision="first",
            stage="complete",
            delivery_enabled=False,
            release=pin,
        )
        repo.read.return_value = json.dumps(receipt), "receipt"
        with (
            patch.object(actions.release, "bundle", return_value={}),
            patch.object(actions.release, "pin", return_value=pin),
            patch.object(readiness, "verify"),
            patch.object(actions, "validate") as dispatch,
        ):
            actions.submit(repo, config, request, "first", run)
            with self.assertRaisesRegex(ValueError, "selected snapshot"):
                actions.submit(repo, config, request, "first", "b" * 64)
        dispatch.assert_not_called()
        repo.put.assert_not_called()

    def test_denied_transfer(self) -> None:
        from automation.agentworks import transfer

        proof = dict(
            private_https=True, secret_stdin=True, safe_restart=True, domain="test.invalid"
        )
        with patch.object(transfer.targets, "transfer", return_value=proof):
            source = "aw-" + "1" * 16
            self.assertEqual(
                transfer.host({"workspace": "dev"}, source), f"dev--{source}--git.test.invalid"
            )
            proof["private_https"] = False
            with self.assertRaisesRegex(ValueError, "Unverified private transfer"):
                transfer.host({"workspace": "dev"}, source)
