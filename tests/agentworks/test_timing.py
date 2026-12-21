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
        ):
            import test_factory

            def template() -> Mock:
                folder = tempfile.TemporaryDirectory()
                self.addCleanup(folder.cleanup)
                home = Path(folder.name)
                (home / "advance").touch()
                (home / "saved").write_text("original")
                env = {"HOME": folder.name, "PATH": folder.name + ":/usr/bin"}
                ready = Mock(home=home, env=env)
                ready.assertEqual = self.assertEqual
                ready.setup.return_value = {"capabilities": {"delivery": "ready"}}

                def cleanup() -> bool:
                    folder.cleanup()
                    return True

                ready.doCleanups.side_effect = cleanup
                return ready

            cache = test_factory.Installations()
            self.addCleanup(cache.clear)
            initial, failed, retry, reset = (template() for _ in range(4))
            failed.setup.side_effect = RuntimeError("probe failed")
            with (
                patch("test_readiness.Readiness", side_effect=[initial, failed, retry, reset]),
                patch.object(test_factory.runner, "serve"),
                patch.object(test_factory, "installations", cache),
                patch.object(test_factory, "time", side_effect=[100, 1899, 1900, 1900, 100]),
            ):
                first, second = test_factory.FactoryFixture(), test_factory.FactoryFixture()
                for case in (first, second):
                    self.addCleanup(case.doCleanups)
                    case.setUp()
                    self.assertEqual(case.home, Path(case.env["HOME"]))
                    self.assertEqual(f"{case.home}:/usr/bin", case.env["PATH"])
                    self.assertEqual("original", (case.home / "saved").read_text())
                    (case.home / "saved").write_text("changed")
                    case.env["PATH"] = "changed"
                self.assertNotEqual(first.home, second.home)
                self.assertEqual("original", (initial.home / "saved").read_text())
                initial.tick.assert_called_once_with(400)
                self.assertEqual((1, 1), (cache.builds, cache.hits))

                with tempfile.TemporaryDirectory() as target:
                    with self.assertRaisesRegex(RuntimeError, "probe failed"):
                        cache.copy_to(Path(target))
                    self.assertFalse(initial.home.exists())
                    self.assertFalse(failed.home.exists())
                    self.assertEqual("changed", (first.home / "saved").read_text())
                    cache.copy_to(Path(target))
                    cache.copy_to(Path(target))
                    self.assertFalse(retry.home.exists())
                    self.assertEqual((3, 1), (cache.builds, cache.hits))
                    cache.clear()
                    cache.clear()
                    reset.doCleanups.assert_called_once()
                    self.assertFalse(reset.home.exists())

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
            self.assertEqual(1, len(fixtures.gather(pair, {})["variants"]))
            self.assertEqual(9, observe.call_count)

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
        with patch.object(timing.selection, "method") as load:
            invalid: list[Check] = [
                {**row, "mode": "live"},
                {**row, "scope": "setup"},
                {**row, "area": "local"},
                {**row, "requires": ["codex"]},
                {**row, "fixtures": []},
            ]
            for change in invalid:
                with self.assertRaises(ValueError):
                    timing.selection.simulation(change)
            load.assert_not_called()
        case = "test_factory.Factory.test_plan_required_before_any_request"
        self.assertEqual([], timing.select([case, case], []))
        ids = ["jira.duplicate-brief", "jira.duplicate-pause"]
        self.assertEqual(ids, [check["id"] for check in timing.select([case], ids)])
        with patch.object(timing.session, "candidate") as stage:
            for name in (
                "test_delivery",
                "test_delivery.Delivery.*",
                "os.path.test_other",
                "test_delivery.Delivery.test_likely_duplicate_stops_before_any_assignment",
            ):
                with self.assertRaises(ValueError):
                    timing.run([case, name], ids)
            for invalid_id in ("", ids[0], "jira.*", "commands.all-nine"):
                with self.assertRaises(ValueError):
                    timing.run([case], [*ids, invalid_id])
            with self.assertRaises(ValueError):
                timing.run([], [])
            stage.assert_not_called()
