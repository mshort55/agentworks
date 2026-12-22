"""Opt-in comparison over fresh private Codex sessions. No inference."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any


def compare(directory: Path, scenario: str, change: str) -> dict[str, Any]:
    result = subprocess.run(
        [
            sys.executable,
            "-SB",
            "-m",
            "tools.compare_offline",
            "--scripted",
            scenario,
            "--change",
            change,
            str(directory),
        ],
        text=True,
        capture_output=True,
        timeout=90,
    )
    assert result.returncode == 0, (result.stderr, result.stdout)
    report = json.loads(result.stdout)
    assert report == json.loads((directory / "report.json").read_text())
    assert report["mode"] == "scripted"
    assert report["comparison"] == "unverified"
    assert report["pairs"][0]["matched"]
    assert report["pairs"][0]["requests_confirmed"]
    assert "winner" not in report
    return report


def test_lost_reply_repair_on_fresh_identical_candidates(tmp_path: Path) -> None:
    report = compare(tmp_path / "pair", "debug", "model")
    first, second = report["pairs"][0]["attempts"]
    assert first["inputs"] == second["inputs"]
    assert first["turns"][0]["session"] != second["turns"][0]["session"]
    for attempt, model in ((first, "gpt-5.5"), (second, "gpt-5.6-luna")):
        start, resume = attempt["turns"]
        assert start["session"] == resume["session"]
        assert resume["approval"] == "scripted"
        for turn in (start, resume):
            assert len(turn["prompt_sha256"]) == 64
            assert turn["role"] == "debugger"
            assert turn["requested"] == dict(model=model, effort="medium")
            assert turn["observed_requests"] == [turn["requested"]] * 2
            assert turn["observed_model"] is None
        assert attempt["evidence"]["after"]["attempts"] == ["runs", "requests"]
        assert attempt["assessment"]["delivery"] == "verified"
        assert attempt["elapsed"] > attempt["feedback"] > 0


def test_reviewer_effort_changes_on_same_defect_and_only_api_is_pushed(tmp_path: Path) -> None:
    report = compare(tmp_path / "pair", "guided", "reviewer-effort")
    first, second = report["pairs"][0]["attempts"]
    for attempt, effort in ((first, "medium"), (second, "high")):
        reviewer, publisher = attempt["turns"]
        assert reviewer["role"] == "reviewer"
        assert reviewer["requested"]["effort"] == effort
        assert publisher["role"] == "publisher"
        assert publisher["requested"]["effort"] == "medium"
        assert reviewer["session"] != publisher["session"]
        for turn in (reviewer, publisher):
            assert turn["observed_requests"] == [turn["requested"]] * 2
        evidence = attempt["evidence"]
        assert evidence["defect"] == "Eleven items need one page."
        assert evidence["branches"] == {
            "main": attempt["inputs"]["base"],
            "fix/api": attempt["inputs"]["head"],
        }
        assert len(evidence["history"]) == 1
        assert attempt["assessment"]["delivery"] == "verified"
