"""Private writable state for reviewed pytest cases only."""

import os
import sys
import tempfile
from collections.abc import Generator, Iterator
from pathlib import Path
from unittest.mock import patch

import pytest


def reviewed(path: Path) -> bool:
    return path.relative_to(Path(__file__).parent).parts[0] in {"unit", "fast", "connected"}


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(
    collector: pytest.Collector,
) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    # Test modules can load hosted code before fixture setup.
    if isinstance(collector, pytest.Module) and reviewed(collector.path):
        with patch.dict(os.environ, {}, clear=True):
            return (yield)
    return (yield)


@pytest.fixture(autouse=True)
def private_home(request: pytest.FixtureRequest) -> Iterator[None]:
    if not reviewed(request.path):
        yield
        return
    root: Path = request.getfixturevalue("tmp_path")
    home, temp = root / ".home", root / ".tmp"
    home.mkdir(mode=0o700)
    temp.mkdir(mode=0o700)
    env = {
        "HOME": str(home),
        "TMPDIR": str(temp),
        "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "file",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    with patch.dict(os.environ, env, clear=True), patch.object(tempfile, "tempdir", str(temp)):
        yield
