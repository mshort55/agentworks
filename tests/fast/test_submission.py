"""Repeat an approved selection against synthetic private Actions records."""

import base64
import json
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import pytest
from agentworks import cli, github
from agentworks.intake import Selection

from tools.local_run import Store

RUN = "6f4d358df911fea58a0233ea871d3946fa0a3a6f98a8a4818c74a7b76bacbe15"
ROOT = "repos/dev/agentworks-actions"
DESTINATIONS = {"team/app": {"base": "main", "selection": RUN}}
QUEUED = dict(run=RUN, status="queued", stage="queued")
ACTIVE = dict(run=RUN, release="pin", delivery_enabled=True, stage="validate", status="running")


@pytest.mark.parametrize(
    ("receipt", "accepted", "destinations"),
    [
        pytest.param(QUEUED, True, DESTINATIONS, id="queued"),
        pytest.param(ACTIVE, True, DESTINATIONS, id="active"),
        pytest.param(ACTIVE | {"release": "other"}, False, DESTINATIONS, id="wrong-pin"),
        pytest.param(ACTIVE | {"digest": "other"}, False, DESTINATIONS, id="conflicting-digest"),
        pytest.param(
            ACTIVE | {"destinations": dict[str, object]()},
            False,
            DESTINATIONS,
            id="conflicting-target",
        ),
        pytest.param(
            ACTIVE
            | {
                "snapshot": "revision",
                "digest": "other",
                "snapshots": [ACTIVE | {"destinations": DESTINATIONS}],
            },
            True,
            DESTINATIONS,
            id="revised",
        ),
        pytest.param(
            dict(run=RUN, stage="queued", status="running"), False, DESTINATIONS, id="inconsistent"
        ),
        pytest.param(None, False, DESTINATIONS, id="missing"),
        pytest.param(QUEUED, False, {"team/app": {"selection": "other"}}, id="wrong-digest"),
        pytest.param(QUEUED, False, {"team/other": {"selection": RUN}}, id="wrong-target"),
    ],
)
def test_submission_retry_never_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    receipt: dict[str, object] | None,
    accepted: bool,
    destinations: dict[str, dict[str, str]],
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("plan.txt").write_text("plan")
    args = Namespace(
        operation="submit",
        yes=True,
        plan=["plan.txt"],
        file=["plan.txt"],
        target=["team/app"],
        playground_run=None,
        base=None,
        scenario=None,
    )
    request = dict(
        operation="submit",
        release="pin",
        destinations=destinations,
        selection=dict(files={"plan.txt": "cGxhbg=="}, plans=["plan.txt"], targets=["team/app"]),
    )
    records = {f"requests/{RUN}.json": request, f"runs/{RUN}.json": receipt}
    writes: list[str] = []

    def api(path: str, method: str = "GET", *args: object, **kwargs: object) -> object:
        if method != "GET":
            writes.append(path)
            return {"commit": {"sha": "changed"}}
        if path.startswith(ROOT + "/contents/"):
            record = records[path.removeprefix(ROOT + "/contents/")]
            if record is None:
                return None
            return dict(sha="saved", content=base64.b64encode(json.dumps(record).encode()))
        return {
            "user": {"login": "dev"},
            ROOT: dict(
                owner=dict(login="dev", type="User"),
                private=True,
                fork=False,
                default_branch="main",
            ),
            ROOT + "/collaborators": list[object](),
            ROOT + "/keys": list[object](),
            ROOT + "/invitations": list[object](),
        }[path]

    with patch.object(cli, "api", api), patch.object(github, "api", api):
        if accepted:
            cli.submit(args)
            assert (
                capsys.readouterr().out.strip()
                == f"https://github.com/dev/agentworks-actions/blob/main/runs/{RUN}.json"
            )
        else:
            with pytest.raises(ValueError, match=r"Conflicting private submission.*Inspect"):
                cli.submit(args)
            assert capsys.readouterr().out == ""
    assert writes == []


def test_lost_reply_reuses_saved_pair_from_two_fresh_clients(tmp_path: Path) -> None:
    database = tmp_path / "runs.sqlite3"
    selection = Selection(files={"plan.txt": "cGxhbg=="}, plans=["plan.txt"], targets=["team/app"])
    approvals = 0

    def approve() -> tuple[str, dict[str, dict[str, str]]]:
        nonlocal approvals
        approvals += 1
        return "pin", DESTINATIONS

    cli.automated(Store(database), selection, approve)  # Discard the first reply.
    saved = Store(database).inspect(RUN)
    assert saved["receipt"] == QUEUED
    assert saved["request"]["selection"] == selection
    assert [event["kind"] for event in saved["attempts"]] == ["runs", "requests"]

    for _ in range(2):
        assert cli.automated(Store(database), selection, approve) == RUN
        assert Store(database).runs() == [RUN]
        assert Store(database).inspect(RUN) == saved
    assert approvals == 1
