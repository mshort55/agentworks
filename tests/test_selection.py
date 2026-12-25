import json
import unittest
from unittest.mock import call, patch

from invoke.context import Context
from invoke.exceptions import Exit

from tasks import test as test_task
from tools.selection import unit

from .agentworks.acceptance import timing


class Selection(unittest.TestCase):
    def test_exact_only(self) -> None:
        name = "tests.test_selection.Selection.test_exact_only"
        other = "tests.agentworks.test_timing.Timing.test_narrow_selections"
        staged = "test_factory.Factory.test_plan_required_before_any_request"
        second = "test_checks.Checks.test_auto_merge_keeps_draft_and_ends_watch"
        with (
            patch("tasks.selection.unit", wraps=unit) as load,
            patch("builtins.print") as metrics,
            patch.object(timing, "run", return_value=True) as worker,
            patch.object(unittest.TextTestRunner, "run") as dispatch,
        ):
            for invalid in ("", "tests", name.rsplit(".", 1)[0], name + "*", name + "_unknown"):
                with (
                    self.subTest(invalid=invalid),
                    patch("sys.argv", ["inv", "test", "--case", name, "--case", invalid]),
                    self.assertRaises(Exit),
                ):
                    test_task(Context(), [name, invalid])
            for args, parsed in [
                (["--case", name, "--case", name], [name, name]),
                (["--case", name, "--case", staged], [name, staged]),
                (["--case", name, "test"], [name]),
                (["--case", name, "--suite", "all"], [name]),
                (["--case", name, "--case", other], [name]),
                (["--case", name], [other]),
            ]:
                with (
                    self.subTest(args=args),
                    patch("sys.argv", ["inv", "test", *args]),
                    self.assertRaises(Exit),
                ):
                    test_task(Context(), parsed)
            with patch("sys.argv", ["inv", "test"]), patch("builtins.print") as output:
                test_task(Context())
                output.assert_called_once()
            load.assert_not_called()
            dispatch.assert_not_called()
            worker.assert_not_called()
            with patch("sys.argv", ["inv", "test", "--case", staged, "--case", second]):
                test_task(Context(), [staged, second])
            worker.assert_called_once_with([staged, second], [])
            load.assert_not_called()
            dispatch.return_value.testsRun = 1
            dispatch.return_value.skipped = []
            dispatch.return_value.expectedFailures = []
            dispatch.return_value.wasSuccessful.return_value = True
            with patch("sys.argv", ["inv", "test", "--case", name]):
                test_task(Context(), [name])
            dispatch.assert_called_once()
            sample = json.loads(metrics.call_args.args[0])
            self.assertEqual(name, sample["case"])
            self.assertEqual("passed", sample["state"])
            self.assertGreaterEqual(sample["seconds"], 0)
            self.assertGreaterEqual(sample["cpu_seconds"], 0)
            with patch("sys.argv", ["inv", "test", "--case", name, f"--case={other}"]):
                load.reset_mock()
                dispatch.reset_mock()
                test_task(Context(), [name, other])
                self.assertEqual([call(name), call(other)], load.call_args_list)
                self.assertEqual(2, dispatch.call_count)
                dispatch.reset_mock()
                dispatch.return_value.wasSuccessful.return_value = False
                with self.assertRaises(Exit):
                    test_task(Context(), [name, other])
                dispatch.assert_called_once()
                self.assertEqual("failed", json.loads(metrics.call_args.args[0])["state"])
                dispatch.reset_mock()
                load.side_effect = [load.return_value, ValueError("Missing method")]
                with self.assertRaises(Exit):
                    test_task(Context(), [name, other])
                dispatch.assert_not_called()
