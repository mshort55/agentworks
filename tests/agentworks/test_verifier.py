"""Selection tests use a single synthetic catalog row and an inert dispatch spy."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .acceptance import cli, selection, session


class Selection(unittest.TestCase):
    def test_exact_check(self):
        row = dict(id="tiny.one", scope="original", group="tiny", step=1, mode="local")
        invoked = []

        def spy(args):
            invoked.extend(selection.exact(selection.query(args)))
            return {}

        with (
            patch.object(selection, "catalog", return_value={row["id"]: row}),
            patch.object(cli, "session", side_effect=spy),
            contextlib.redirect_stderr(io.StringIO()),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            for invalid in (
                "run",
                "run --feature tiny",
                "run --suite full",
                "run --group tiny",
                "run --check tiny.*",
                "run --check missing",
                "run --ch tiny.one",
                "run --check tiny.one --check tiny.one",
                "resume token",
            ):
                with (
                    patch.object(sys, "argv", ["verify", *invalid.split()]),
                    self.assertRaises(SystemExit),
                ):
                    cli.main()
            self.assertEqual([], invoked)
            with patch.object(sys, "argv", ["verify", "run", "--check", "tiny.one", "--json"]):
                cli.main()
            self.assertEqual([row], invoked)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(session, "perform") as worker,
            patch.object(selection, "catalog", return_value={row["id"]: row}),
        ):
            root = Path(folder) / ("e" * 24)
            session.write(
                root / "run.json",
                dict(
                    run=root.name,
                    owner=session.os.getuid(),
                    selection={"check": row["id"]},
                    checks=[row, row],
                ),
            )
            args = cli.argparse.Namespace(
                evidence=folder,
                command="resume",
                run=root.name,
                check=row["id"],
                assignment=None,
                verdicts=None,
            )
            with self.assertRaises(ValueError):
                session.session(args)
            worker.assert_not_called()
