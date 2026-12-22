"""Exercise the delivery setup cache with disposable synthetic readiness evidence."""

import sys
from collections.abc import Iterator
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import pytest
import test_factory


def template(home: Path, value: str) -> Mock:
    home.mkdir()
    (home / "saved").write_text(value)
    (home / "advance").touch()
    ready = Mock(home=home, env={"HOME": str(home), "AGENTWORKS_WORKER_CLIENT_SECRET": "synthetic"})
    ready.assertEqual = TestCase().assertEqual
    ready.setup.return_value = {"capabilities": {"delivery": "ready"}}
    return ready


@pytest.fixture
def cache(request: pytest.FixtureRequest) -> Iterator[test_factory.Installations]:
    installations = test_factory.Installations()
    yield installations
    request.node.user_properties.extend(
        [("cache_hit", installations.hits), ("cache_miss", installations.misses)]
    )
    installations.clear()


@pytest.mark.parametrize("change", ["candidate", "mode", "dependency", "credential", "expiry"])
def test_installation_rebuilt_on_change(
    tmp_path: Path, change: str, cache: test_factory.Installations
) -> None:
    root = tmp_path / "stage"
    source = root / "automation/agentworks/cli.py"
    dependency = root / "automation/worker/jira.lock"
    for path in (source, dependency):
        path.parent.mkdir(parents=True)
        path.write_text("first")
    initial, updated = template(tmp_path / "one", "initial"), template(tmp_path / "two", "new")
    readiness = Mock()
    readiness.Readiness.side_effect = [initial, updated]
    with (
        patch.dict(sys.modules, test_readiness=readiness),
        patch.object(test_factory, "ROOT", root),
        patch.object(test_factory, "time", side_effect=[0, 1, 1800 if change == "expiry" else 2]),
    ):
        first, second, third = (tmp_path / name for name in ("first", "second", "third"))
        env = cache.copy_to(first)
        env["HOME"] = "changed"
        (first / "saved").write_text("changed")
        assert cache.copy_to(second)["HOME"] == str(second)
        assert (second / "saved").read_text() == "initial"
        if change == "credential":
            initial.env["AGENTWORKS_WORKER_CLIENT_SECRET"] = "rotated"
        elif change == "candidate":
            source.write_text("second")
        elif change == "mode":
            source.chmod(0o700)
        elif change == "dependency":
            dependency.write_text("second")
        cache.copy_to(third)
        assert (third / "saved").read_text() == "new"
        assert (cache.builds, cache.hits) == (2, 1)


def test_failed_setup_is_never_reused(tmp_path: Path, cache: test_factory.Installations) -> None:
    stage = tmp_path / "stage"
    stage.mkdir()
    failed = template(tmp_path / "failed", "partial")
    failed.setup.side_effect = RuntimeError("setup interrupted")
    fresh = template(tmp_path / "fresh", "ready")
    readiness = Mock()
    readiness.Readiness.side_effect = [failed, fresh]
    destination = tmp_path / "copy"
    with (
        patch.dict(sys.modules, test_readiness=readiness),
        patch.object(test_factory, "ROOT", stage),
    ):
        with pytest.raises(RuntimeError, match="setup interrupted"):
            cache.copy_to(destination)
        assert not destination.exists()
        cache.copy_to(destination)
        assert (destination / "saved").read_text() == "ready"
        assert (cache.builds, cache.hits, cache.misses) == (1, 0, 2)
