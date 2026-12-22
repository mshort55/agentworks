"""Run a real Codex CLI with fixed responses in a disposable local environment."""

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tests.agentworks.acceptance.loopback import Reply, Request, enable_loopback, provider
from tools import ROOT
from tools.local import Environment


def isolate() -> None:
    uid, gid = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    Path("/proc/self/setgroups").write_text("deny")
    Path("/proc/self/uid_map").write_text(f"{uid} {uid} 1")
    Path("/proc/self/gid_map").write_text(f"{gid} {gid} 1")
    enable_loopback()


def revision(local: Environment) -> str:
    plan = local.source / "plan.md"
    if plan.is_symlink() or not plan.is_file() or plan.stat().st_nlink != 1:
        raise ValueError("Expected a local plan file")
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], env=local.env, cwd=local.source, timeout=5
    )
    return hashlib.sha256(local.candidate.name.encode() + head + plan.read_bytes()).hexdigest()


def resume(
    local: Environment, session: str, revision: str, args: argparse.Namespace
) -> tuple[Path, str]:
    pending = local.root / f"{session}.json"
    saved = json.loads(pending.read_text())
    if (
        saved["session"] != session
        or saved["revision"] != revision
        or (
            args.operation == "approve"
            and (args.revision != revision or args.nonce != saved["nonce"])
        )
    ):
        raise ValueError("Stale or mismatched decision")
    home = Path(saved["home"])
    if home.parent.parent != local.root or home.name != "home" or home.resolve() != home:
        raise ValueError("Invalid session home")
    sessions = home / ".codex/sessions"
    [rollout] = sessions.rglob(f"*-{session}.jsonl")
    with rollout.open() as stream:
        metadata = json.loads(stream.readline())["payload"]
    if metadata["id"] != session or metadata["cwd"] != str(local.source):
        raise ValueError("Mismatched Codex rollout")
    # Consume once before dispatch, including on lost replies or interruption.
    pending.unlink()
    return home, saved["name"]


def stop(process: subprocess.Popen[bytes], status: str) -> dict[str, Any]:
    children = Path(f"/proc/{process.pid}/task/{process.pid}/children")
    termination = "uncertain"
    try:
        [pid] = children.read_text().split()
        fd = os.pidfd_open(int(pid))
        try:
            if children.read_text().split() == [pid]:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
                process.wait(timeout=2)
                termination = "verified"
        finally:
            os.close(fd)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        # Losing the wrapper's child identity prevents a positive verdict.
        process.kill()
        process.wait(timeout=2)
    return dict(
        status=status,
        exit_code=process.returncode,
        termination=termination,
    )


HOLD = "set -Ce; exec 9>active; flock -n 9; echo running >&9; exec sleep 120"


def script(args: argparse.Namespace, current: str, name: str, helper: Path) -> tuple[str, str]:
    prompt = "Inspect plan.md for a scripted rehearsal."
    tool = "cat plan.md"
    if args.operation == "approve":
        prompt = f"Scripted approval {args.nonce} for {current}. Append the rehearsal marker."
        tool = "printf '%s\\n' 'Scripted rehearsal only.' >> plan.md"
    elif args.operation == "resume":
        prompt = f"${name} What planning advice is available?"
        facts = json.dumps(
            dict(intent="plan", skills=["grill-with-docs", "grilling", "domain-modeling"])
        )
        path = shlex.quote(str(helper))
        tool = f"sha256sum {path} && echo {shlex.quote(facts)} | python3 -IB {path}"
    elif args.hold:
        prompt = "Hold the synthetic tool open until interrupted."
        tool = HOLD
    return prompt, tool


def inspect_input(
    body: Request, prompt: str, home: Path, skill: Path
) -> tuple[dict[str, str], list[str]]:
    def messages(role: str) -> list[str]:
        return [
            part["text"]
            for item in body["input"]
            if item["type"] == "message" and item.get("role") == role
            for part in item["content"]
        ]

    advertised = re.findall(
        r"^- ([\w:-]+): \(file: .+?/SKILL.md\)", "\n".join(messages("developer")), re.M
    )
    names = {item.split(":")[-1]: item for item in advertised}

    # Resume includes earlier prompts and injections. Only credit the current turn.
    users = list(reversed(messages("user")))
    if prompt not in users:
        raise ValueError("Wrong input")
    path = home / ".codex/skills/ask-agentworks/SKILL.md"
    injected = [
        "ask-agentworks"
        for message in users[: users.index(prompt)]
        if message.startswith("<skill>")
        and f"<path>{path}</path>" in message
        and (skill / "SKILL.md").read_text().strip() in message
    ]
    return names, injected


