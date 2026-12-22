"""Compare independent pytest selection and execution with private evidence."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

from tests.verification_project import candidate, release_plan, run, verify

repo = pytest.fixture(candidate)


def test_required_cases_must_pass_even_when_pytest_returns_success(repo: Path) -> None:
    (repo / "tests/unit/test_more.py").write_text("""
import pytest
def test_skip(): pytest.skip('incomplete')
""")
    report = verify(repo, "--require", "tests/unit")
    assert report["candidate"].endswith("+dirty")
    assert report["state"] == "unmet"
    (first,) = report["attempts"]
    assert first["exit"] == 0
    assert first["completed"] == {
        "tests/unit/test_demo.py::test_demo": "passed",
        "tests/unit/test_more.py::test_skip": "skipped",
    }


def test_successful_producer_omitted_required_case(repo: Path) -> None:
    (repo / "tests/unit/test_extra.py").write_text("def test_extra(): pass\n")
    (repo / "conftest.py").write_text("""
def pytest_collection_modifyitems(config, items):
    if not config.option.collectonly:
        items.pop()
""")
    report = verify(repo, "--require", "tests/unit")
    assert report["state"] == "unmet"
    assert report["expected"] == [
        "tests/unit/test_demo.py::test_demo",
        "tests/unit/test_extra.py::test_extra",
    ]
    (first,) = report["attempts"]
    assert first["exit"] == 0
    assert first["selected"] == ["tests/unit/test_demo.py::test_demo"]


@pytest.mark.parametrize("stop", ["os._exit(0)", "raise KeyboardInterrupt()"])
def test_interruption_keeps_first_result_but_blocks_selection(repo: Path, stop: str) -> None:
    (repo / "tests/unit/test_more.py").write_text(f"import os\ndef test_stop(): {stop}\n")
    report = verify(repo, "--require", "tests/unit")
    (first,) = report["attempts"]
    assert first["completed"] == {"tests/unit/test_demo.py::test_demo": "passed"}
    assert first["missing"] == ["tests/unit/test_more.py::test_stop"]
    assert report["state"] == "unmet"


def test_diagnostic_retry_preserves_failure(repo: Path) -> None:
    (repo / "tests/unit/test_demo.py").write_text("""
from pathlib import Path
def test_demo():
    mark = Path("../marker")
    if not mark.exists():
        mark.touch()
        assert False
""")
    report = verify(repo, "--require", "tests/unit", "--diagnostic-retry")
    assert [a["passed"] for a in report["attempts"]] == [False, True]
    assert report["state"] == "unmet"


def test_optional_file_is_excluded_from_reviewed_scope(repo: Path) -> None:
    (repo / "tests/unit/test_more.py").write_text("raise RuntimeError()")
    report = verify(
        repo, "--require", "tests/unit", "--optional", "tests/unit/test_more.py", code=0
    )
    assert report["state"] == "passed"
    assert report["optional"] == ["tests/unit/test_more.py"]
    assert report["expected"] == ["tests/unit/test_demo.py::test_demo"]
    assert "--optional tests/unit/test_more.py" in report["rerun"]


@pytest.mark.parametrize("changed", ["uv.lock", "../reviewed", "tests/unit/test_demo.py"])
def test_changed_inputs_within_a_dirty_run_require_fresh_proof(repo: Path, changed: str) -> None:
    (repo.parent / "reviewed").write_text("private-review-canary")
    (repo / "tests/unit/test_demo.py").write_text(f"""
from pathlib import Path
def test_demo():
    Path("{changed}").write_text("changed")
""")
    report = verify(repo, "--require", "tests/unit", "--input", "../reviewed")
    assert report["attempts"][0]["exit"] == 0
    assert report["state"] == "stale"
    assert "private-review-canary" not in json.dumps(report)


def test_rehearsal_executes_additional_release_checks_and_cannot_reuse_proof(repo: Path) -> None:
    plan = release_plan(repo)
    report = verify(repo, "--release", str(plan), code=0)
    assert report["state"] == "passed"
    assert report["expected"] == [
        "tests/unit/test_demo.py::test_demo",
        "tests/release/test_package.py::test_package",
    ]
    assert report["plan"] == hashlib.sha256(plan.read_bytes()).hexdigest()
    result = run(
        repo,
        sys.executable,
        "-m",
        "tools.verification",
        "--evidence",
        str(repo.parent / "proof"),
        "--release",
        str(plan),
    )
    assert result.returncode != 0


def test_release_live_obligations_cannot_be_satisfied_by_local_passes(repo: Path) -> None:
    plan = release_plan(repo, models=["delivery"], providers=["publication"])
    report = verify(repo, "--release", str(plan))
    assert report["state"] == "unmet"
    assert report["attempts"][0]["passed"]
    assert report["unknowns"] == {"providers": ["publication"], "models": ["delivery"]}


def test_record_from_different_attempt_cannot_mask_a_failure(repo: Path) -> None:
    (repo / "conftest.py").write_text("""
import pytest
from pathlib import Path

@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session):
    if not session.config.option.collectonly:
        path = Path(session.config.getoption("--verification-record"))
        old = Path("../previous")
        if old.exists():
            path.write_bytes(old.read_bytes())
            session.exitstatus = 0
        else:
            old.write_bytes(path.read_bytes())
""")
    (repo / "tests/unit/test_demo.py").write_text("""
from pathlib import Path
def test_demo():
    assert not Path('../previous').exists()
""")
    verify(repo, "--require", "tests/unit", code=0)
    (repo.parent / "proof").rename(repo.parent / "original")
    report = verify(repo, "--require", "tests/unit")
    assert report["state"] == "unmet"


def test_release_rejects_ambient_omissions(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repo / "tests/unit/test_extra.py").write_text("def test_extra(): assert False\n")
    run(repo, "git", "add", ".").check_returncode()
    run(
        repo,
        "git",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        "add required case",
    ).check_returncode()
    plan = release_plan(repo)
    monkeypatch.setenv("PYTEST_ADDOPTS", "--ignore=tests/unit/test_extra.py")
    report = verify(repo, "--release", str(plan))
    assert report["state"] == "blocked"
    assert "PYTEST_ADDOPTS" in report["reason"]
    assert report["attempts"] == []
