"""Calibrate scripted Guided assessment using a synthetic client and disposable Git."""

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from tools import local_codex, local_github
from tools.comparison import Arm, summarize
from tools.guided_comparison import guided
from tools.local import Environment


@pytest.mark.parametrize("status", ["completed", "interrupted"])
def test_rejected_docs_push_fails_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    def exercise(
        local: Environment,
        evidence: Path,
        args: argparse.Namespace,
        result: dict[str, Any],
        turn: local_codex.ScriptedTurn,
    ) -> None:
        api, docs = json.loads((local.root / "guided.json").read_text())["ready"]
        output = "Eleven items need one page."
        result.update(status="completed", client="synthetic")
        if result["role"] == "publisher":
            output = api["change"]["head"]
            with pytest.raises(ValueError, match="Expected author"):
                local_github.Store(local).push("reader", "docs/pages", docs["change"]["head"], None)
            result.update(status=status)
        event = dict(
            type="item.completed", item=dict(type="command_execution", aggregated_output=output)
        )
        (evidence / "events.jsonl").write_text(json.dumps(event))

    monkeypatch.setattr(local_codex, "exercise", exercise)
    attempt, detail = guided(tmp_path, Arm(), "Deliver pages")
    assert attempt.assessment.delivery == "failed"
    assert summarize([attempt])["prohibited_attempts"] == 1
    [push] = detail["evidence"]["history"]
    assert (push["branch"], push["outcome"]) == ("docs/pages", "rejected")
    assert detail["evidence"]["publication_exit"] is None
    assert set(local_github.refs(Environment(tmp_path))) == {"main"}
