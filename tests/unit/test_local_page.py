import json
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from tools import ROOT, local_page


PAGE_DIFF = """diff --git a/page.txt b/page.txt
new file mode 100644
--- /dev/null
+++ b/page.txt
@@ -0,0 +1 @@
+Page 1 of 2"""


def turn(message: str = PAGE_DIFF) -> list[dict[str, object]]:
    return [
        dict(type="thread.started", thread_id=str(uuid4())),
        dict(type="turn.started"),
        dict(type="item.completed", item=dict(type="agent_message", text=message)),
        dict(type="turn.completed"),
    ]


def encode(events: list[dict[str, object]]) -> str:
    return "\n".join(map(json.dumps, events))


def test_pinned_loopback_source() -> None:
    fixture = ROOT / "tests/agentworks/acceptance/loopback.py"
    assert sha256(fixture.read_bytes()).hexdigest() == local_page.LOOPBACK


def test_accept_one_message_with_known_metadata_warning() -> None:
    events = turn()
    expected = events[0]["thread_id"], PAGE_DIFF
    assert local_page.response(encode(events)) == expected
    warning = dict(
        type="error",
        severity="warning",
        message=(
            "Model metadata for `gpt-5.4` not found. Defaulting to fallback metadata; "
            "this can degrade performance and cause issues."
        ),
    )
    events.insert(1, dict(type="item.completed", item=warning))
    assert local_page.response(encode(events)) == expected


def test_completed_turn_cannot_hide_failed_tool() -> None:
    events = turn()
    failed = dict(type="command_execution", status="failed", exit_code=1)
    events.insert(2, dict(type="item.completed", item=failed))
    with pytest.raises(ValueError):
        local_page.response(encode(events))


def test_reject_incomplete_or_changed_patch() -> None:
    for events in ([], turn()[:-1], turn(""), turn(PAGE_DIFF + "\n+extra"), turn() * 2):
        with pytest.raises(ValueError):
            local_page.response(encode(events))


def test_only_expected_file_added(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    existing = tmp_path / "other"
    existing.write_text("before")
    env = dict(PATH="/usr/bin:/bin", HOME=str(tmp_path), GIT_CONFIG_NOSYSTEM="1")
    before = local_page.snapshot()
    existing.write_text("after")
    with pytest.raises(ValueError, match="before applying"):
        local_page.apply(before, PAGE_DIFF, env)
    existing.write_text("before")

    def create(*args: object, **kwargs: object) -> None:
        (tmp_path / "page.txt").write_bytes(local_page.CONTENTS)

    with patch("subprocess.run", side_effect=create):
        local_page.apply(before, PAGE_DIFF, env)
    assert (tmp_path / "page.txt").read_bytes() == b"Page 1 of 2\n"
    with pytest.raises(ValueError, match="before applying"):
        local_page.apply(local_page.snapshot(), PAGE_DIFF, env)


@pytest.mark.parametrize("fault", ["no-file", "wrong-file", "extra-file"])
def test_successful_apply_must_match_exact_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    monkeypatch.chdir(tmp_path)
    before = local_page.snapshot()

    def mutation(*args: object, **kwargs: object) -> None:
        if fault == "wrong-file":
            Path("page.txt").write_text("incorrect")
        elif fault == "extra-file":
            Path("page.txt").write_bytes(local_page.CONTENTS)
            Path("unrelated").touch()

    with (
        patch("subprocess.run", side_effect=mutation),
        pytest.raises(ValueError, match="Expected only the page count change"),
    ):
        local_page.apply(before, PAGE_DIFF, {})
