"""Reject missing or stale scope before execution."""

from pathlib import Path

import pytest

from tests.verification_project import candidate, commit, release_plan, run, verify

repo = pytest.fixture(candidate)


def test_empty_group_cannot_borrow_other_passes(repo: Path) -> None:
    (repo / "tests/fast/test_fast.py").unlink()
    report = verify(repo, "--require", "tests/unit", "--require", "tests/fast")
    assert report["empty"] == ["tests/fast"]
    assert report["state"] == "unmet"


@pytest.mark.parametrize(
    "change",
    [
        {"release_checks": []},
        {"candidate": "a" * 40},
        {"inputs": {"../reviewed": "0" * 64}},
        {"release_checks": ["tests/unit/test_demo.py"]},
        {"live": {"state": "passed"}},
        {"required": []},
        {"required": ["tests/fast", "tests/connected"]},
        {"required": ["tests/unit", "tests/connected"]},
        {"required": ["tests/unit", "tests/fast"]},
        {"providers": "service"},
    ],
)
def test_release_rejects_stale_or_incomplete_scope(repo: Path, change: dict[str, object]) -> None:
    report = verify(repo, "--release", str(release_plan(repo, **change)))
    assert report["state"] == "blocked"
    assert not report["attempts"]


def test_release_rejects_redirected_cases_before_collection(repo: Path) -> None:
    outside = repo.parent / "outside.py"
    outside.write_text(
        "from pathlib import Path\nPath('../collected').touch()\ndef test_extra(): pass\n"
    )
    (repo / "tests/connected/test_extra.py").symlink_to(outside)
    commit(repo)
    report = verify(repo, "--release", str(release_plan(repo)))
    assert report["state"] == "blocked"
    assert "redirected" in report["reason"]
    assert not (repo.parent / "collected").exists()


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


def test_clean_scope_refuses_untracked_cases_hidden_by_git_preferences(repo: Path) -> None:
    run(repo, "git", "config", "status.showUntrackedFiles", "no").check_returncode()
    (repo / "tests/unit/test_unreviewed.py").write_text("def test_extra(): pass")
    report = verify(repo, "--clean", "--require", "tests/unit")
    assert report["state"] == "blocked"
    assert not report["attempts"]
