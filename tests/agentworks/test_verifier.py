"""Selection tests use a single synthetic catalog row and an inert dispatch spy."""

import contextlib
import io
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from .acceptance import cli, selection, session
from .acceptance.records import Check


class Selection(unittest.TestCase):
    def test_exact_check(self) -> None:
        row = dict(id="tiny.one", scope="original", group="tiny", step=1, mode="local")
        invoked: list[Check] = []

        def spy(args: Namespace) -> dict[str, object]:
            invoked.extend(selection.exact(selection.query(args)))
            return {}

        with (
            patch.object(selection, "catalog", return_value={"tiny.one": row}),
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
                "list --org-root ignored",
                "run --check tiny.one --org-root=",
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
            with patch.object(
                sys,
                "argv",
                ["verify", "run", "--check", "tiny.one", "--org-root", "dummy", "--json"],
            ):
                cli.main()
            self.assertEqual([row], invoked)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(session, "perform") as worker,
            patch.object(selection, "catalog", return_value={"tiny.one": row}),
        ):
            root = Path(folder) / ("e" * 24)
            root.mkdir(mode=0o700)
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

    def test_bound_inputs(self) -> None:
        import json
        from dataclasses import replace

        from tools import organization

        from .acceptance import staging

        example = (organization.ROOT / "organization.example.json").read_bytes()
        selected = organization.selection(json.loads(example))
        name = selected.skills["issues"] + "/SKILL.md"
        reviewed = organization.Verified(
            Path("fixture"),
            "a" * 40,
            {selected.skills["issues"] + "/SKILL.md": b"approved test fixture"},
            selected,
        )
        selections: list[bytes] = []

        def stage(
            root: Path,
            destination: Path,
            skills: Path,
            *,
            selected: organization.Selection,
            project: str,
            playground: str,
            jira_source: str,
        ) -> None:
            self.assertEqual(skills, root / "skills")
            self.assertEqual(selected, reviewed.selection)
            self.assertEqual(project, "LAB")
            self.assertEqual(playground, "dev/agentworks-playground")
            self.assertTrue(jira_source.endswith("#" + "a" * 40))
            selections.append((root / name).read_bytes())
            destination.mkdir()

        with tempfile.TemporaryDirectory() as tmp, patch("tools.staging.stage_runtime", stage):
            for label, source in (("first", None), ("second", reviewed)):
                repo = Path(tmp) / label / "repo"
                for folder in ("tools/imports", "skills/agentworks-guided", "tests/agentworks"):
                    (repo / folder).mkdir(parents=True)
                (repo / "organization.example.json").write_bytes(example)
                (repo / "tools/imports/distribution.json").write_text("{}")
                (repo / "skills/agentworks-guided/SKILL.md").write_text("$agentworks:org-issues")
                staging.prepare(repo, source)
                self.assertEqual(
                    (repo / "skills/agentworks-guided/SKILL.md").read_text(),
                    "$agentworks:" + selected.names["issues"],
                )
            self.assertIn(b"Synthetic fixture", selections[0])
            self.assertEqual([reviewed.installed[name]], selections[1:])
            self.assertNotEqual(staging.identity(reviewed), staging.identity(None))
            self.assertNotEqual(
                staging.identity(reviewed), staging.identity(replace(reviewed, revision="b" * 40))
            )

            row = dict(
                id="tiny.one",
                scope="original",
                group="tiny",
                step=1,
                mode="local",
                fixtures=["example.Fixture.test_one"],
            )
            altered = dict(row, fixtures=["example.Fixture.test_another"])
            root = Path(tmp) / ("e" * 24)
            root.mkdir(mode=0o700)
            session.write(
                root / "run.json",
                dict(
                    run=root.name,
                    owner=session.os.getuid(),
                    selection={"check": row["id"]},
                    checks=[altered],
                ),
            )
            args = cli.argparse.Namespace(
                evidence=tmp,
                command="resume",
                run=root.name,
                check=row["id"],
                assignment=None,
                verdicts=None,
            )
            with (
                patch.object(selection, "catalog", return_value={"tiny.one": row}),
                patch.object(session, "perform") as worker,
                self.assertRaisesRegex(ValueError, "current catalog"),
            ):
                session.session(args)
            worker.assert_not_called()
