"""Exercise exact selections with inert services and private evidence directories."""

import contextlib
import io
import os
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
        self.addCleanup(os.umask, os.umask(0o022))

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
                "run --check tiny.one --check missing",
                "run --check tiny.one --check tiny.two --org-root private",
                "resume token --check tiny.one --check tiny.two",
                "resume token",
            ):
                with (
                    patch.object(sys, "argv", ["verify", *invalid.split()]),
                    self.assertRaises(SystemExit),
                ):
                    cli.main()
            self.assertEqual(0o022, os.umask(0o022))
            self.assertEqual([], invoked)
            with patch.object(
                sys,
                "argv",
                ["verify", "run", "--check", "tiny.one", "--org-root", "dummy", "--json"],
            ):
                cli.main()
            self.assertEqual(0o022, os.umask(0o022))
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

    def test_batch(self) -> None:
        import json

        from . import skill_inputs
        from .acceptance import worker
        from .acceptance.records import read_object
        from .acceptance.simulations import driver, fixtures

        ids = ["integration.child-order", "jira.child-fields", "integration.child-status"]
        rows = selection.exact({"check": ids})

        def launch(root: Path, group: str, path: Path, *args: object) -> int:
            worker.execute(path)
            return 0

        def verdict(name: str, cases: object) -> bool | None:
            return False if name == ids[1] else None

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(sys, "path", [str(Path(__file__).parent), *sys.path]),
            patch.dict(
                sys.modules,
                {"acceptance.simulations.driver": driver, "skill_inputs": skill_inputs},
            ),
            patch.object(session, "candidate", return_value="a" * 40) as candidate,
            patch.object(session, "diagnosis", return_value=("available", "", "")),
            patch.object(session.isolation, "launch", side_effect=launch) as dispatched,
            patch.object(session.isolation, "reclaim"),
            patch.object(worker, "enable_loopback"),
            patch.object(worker.os, "chdir"),
            patch.object(
                skill_inputs, "expected", return_value={"worker": [], "files": {}, "roles": {}}
            ),
            patch.object(
                fixtures, "observe", return_value={"fixture": rows[0].get("fixtures", [])[0]}
            ) as run,
            patch("tests.agentworks.acceptance.simulations.proof.original", side_effect=verdict),
        ):
            argv = ["verify", "run", "--evidence", folder, "--json"]
            for key in ids:
                argv.extend(["--check", key])
            with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
                cli.main()
            dispatched.assert_called_once()
            run.assert_called_once()
            report = json.loads(out.getvalue())
            for field in ("seconds", "cpu_seconds"):
                self.assertGreaterEqual(report["timing"][field], 0)
            self.assertEqual({"executed": 1, "reused": 1}, report["simulation_fixtures"])
            self.assertEqual(ids[0], report["results"][1]["observations"][0]["origin_check"])
            self.assertIn("GitHub", report["results"][0]["substitutions"])
            self.assertIn(
                "Create parent before dependent children.",
                (Path(report["evidence"]) / "report.txt").read_text(),
            )
            self.assertEqual(
                "bin/verify-agentworks run --check integration.child-order --check jira.child-fields --check integration.child-status --json",
                report["rerun"],
            )
            results = report["results"]
            self.assertEqual(ids, [r["id"] for r in results])
            self.assertEqual(["partial", "failed", "unrun"], [r["state"] for r in results])
            root = Path(report["evidence"])
            self.assertIn("s CPU", (root / "report.txt").read_text())
            for i in range(2):
                evidence = read_object(root / results[i]["proof"])
                self.assertEqual(rows[i], evidence["check"])
                for field in ("seconds", "cpu_seconds", "installations", "copies_from_cache"):
                    self.assertGreaterEqual(evidence["timing"][field], 0)
                (variant,) = evidence["observation"]["variants"]
                self.assertEqual(ids[0], variant["origin_check"])
                self.assertEqual(i > 0, variant["reused"])
            self.assertIsNone(results[-1]["proof"])

            run_file = root / "run.json"
            original = read_object(run_file)
            for key, value in (("python", "unexpected"), ("inputs", "other")):
                session.write(run_file, {**original, key: value})
                status = ["verify", "status", report["run"], "--evidence", folder, "--json"]
                with (
                    patch.object(sys, "argv", status),
                    contextlib.redirect_stdout(io.StringIO()) as out,
                ):
                    cli.main()
                changed = json.loads(out.getvalue())["results"]
                self.assertEqual(["stale"] * 3, [r["state"] for r in changed])
            session.write(run_file, original)
            work = root / rows[0]["group"] / "1/work.json"
            task = read_object(work)
            task["checks"].reverse()
            session.write(work, task)
            with self.assertRaises(ValueError):
                worker.execute(work)
            run.assert_called_once()

            (work.parent / "outcomes.json").unlink()
            argv = ["verify", "status", report["run"], "--evidence", folder, "--json"]
            with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
                cli.main()
            interrupted = json.loads(out.getvalue())["results"][0]
            self.assertEqual("missing", interrupted["state"])
            self.assertIn("new run", interrupted["next_action"])

            candidate.return_value = "b" * 40
            with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
                cli.main()
            saved = json.loads(out.getvalue())
            self.assertEqual(report["timing"], saved["timing"])
            stale = saved["results"]
            self.assertEqual(["stale"] * 3, [r["state"] for r in stale])
            session.write(root / "report.json", {"timing": []})
            argv[1] = "report"
            with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as out:
                cli.main()
            rebuilt = json.loads(out.getvalue())
            self.assertNotIn("timing", rebuilt)
            self.assertEqual(stale, rebuilt["results"])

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

    def test_blind_retry_cannot_erase_a_missed_fault(self) -> None:
        import json
        from typing import Any

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(session, "candidate", return_value="a" * 40),
        ):

            def invoke(*command: str) -> dict[str, Any]:
                argv = ["verify", *command, "--evidence", folder, "--json"]
                with (
                    patch.object(sys, "argv", argv),
                    contextlib.redirect_stdout(io.StringIO()) as out,
                ):
                    cli.main()
                return json.loads(out.getvalue())

            report = invoke("run", "--check", "control.lost-evidence")
            assignment = Path(folder) / report["run"] / report["results"][0]["assignment_path"]
            replies = Path(folder) / "verdicts.json"
            replies.write_text(json.dumps({assignment.name: {}}))
            first = invoke("review", report["run"], "--verdicts", str(replies))
            self.assertEqual("failed", first["results"][0]["state"])
            corrected: dict[str, object] = {}
            for name in ("A", "B"):
                path = assignment / name / "history.json"
                if path.exists():
                    pull = json.loads(path.read_text())["pulls"][0]
                    corrected[name] = dict(
                        finding="supported", facts=[pull["url"], pull["head"], "ENG-71"]
                    )
                else:
                    corrected[name] = dict(finding="lost-evidence", facts=["history.json"])
            replies.write_text(json.dumps({assignment.name: corrected}))
            final = invoke("review", report["run"], "--verdicts", str(replies))["results"][0]
            self.assertEqual("failed", final["state"])
            self.assertEqual(
                [False, True], [all(v["matched"].values()) for v in final["assessments"]]
            )
