import unittest
from unittest.mock import patch

from invoke import Exit

from tasks import test as test_task


class Selection(unittest.TestCase):
    @patch("tasks.selection.run_method", return_value=True)
    def test_exact_only(self, dispatch):
        name = "tests.test_selection.Selection.test_exact_only"

        for args, parsed in [
            (["test", "--case", ""], ""),
            (["test", "--case", "tests"], "tests"),
            (
                ["test", "--case", "tests.test_selection.Selection"],
                "tests.test_selection.Selection",
            ),
            (["test", "--case", name + "*"], name + "*"),
            (["test", "--case", name + "_unknown"], name + "_unknown"),
            (["test", "--case", name, "--case", name], name),
            (["test", "--case", name, "test"], name),
            (["test", "--case", name, "--suite", "all"], name),
        ]:
            with (
                self.subTest(args=args),
                patch("sys.argv", ["inv", *args]),
                self.assertRaises(Exit),
            ):
                test_task.body(None, parsed)
        with patch("sys.argv", ["inv", "test"]), patch("builtins.print") as output:
            test_task.body(None)
            output.assert_called_once()
        dispatch.assert_not_called()
        with patch("sys.argv", ["inv", "test", "--case", name]):
            test_task.body(None, name)
        dispatch.assert_called_once_with(name)