@dataclass(frozen=True)
class Setting:
    model: str = "gpt-5.5"
    effort: str = "medium"


@dataclass(frozen=True)
class ScriptedTurn:
    prompt: str
    tool: str
    response: str
    setting: Setting | None = None


def exercise(
    local: Environment,
    evidence: Path,
    args: argparse.Namespace,
    result: dict[str, Any],
    turn: ScriptedTurn | None = None,
) -> None:
    deadline = time.monotonic() + args.timeout
    codex = shutil.which("codex")
    if not codex:
        raise ValueError("Install Codex to run the scripted session")
    codex = str(Path(codex).resolve())
    current = revision(local)
    session = str(args.session) if args.session else None
    approve = args.operation == "approve"
    advice = args.operation == "resume"
    nonce = uuid.uuid4().hex
    if session:
        home, name = resume(local, session, current, args)
    else:
        home = evidence / "home"
        (home / ".codex").mkdir(parents=True)
        (home / "tmp").mkdir()
        shutil.copytree(local.candidate / "skills", home / ".codex/skills")
        name = ""
    env = local.env | {
        "HOME": str(home),
        "CODEX_HOME": str(home / ".codex"),
        "TMPDIR": str(home / "tmp"),
    }
    version = subprocess.check_output(
        [codex, "--version"], cwd=local.source, env=env, text=True, timeout=5
    ).strip()
    result.update(
        client=version,
        interfaces=[name for _, name in socket.if_nameindex()],
        revision=current,
        approval="scripted" if approve else None,
    )
    skill = local.candidate / "skills/ask-agentworks"
    helper = skill / "recommend.py"
    prompt, tool = script(args, current, name, helper)
    if turn:
        prompt, tool = turn.prompt, turn.tool
    if turn and turn.setting:
        result.update(
            requested=asdict(turn.setting),
            observed_requests=[],
            observed_model=None,
            observed_effort=None,
            prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
        )
    names: dict[str, str] = {}
    activity: list[tuple[int, str]] = []

    def respond(body: Request) -> Reply:
        [child] = Path(f"/proc/{process.pid}/task/{process.pid}/children").read_text().split()
        executable = os.readlink(f"/proc/{child}/exe")
        if executable != codex:
            raise ValueError("Unexpected client")
        activity.append((int(child), executable))
        if session and body.get("client_metadata", {}).get("thread_id") != session:
            raise ValueError("Unexpected resumed session")

        if turn and turn.setting:
            result["observed_requests"].append(
                dict(model=body.get("model"), effort=body.get("reasoning", {}).get("effort"))
            )
        if len(activity) == 1:
            available, injected = inspect_input(body, prompt, home, skill)
            names.update(available)
            result.update(
                pid=int(child),
                executable=executable,
                available_skills=sorted(available),
                observed_skill_use=injected,
            )
            if advice and injected != ["ask-agentworks"]:
                raise ValueError("Expected current skill injection")
            if revision(local) != current:
                raise ValueError("Changed plan")
            return "command", tool
        if args.hold:
            output = next(item["output"] for item in reversed(body["input"]) if "output" in item)
            running = re.search(r"Process running with session ID (\d+)", output)
            if not running:
                raise ValueError("The hold tool stopped")
            return "poll", int(running[1])
        if turn:
            return "message", turn.response if approve else f"{turn.response} Decision {nonce}"
        if approve:
            return "message", "Scripted response. Rehearsal complete."
        return (
            "message",
            f"Scripted response. Append a rehearsal marker to plan.md? Decision {nonce}",
        )

    argv = [
        codex,
        "exec",
        "-c",
        "analytics.enabled=false",
        "-c",
        "feedback.enabled=false",
        "--json",
        "--sandbox",
        "workspace-write",
    ]
    if turn and turn.setting:
        argv.extend(
            [
                "-c",
                f'model="{turn.setting.model}"',
                "-c",
                f'model_reasoning_effort="{turn.setting.effort}"',
            ]
        )
    if session:
        argv.extend(["resume", session])
    argv.append(prompt)
    events = evidence / "events.jsonl"
    result.update(status="failed")
    with (
        provider(argv, respond) as command,
        events.open("x") as out,
        (evidence / "stderr").open("x") as err,
    ):
        # unshare waits for the namespace init process (Codex). Linux kills all
        # remaining children, even detached ones, before this wait completes.
        process = subprocess.Popen(
            ["unshare", "-Urpf", "--kill-child", "--mount-proc", *command],
            env=env,
            cwd=local.source,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            code = process.wait(timeout=max(0, deadline - time.monotonic()))
            result.update(exit_code=code, termination="verified")
        except KeyboardInterrupt:
            result.update(stop(process, "cancelled"))
            return
        except subprocess.TimeoutExpired:
            result.update(stop(process, "timeout"))
            return
        finally:
            if process.poll() is None:
                process.kill()
    records = [json.loads(line) for line in events.read_text().splitlines()]
    if (
        code
        or not records
        or records[-1]["type"] != "turn.completed"
        or len(activity) != 2
        or activity[0] != activity[1]
    ):
        raise ValueError("Incomplete scripted session")
    observed = str(uuid.UUID(records[0]["thread_id"]))
    if session and observed != session:
        raise ValueError("Wrong session")
    [execution] = [
        entry["item"]
        for entry in records
        if entry["type"] == "item.completed" and entry["item"]["type"] == "command_execution"
    ]
    if execution["exit_code"] != 0:
        raise ValueError("Scripted command failed")

    digest = hashlib.sha256(helper.read_bytes()).hexdigest() if advice else None
    if digest and digest not in execution["aggregated_output"]:
        raise ValueError("Missing loaded code")
    if not approve:
        if revision(local) != current:
            raise ValueError("Changed plan")
        pending = dict(
            session=observed,
            home=str(home),
            revision=current,
            nonce=nonce,
            name=names["ask-agentworks"],
        )
        with (local.root / f"{observed}.json").open("x") as state:
            json.dump(pending, state)
    result.update(
        status="completed",
        nonce=None if approve else nonce,
        entrypoint_sha256=digest,
        session=observed,
    )


def supervise(
    local: Environment, evidence: Path, args: argparse.Namespace, result: dict[str, Any]
) -> None:
    # Fork before the loopback provider starts any threads. The supervisor
    # inherits the lease and enforces the deadline even if the terminal dies.
    report = evidence / "result.json"
    supervisor = os.fork()
    if not supervisor:
        try:
            os.setsid()
            with open(os.devnull, "r+b") as detached:
                for fd in (0, 1, 2):
                    os.dup2(detached.fileno(), fd)
            try:
                exercise(local, evidence, args, result)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                result["error"] = str(exc)
            report.write_text(json.dumps(result))
        except BaseException:
            os._exit(1)
        os._exit(0)

    while True:
        try:
            _, status = os.waitpid(supervisor, 0)
            break
        except KeyboardInterrupt:
            os.kill(supervisor, signal.SIGINT)
    if status:
        result.update(status="failed", termination="uncertain", error="Lost Codex supervisor")
    else:
        result.update(json.loads(report.read_text()))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Run agentworks local start first. Linux requires unshare and a local Codex CLI. Scripted approvals only exercise a local plan edit. No inference, human consent or publication is tested. Each turn has a real-time deadline. Ctrl+C cancels a running turn.",
    )
    operations = parser.add_subparsers(dest="operation", required=True)
    start = operations.add_parser("start", help="Inspect plan.md and request a scripted approval.")
    start.add_argument(
        "--hold",
        action="store_true",
        help="Create and lock source/active until interruption. Requires an unused path.",
    )
    resumed = operations.add_parser(
        "resume", help="Invoke ask-agentworks in a saved session and replace the pending decision."
    )
    resumed.add_argument("session", type=uuid.UUID)
    approval = operations.add_parser(
        "approve", help="Use the latest nonce and revision to append a scripted marker to plan.md."
    )
    approval.add_argument("session", type=uuid.UUID)
    approval.add_argument("--nonce", required=True)
    approval.add_argument("--revision", required=True)
    for command in (start, resumed, approval):
        command.add_argument("--timeout", type=float, default=20)
    parser.set_defaults(session=None, hold=False)
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("Use a positive finite deadline")
    local = Environment(ROOT)
    result: dict[str, Any] = dict(status="rejected", mode="scripted", operation=args.operation)
    try:
        with local.locked():
            local.require_ready()
            isolate()
            evidence = Path(tempfile.mkdtemp(dir=local.root, prefix="codex-"))
            result["evidence"] = str(evidence)
            supervise(local, evidence, args, result)
    except (ValueError, OSError) as exc:
        result.update(status="failed", error=str(exc))
    print(json.dumps(result))
    if result["status"] != "completed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
