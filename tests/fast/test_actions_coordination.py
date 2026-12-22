"""Offline workflow packaging with synthetic inputs, without providers or hosted jobs."""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest
from agentworks import intake, recovery, release, results
from agentworks.contracts import JsonObject

from tests.agentworks import runner
from tools.staging import ROOT, copy_skill, stage_runtime


def test_frozen_workflow_time_keeps_real_process_deadline(tmp_path: Path) -> None:
    bootstrap = tmp_path / "bootstrap.py"
    bootstrap.write_text(
        "import pathlib, time\n"
        "pathlib.Path('observed').write_text(str(time.time()))\n"
        "time.sleep(3)\n"
    )
    digest = sha256(bootstrap.read_bytes()).hexdigest()
    step = f'run: echo "{digest}  bootstrap.py" | sha256sum --check --strict -'
    with pytest.raises(subprocess.TimeoutExpired):
        runner.launch(
            step,
            "python3 -I -B -S bootstrap.py",
            tmp_path,
            {"PATH": str(Path(sys.executable).parent), "CLOCK": "1234"},
            timeout=0.5,
        )
    assert (tmp_path / "observed").read_text() == "1234.0"


@pytest.mark.parametrize(
    ("workflow", "job", "event"),
    [
        ("agentworks", "coordinate", "push"),
        ("agentworks-watch", "coordinate", "schedule"),
        ("agentworks-recover", "recover", "workflow_run"),
        ("agentworks-recover", "record-interruption", "workflow_run"),
    ],
)
def test_packaged_job_reaches_offline_boundary(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], workflow: str, job: str, event: str
) -> None:
    checkout, pin = package(tmp_path)
    source = (checkout / ".github/workflows" / f"{workflow}.yml").read_text()
    steps = source.split(f"\n  {job}:\n")[1].split("\n  record-interruption:")[0]
    digest = sha256((checkout / "bootstrap.py").read_bytes()).hexdigest()
    check, command = [line.split("run: ")[1] for line in steps.splitlines() if "run: " in line]
    assert check == f'echo "{digest}  bootstrap.py" | sha256sum --check --strict -'
    assert command == "python3 -I -B -S bootstrap.py"
    env = dict(
        PATH=str(Path(sys.executable).parent),
        AGENTWORKS_RELEASE_SHA256=pin,
        GITHUB_REPOSITORY="dev/agentworks-actions",
        GITHUB_ACTOR="dev",
        GITHUB_TRIGGERING_ACTOR="dev",
        GITHUB_EVENT_NAME=event,
        GITHUB_JOB=job,
    )
    # No workflow access. Stop before the first repository operation.
    with pytest.raises(subprocess.CalledProcessError):
        runner.launch(steps, command, checkout, env, timeout=5)
    assert "Missing private workflow access" in capfd.readouterr().err


def package(tmp_path: Path) -> tuple[Path, str]:
    inputs = tmp_path / "skills"
    copy_skill(ROOT / "skills", "agentworks-guided", inputs)
    for name in release.WORKER:
        folder = inputs / name
        folder.mkdir()
        (folder / "SKILL.md").write_text("Synthetic " + name)
    runtime = tmp_path / "runtime"
    stage_runtime(ROOT, runtime, inputs)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    assemble = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from agentworks import release

files = release.bundle({"owner": "dev"})
for name, content in files.items():
    destination = Path(sys.argv[1]) / name
    destination.parent.mkdir(exist_ok=True, parents=True)
    destination.write_bytes(content)
print(release.pin(files))
"""
    pin = subprocess.check_output(
        [sys.executable, "-ISB", "-c", assemble, checkout],
        cwd=runtime / "automation",
        text=True,
        timeout=5,
    )
    return checkout, pin.strip()


def replay(checkout: Path, request: JsonObject) -> JsonObject:
    return json.loads(
        subprocess.check_output(
            [sys.executable, "-ISB", Path(__file__).with_name("actions_records.py")],
            cwd=checkout,
            env={"PATH": str(checkout)},
            input=json.dumps(request),
            text=True,
            timeout=5,
        )
    )


def test_packaged_validation_matches_local_decisions_after_worker_replacement(
    tmp_path: Path,
) -> None:
    checkout, pin = package(tmp_path)
    plan = intake.Selection(files={"plan": "YQ=="}, plans=["plan"], targets=["team/app"])
    run = intake.validation_id(plan, pin)
    queued = intake.reservation(run, False)
    blocker = dict(reason="Missing scope", affected=["plan"], needed="Clarification")
    request = dict(selection=plan, release=pin, receipt=queued, blocker=blocker)
    report = replay(checkout, request)
    saved = report["receipt"]
    first, replacement = report["workers"]
    assert first["execution"] != replacement["execution"] == saved["execution"]
    assert first["files"] == replacement["files"] == plan["files"]
    assert saved["run"] == run and saved["files"] == ["plan"]
    start, stopped, restart, accepted = saved["history"]
    assert (start["started"], restart["started"]) == (first["execution"], saved["execution"])
    assert stopped["attempt"] == first["attempt"] == saved["origin_attempt"]
    assert stopped["execution"] == first["execution"]
    assert accepted["result"]["execution"] == saved["execution"]

    # Exercise the decisions used by local progress on the same worker observations.
    initial = intake.initial_validation(queued, run, False, pin, "rev", "private", plan)
    assert initial
    running = dict(initial, attempt=first["attempt"], execution=first["execution"])
    retry = recovery.interrupted(running, running)
    assert retry and retry["recovery"]
    retry.update(attempt=replacement["attempt"], execution=replacement["execution"])
    results.accept(retry, json.dumps(accepted["result"]))
    assert saved["status"] == retry["status"] == "waiting"
    assert saved["blocker"] == retry["blocker"] == dict(blocker, discussion="private")
    assert intake.initial_validation(retry, run, False, pin, "rev", "private", plan) is None
    assert report["eligible_again"] is False


def test_only_current_verified_draft_queues_review(tmp_path: Path) -> None:
    checkout, _ = package(tmp_path)
    identity = dict(stage="draft", run="run", revision="revision", execution="current")
    implementation = dict(
        key="DEV-1",
        destination="team/app",
        base="main",
        branch="change",
        push_remote="origin",
        push_target="team/app",
    )
    verification = dict(tested="a" * 40, checks={"lint": "passed"})
    draft = dict(
        identity,
        status="running",
        targets=["team/app"],
        implementation=implementation,
        verification=verification,
        history=[],
    )
    evidence = dict(
        implementation,
        **verification,
        pr="https://github.com/team/app/pull/1",
        head="a" * 40,
        draft_verified=True,
        disclosure_verified=True,
        jira_link_verified=True,
    )
    result = dict(identity, outcome="complete", evidence=evidence)
    for reply in (
        dict(result, execution="previous"),
        dict(result, evidence=dict(evidence, head="b" * 40)),
        dict(
            result,
            evidence=dict(
                evidence, destination="team/other", pr="https://github.com/team/other/pull/1"
            ),
        ),
    ):
        with pytest.raises(ValueError) as failure:
            results.accept(draft, json.dumps(reply))
        assert replay(checkout, dict(draft=draft, reply=reply)) == dict(
            error=str(failure.value), record=draft
        )
        assert draft["stage"] == "draft" and not draft["history"]
    saved = replay(checkout, dict(draft=draft, reply=result))
    results.accept(draft, json.dumps(result))
    assert draft["stage"] == saved["stage"] == "review"
    assert draft["status"] == saved["status"] == "queued"
    assert draft["draft"] == saved["draft"] == evidence
    assert len(saved["history"]) == 1
