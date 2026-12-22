"""Rehearse a reviewer challenging synthetic pytest producers."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


def run(root: Path, *command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=root,
        env={
            "HOME": str(root.parent),
            "PATH": os.defpath,
            "PYTHONPATH": str(Path(__file__).parents[2]),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "candidate"
    suite = root / "tests/unit"
    suite.mkdir(parents=True)
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (root / "uv.lock").write_text("synthetic dependencies")
    (root / ".gitignore").write_text("__pycache__/\n")
    (suite / "test_demo.py").write_text("def test_demo(): pass\n")
    release = root / "tests/release"
    release.mkdir()
    (release / "test_package.py").write_text("def test_package(): pass\n")
    run(root, "git", "init", "-q").check_returncode()
    run(root, "git", "add", ".").check_returncode()
    run(
        root,
        "git",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        "fixture",
    ).check_returncode()
    return root


def verify(repo: Path, *options: str, code: int = 1) -> dict[str, Any]:
    evidence = repo.parent / "proof"
    result = run(
        repo, sys.executable, "-m", "tools.verification", "--evidence", str(evidence), *options
    )
    assert result.returncode == code, result.stdout + result.stderr
    report = evidence / "report.json"
    assert report.exists(), result.stdout + result.stderr
    assert report.stat().st_mode & 0o077 == 0
    return json.loads(report.read_text())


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


def test_empty_group_cannot_borrow_other_passes(repo: Path) -> None:
    (repo / "tests/fast").mkdir()
    report = verify(repo, "--require", "tests/unit", "--require", "tests/fast")
    assert report["empty"] == ["tests/fast"]
    assert report["state"] == "unmet"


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


def release_plan(repo: Path, **changes: object) -> Path:
    (repo.parent / "reviewed").write_text("spec")
    plan = repo.parent / "release.json"
    reviewed: dict[str, Any] = dict(
        candidate=run(repo, "git", "rev-parse", "HEAD").stdout.strip(),
        required=["tests/unit"],
        release_checks=["tests/release"],
        inputs={"../reviewed": hashlib.sha256(b"spec").hexdigest()},
        providers=[],
        models=[],
    )
    plan.write_text(json.dumps(reviewed | changes))
    return plan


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


@pytest.mark.parametrize(
    "change",
    [
        {"release_checks": []},
        {"candidate": "a" * 40},
        {"inputs": {"../reviewed": "0" * 64}},
        {"release_checks": ["tests/unit/test_demo.py"]},
        {"live": {"state": "passed"}},
        {"required": []},
        {"providers": "service"},
    ],
)
def test_release_rejects_stale_or_incomplete_scope(repo: Path, change: dict[str, object]) -> None:
    report = verify(repo, "--release", str(release_plan(repo, **change)))
    assert report["state"] == "blocked"
    assert not report["attempts"]


def test_release_live_obligations_cannot_be_satisfied_by_local_passes(repo: Path) -> None:
    plan = release_plan(repo, models=["delivery"], providers=["publication"])
    report = verify(repo, "--release", str(plan))
    assert report["state"] == "unmet"
    assert report["attempts"][0]["passed"]
    assert report["unknowns"] == {"providers": ["publication"], "models": ["delivery"]}


@pytest.mark.parametrize(
    "source",
    [
        "import pytest\npytest.skip('blocked', allow_module_level=True)",
        "def test_also_required(): pass",
    ],
)
def test_hidden_collection_gaps_cannot_satisfy_a_required_group(repo: Path, source: str) -> None:
    (repo / "tests/unit/test_more.py").write_text(source)
    (repo / "conftest.py").write_text("""
def pytest_collection_modifyitems(items):
    items[:] = [i for i in items if i.name == 'test_demo']
""")
    report = verify(repo, "--require", "tests/unit")
    assert report["state"] == "unmet"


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


def test_clean_scope_refuses_untracked_cases_hidden_by_git_preferences(repo: Path) -> None:
    run(repo, "git", "config", "status.showUntrackedFiles", "no").check_returncode()
    (repo / "tests/unit/test_unreviewed.py").write_text("def test_extra(): pass")
    report = verify(repo, "--clean", "--require", "tests/unit")
    assert report["state"] == "blocked"
    assert not report["attempts"]
