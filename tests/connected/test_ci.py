"""Compare required and diagnostic results across separate CI runs."""

from pathlib import Path

import pytest

from tests.ci_project import checkout, ci, commit

project = pytest.fixture(checkout)


def test_required_selection_is_public_and_rejects_skips(project: Path) -> None:
    result = ci(project, "tests")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 completed" in result.stdout
    (project / "tests/fast/test_fast.py").write_text(
        "import pytest\ndef test_example(): pytest.skip('unavailable')"
    )
    commit(project)
    result = ci(project, "tests")
    assert result.returncode != 0 and "unmet" in result.stdout


def test_connected_selection_requires_an_independent_pass(project: Path) -> None:
    result = ci(project, "connected")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 completed" in result.stdout
    (project / "tests/connected/test_connected.py").write_text(
        "import pytest\ndef test_example(): pytest.skip('unavailable')"
    )
    commit(project)
    result = ci(project, "connected")
    assert result.returncode != 0 and "unmet" in result.stdout


def test_quarantine_failure_stays_visible_and_separate(project: Path) -> None:
    directory = project / "tests/quarantine"
    (directory / "test_problem.py").write_text("def test_problem(): assert False")
    (directory / "registry.toml").write_text("""
["test_problem.py"]
owner = "installer maintainers"
reason = "intermittent failure"
remove_when = "verified fix"
replacement = "tests/unit/test_unit.py::test_example"
""")
    commit(project)
    result = ci(project, "tests")
    assert result.returncode == 0 and "2 completed" in result.stdout
    assert "test_problem.py::test_problem" not in result.stdout
    diagnostic = ci(project, "quarantine")
    assert diagnostic.returncode != 0 and "unmet" in diagnostic.stdout
    assert "test_problem.py::test_problem" in diagnostic.stdout
    assert "installer maintainers" in diagnostic.stdout
