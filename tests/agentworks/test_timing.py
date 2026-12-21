"""Exercise synthetic timing boundaries without launching any service or product."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from . import skill_inputs
from .acceptance import timing
from .acceptance.records import Check, Shared, catalog
from .acceptance.simulations import fixtures


class Timing(unittest.TestCase):
    def test_disposable_copies(self) -> None:
        with (
            patch.object(sys, "path", [str(Path(__file__).parent), *sys.path]),
            patch.dict(sys.modules, {"test_readiness": Mock()}),
            tempfile.TemporaryDirectory() as root,
        ):
            import test_factory

            template = Path(root)
            (template / "advance").touch()
            (template / "saved").write_text("original")
            ready = Mock(home=template, env={"HOME": root, "PATH": root + ":/usr/bin"})
            ready.assertEqual = self.assertEqual
            ready.setup.return_value = {"capabilities": {"delivery": "ready"}}
            with (
                patch("test_readiness.Readiness", return_value=ready) as build,
                patch.object(test_factory.runner, "serve"),
                patch.object(test_factory.atexit, "register"),
            ):
                self.addCleanup(test_factory.ready_installation.cache_clear)
                first, second = test_factory.FactoryFixture(), test_factory.FactoryFixture()
                for case in (first, second):
                    self.addCleanup(case.doCleanups)
                    case.setUp()
                    self.assertEqual(case.home, Path(case.env["HOME"]))
                    self.assertEqual("original", (case.home / "saved").read_text())
                    (case.home / "saved").write_text("changed")
                self.assertNotEqual(first.home, second.home)
                self.assertEqual("original", (template / "saved").read_text())
                build.assert_called_once()
                ready.tick.assert_called_once_with(400)

    def test_compatible_observations(self) -> None:
        checks = catalog()
        one, two = checks["jira.duplicate-pause"], checks["jira.duplicate-brief"]
        shared: Shared = {"fixtures": {}}
        with (
            patch.dict(sys.modules, {"skill_inputs": skill_inputs}),
            patch.object(
                skill_inputs, "expected", return_value={"worker": [], "files": {}, "roles": {}}
            ) as pins,
            patch.object(fixtures, "observe", return_value={"calls": []}) as observe,
        ):
            first = fixtures.gather(one, shared)["variants"][0]
            self.assertFalse(first["reused"])
            first["calls"].append("changed")
            second = fixtures.gather(two, shared)["variants"][0]
            self.assertEqual([], second["calls"])
            self.assertTrue(second["reused"])
            observe.assert_called_once()
            fixtures.gather(two, {})
            fixtures.gather({**two, "scope": "setup"}, shared)
            fixtures.gather({**two, "requires": ["git", "codex"]}, shared)
            pins.return_value["worker"] = ["new"]
            fixtures.gather(two, shared)
            pins.return_value["roles"] = {"review": "other"}
            fixtures.gather(two, shared)
            self.assertEqual(6, observe.call_count)
            observe.return_value = {"failure": {"kind": "AssertionError"}}
            fresh: Shared = {"fixtures": {}}
            pair: Check = {**two, "fixtures": ["first", "second"]}
            for _ in range(2):
                (failed,) = fixtures.gather(pair, fresh)["variants"]
                self.assertFalse(failed["reused"])
            self.assertEqual(8, observe.call_count)
            self.assertEqual(2, len(fixtures.gather(pair, {})["variants"]))

        class Dirty(unittest.TestCase):
            record = None
            reply = None

            def test_case(self) -> None:
                self.addCleanup(self.fail)

        with patch.object(fixtures, "import_module", return_value=Mock(Dirty=Dirty)):
            data = fixtures.observe("example.Dirty.test_case")
            self.assertEqual("CleanupError", data["failure"]["kind"])

    def test_narrow_selections(self) -> None:
        row = catalog()["jira.duplicate-pause"]
        with patch.object(timing, "method") as load:
            invalid: list[Check] = [
                {**row, "mode": "live"},
                {**row, "scope": "setup"},
                {**row, "area": "local"},
                {**row, "requires": ["codex"]},
                {**row, "fixtures": []},
            ]
            for change in invalid:
                with self.assertRaises(ValueError):
                    timing.simulation(change)
            load.assert_not_called()
        for name in ("test_delivery", "test_delivery.Delivery.*", "os.path.test_other"):
            with self.assertRaises(ValueError):
                timing.method(name)
