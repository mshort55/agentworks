"""Reduced local development environment. Only trusted checkout code runs here."""

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tools import ROOT
from tools.inputs import inputs


class Environment:
    def __init__(self, worktree: Path, *, inherited_lease: int = -1) -> None:
        self._fd = inherited_lease
        self.scripted: dict[str, str] | None = None
        self.worktree = worktree.resolve()
        self.root = self.worktree / ".build/local"
        self.home = self.root / "home"
        scope = hashlib.sha256(os.fsencode(self.worktree)).hexdigest()[:12]
        self.identity = f"developer-{scope}@example.invalid"
        self._owner = self.root.parent / ".local-owner"
        self.source = self.root / "source"
        self.remote = self.root / "origin.git"
        self.database = self.root / "runs.sqlite3"
        self._record = self.root / "history.json"

    @contextmanager
    def locked(self, *, shared: bool = False) -> Generator[None]:
        """Serialize local changes. Foreground probes keep the lease if a client dies."""
        build = self.root.parent
        build.mkdir(exist_ok=True, mode=0o700)
        fd = os.open(build, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            deadline = time.monotonic() + 0.25
            while True:
                try:
                    fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if shared or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            parent = os.fstat(fd)
            if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
                raise ValueError("Use an owned .build directory without shared write access")
            if self.root.is_symlink() or self._owner.is_symlink():
                raise ValueError("Refusing redirected local state")
            if self.root.exists():
                info = self.root.stat()
                if info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError("Use a private local environment")
                if not self._owner.is_file() or self._owner.read_text() != self._ownership(
                    self.root
                ):
                    raise ValueError("Refusing to modify an unowned local environment")
            elif self._owner.exists():
                # A previous remove may have finished deleting the tree before it died.
                match json.loads(self._owner.read_text()):
                    case [str(owner), int(), int()] if owner == str(self.worktree):
                        pass
                    case _:
                        raise ValueError("Unexpected local ownership marker")
            self._fd = fd
            yield
        finally:
            os.close(fd)

    @property
    def lease(self) -> int:
        return self._fd

    @property
    def paused(self) -> Path:
        return self.root / "paused"

    @property
    def env(self) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "CODEX_HOME": str(self.home / ".codex"),
            "PATH": os.defpath,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_TERMINAL_PROMPT": "0",
        }

    def _seed(self) -> None:
        self.home.mkdir(mode=0o700)
        self.source.mkdir(mode=0o700)
        (self.home / ".gitconfig").write_text(
            f"[user]\n\tname = Local Developer\n\temail = {self.identity}\n"
        )
        (self.source / "plan.md").write_text("Deliver a local change for review.\n")
        ticket = dict(
            id="change",
            type="Task",
            title="Local change",
            outcome="Deliver the approved plan",
            target="local/source",
            pr="Local change for review",
            base="main",
            push_target="local/source",
            required_checks=[],
            depends_on=[],
        )
        (self.source / "tickets.json").write_text(json.dumps([ticket], indent=2))
        for command in (
            ["init", "-b", "main", "--template="],
            ["add", "plan.md"],
            ["commit", "-m", "Seed local source"],
            ["clone", "--bare", "--no-local", ".", str(self.remote)],
            ["remote", "add", "origin", str(self.remote)],
        ):
            subprocess.run(
                ["git", *command],
                env=self.env
                | {
                    "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
                    "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
                },
                cwd=self.source,
                check=True,
                capture_output=True,
                timeout=5,
                pass_fds=(self._fd,),
            )

    def _probe(
        self,
        candidate: Path,
        command: str,
        args: list[str],
        data: str,
        processes: list[dict[str, object]],
        *,
        decline: bool = False,
    ) -> str:
        child = subprocess.Popen(
            [sys.executable, "-ISB", candidate / "tools/local_probe.py", *args],
            start_new_session=True,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=(self._fd,),
            cwd=self.source,
            env=self.env,
        )
        try:
            output, diagnostics = child.communicate(data, timeout=6)
        except subprocess.TimeoutExpired as exc:
            # Do not kill the witness or release its lease on a timeout.
            raise BlockingIOError("Waiting for local probe descendants") from exc
        error, _, pid = diagnostics.strip().rpartition("\n")
        if not pid.isdecimal():
            raise ValueError("Cannot verify local probe termination")
        processes.append(
            dict(
                command=command,
                pid=int(pid),
                supervisor=child.pid,
                exited=True,
                exit_code=child.returncode,
                entrypoint_sha256=hashlib.sha256(Path(args[0]).read_bytes()).hexdigest(),
                python=sys.version.split()[0],
            )
        )
        if (
            not output.strip()
            or child.returncode != int(decline)
            or (decline and error.strip() != "agentworks: Submission cancelled")
        ):
            raise ValueError(f"Failed local readiness check for {command}")
        return output.strip()

    def _history(self) -> list[dict[str, Any]]:
        if self._record.exists():
            return json.loads(self._record.read_bytes())
        return []

    @property
    def candidate(self) -> Path:
        history = self._history()
        if not history:
            raise ValueError("Run agentworks local start first")
        path = Path(history[-1]["candidate"])
        if path.parent != self.root / "candidates" or path.resolve() != path:
            raise ValueError("Refusing redirected candidate")
        return path

    def _git_blocker(self) -> str | None:
        def read(directory: Path, *args: str) -> str:
            return subprocess.check_output(
                ["git", "--git-dir", directory, *args],
                env=self.env,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
                pass_fds=(self._fd,),
            ).strip()

        source = self.source / ".git"
        config = self.home / ".gitconfig"
        try:
            if source.is_symlink() or config.is_symlink():
                return "Redirected Git inputs. Inspect before reset."
            if not config.is_file() or not read(source, "var", "GIT_AUTHOR_IDENT").startswith(
                f"Local Developer <{self.identity}> "
            ):
                return "Missing synthetic identity. Inspect before reset."
            if read(source, "remote", "get-url", "origin") != str(self.remote):
                return "Unexpected Git origin. Inspect before reset."
            for directory in (source, self.remote):
                read(directory, "rev-parse", "--verify", "HEAD^{commit}")
        except (OSError, subprocess.SubprocessError):
            return "Unavailable local Git inputs. Inspect before reset."
        return None

    def status(self) -> dict[str, Any]:
        return self._operate("status")

    def require_ready(self) -> dict[str, Any]:
        """Under locked(), check the active candidate before starting local work."""
        result = self.status()
        if not result["ready"]:
            raise ValueError(result.get("blocker", "Run agentworks local start first"))
        return result

    def _experiment(self, operation: str) -> dict[str, Any]:
        experiment = uuid.uuid4().hex
        candidate = self.root / "candidates" / experiment
        loaded = snapshot(self.worktree, candidate)
        available = sorted(p.parent.name for p in (candidate / "skills").glob("*/SKILL.md"))
        processes: list[dict[str, object]] = []
        self._probe(
            candidate,
            "agentworks submit (declined)",
            [
                str(candidate / "bin/agentworks"),
                "submit",
                "--plan",
                "plan.md",
                "--file",
                "plan.md",
                "--target",
                "local/source",
            ],
            "n\n",
            processes,
            decline=True,
        )
        advice = self._probe(
            candidate,
            "ask-agentworks/recommend.py",
            [
                str(candidate / "skills/ask-agentworks/recommend.py"),
            ],
            json.dumps(dict(intent="plan", skills=available)),
            processes,
        )
        for process in processes:
            process.update(loaded)
        return dict(
            operation=operation,
            identity=self.identity,
            limits="Reset cannot undo external effects or model charges.",
            experiment=experiment,
            snapshot=loaded,
            ready=True,
            mode="reduced",
            advice=advice,
            home=str(self.home),
            source=str(self.source),
            remote=str(self.remote),
            candidate=str(candidate),
            processes=processes,
            available_skills=available,
            observed_skill_use=[],
            substitutions={
                "identity": "synthetic",
                "worker": "synthetic validation and implementation",
                "origin": "local bare Git repository",
            },
            unavailable=["Docker", "OpenShell", "GitHub", "Jira", "Codex", "Actions"],
        )

    def _ownership(self, directory: Path) -> str:
        info = directory.stat()
        return json.dumps([str(self.worktree), info.st_dev, info.st_ino])

    def run(self, operation: str) -> dict[str, Any]:
        automation = str(ROOT / "automation")
        if sys.path[0] != automation:
            sys.path.insert(0, automation)
        from tools import local_daemon

        with self.locked(shared=operation in ("status", "logs")):
            if operation in ("stop", "refresh", "reset", "remove"):
                local_daemon.stop(self)
                from tools.local_retirement import require_retirement

                require_retirement(self.root / "sandboxes", self.database)
            result = self._operate(operation)
            if operation in ("status", "start", "stop"):
                from tools.local_openshell import activity

                observed, unresolved = activity(self)
                if unresolved:
                    result["unresolved_sandboxes"] = unresolved
                if observed:
                    result["openshell"] = observed
                    result["unavailable"] = [
                        name
                        for name in result["unavailable"]
                        if name not in ("Docker", "OpenShell")
                    ]
                    result["substitutions"]["worker"] = (
                        "OpenShell activity recorded alongside the reduced worker. "
                        "Live gateway readiness has not been probed."
                    )
            if operation in ("start", "refresh") and result["ready"] and self.database.exists():
                local_daemon.start(self)
            return result

    def _operate(self, operation: str) -> dict[str, Any]:
        if operation in {"reset", "remove"}:
            if self.root.exists():
                shutil.rmtree(self.root)
            self._owner.unlink(missing_ok=True)
            if operation == "remove":
                return {"removed": True}
        paths = (
            self.home,
            self.source,
            self.remote,
            self.database,
            self._record,
            self.root / "candidates",
        )
        if any(path.is_symlink() for path in paths):
            raise ValueError("Refusing redirected local state")
        history = self._history()
        if operation == "logs":
            return {"history": history}
        if not history:
            if operation not in {"start", "reset"}:
                raise ValueError("Run agentworks local start first")
            if self.root.exists() or self._owner.exists():
                raise ValueError("Incomplete environment. Inspect before agentworks local remove.")
            # Publish ownership first. A crash before either rename leaves
            # no unmarked environment and no disposable inputs to recover.
            stage = Path(tempfile.mkdtemp(dir=self.root.parent, prefix=".local-init-"))
            marker = stage / "owner"
            marker.write_text(self._ownership(stage))
            marker.rename(self._owner)
            stage.rename(self.root)
            self._seed()
        previous = history[-1] if history else None
        if not previous or operation == "refresh":
            history.append(self._experiment(operation))
        elif operation == "stop" and previous["ready"]:
            history.append(
                previous | dict(operation=operation, ready=False, termination="verified")
            )
        elif operation == "start" and not previous["ready"]:
            new = previous | dict(operation=operation, ready=True)
            new.pop("termination")
            history.append(new)
        if previous is not history[-1]:
            pending = self._record.with_suffix(".tmp")
            pending.unlink(missing_ok=True)
            with pending.open("x") as file:
                json.dump(history, file)
            pending.replace(self._record)
        result = history[-1]
        current = snapshot(self.worktree)
        loaded = result["snapshot"]
        if result["ready"]:
            if current["code"] != loaded["code"] or snapshot(self.candidate) != loaded:
                result.update(
                    ready=False, blocker="Candidate changed. Run agentworks local refresh."
                )
            elif blocker := self._git_blocker():
                result.update(ready=False, blocker=blocker)
        result["stale"] = [key for key, digest in current.items() if loaded[key] != digest]
        return result


def snapshot(root: Path, destination: Path | None = None) -> dict[str, str]:
    code = hashlib.sha256()
    skills = hashlib.sha256()
    for item in inputs(
        root, "bin", "automation", "skills", "tools", "tests/agentworks/acceptance/loopback.py"
    ):
        digest = skills if item.path.parts[0] == "skills" else code
        digest.update(item.identity())
        if destination:
            target = destination / item.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(item.data)
            target.chmod(0o700 if item.executable else 0o600)
    return {"code": code.hexdigest(), "skills": skills.hexdigest()}


def display(result: dict[str, Any]) -> None:
    if "history" in result:
        for event in result["history"]:
            display(event)
        return
    if "error" in result or "removed" in result:
        print(result.get("error", "Removed local environment."))
        if "termination" in result:
            print(f"Termination {result['termination']}")
        return
    state = "ready" if result["ready"] else "unavailable"
    print(f"{result['operation']} · {result['mode']} · {state} · experiment {result['experiment']}")
    if result.get("stale"):
        print(f"stale {', '.join(result['stale'])}. Run agentworks local refresh to use edits.")
    if "termination" in result:
        print(f"Termination {result['termination']}")
    if "blocker" in result:
        print(result["blocker"])
    for field in ("candidate", "home", "source", "remote", "identity"):
        print(f"{field}  {result[field]}")
    for proc in result["processes"]:
        print(f"PID {proc['pid']}  {proc['command']} exited {proc['exit_code']}")
        print(f"  Python {proc['python']} entry point {proc['entrypoint_sha256']}")
        print(f"  code {proc['code']}  skills {proc['skills']}")
    print("Available skills  " + ", ".join(result["available_skills"]))
    print("Observed skill use  " + (", ".join(result["observed_skill_use"]) or "none"))
    print("Substitutions  " + ", ".join(result["substitutions"].values()))
    for run, activity in result.get("openshell", {}).items():
        print(f"OpenShell {run}  observed {activity['observed']} sandboxes")
        print(
            "  Pending retirement among observed sandboxes  "
            + (", ".join(activity["pending_retirement"]) or "none")
        )
        if error := activity.get("selection_error"):
            print("  " + error)
        print("  " + ", ".join(activity["substitutions"]))
    if unresolved := result.get("unresolved_sandboxes"):
        print("OpenShell retirement uncertain for local reservations  " + ", ".join(unresolved))
    print("Unavailable  " + ", ".join(result["unavailable"]))
    print(result["advice"])
    print(result["limits"])


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="agentworks local",
        description="Start a reduced development environment for this trusted worktree.",
        epilog="Start previews a local submission and declines it. Refresh stages edits as a "
        "new experiment. Stop preserves state. Reset replaces all disposable data. Remove "
        "destroys it. Pause suspends automatic checks. Resume restarts them. Progress "
        "checks saved runs once, even when paused. These controls do not manage external "
        "effects or model charges.",
    )
    parser.add_argument("--json", action="store_true")
    commands = parser.add_subparsers(dest="operation", required=True)
    lifecycle = ("start", "status", "logs", "refresh", "reset", "stop", "remove")
    for name in (
        *lifecycle,
        "preview",
        "submit",
        "inspect",
        "retry",
        "merge",
        "progress",
        "pause",
        "resume",
    ):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if name == "progress":
            command.add_argument(
                "--scripted",
                metavar="RUN",
                help="Exercise the approved delivery.json with scripted Codex, gh and Jira MCP. Reduced Linux workers only.",
            )
            command.add_argument(
                "--jira-python",
                type=Path,
                help="Trusted dedicated Jira MCP interpreter for this invocation",
            )
        if name == "merge":
            command.add_argument("run")
            command.add_argument(
                "ticket", help="Simulate a developer merge in disposable local/source"
            )
        if name in ("inspect", "retry"):
            command.add_argument("run")
        if name == "retry":
            command.add_argument(
                "--approve",
                required=True,
                metavar="FAILED_EXECUTION",
                help="Authorize Retry of this failed validation execution",
            )
        if name == "submit":
            command.add_argument("--approve", metavar="DIGEST", help="Digest from local preview")
            disconnect = command.add_mutually_exclusive_group()
            disconnect.add_argument(
                "--disconnect-after-dispatch",
                action="store_true",
                help="Drop the reply after validation dispatch",
            )
            disconnect.add_argument(
                "--disconnect", action="store_true", help="Drop the reply after saving"
            )
        if name in ("preview", "submit"):
            command.add_argument(
                "--worker",
                default="reduced",
                help="Bind this run to reduced (default) or openshell (requires private openshell.json and the reviewed delivery.json fixture)",
            )
            command.add_argument("--plan", default="plan.md")
            command.add_argument("--tickets", default="tickets.json")
            command.add_argument("--file", action="append", default=[])
            command.add_argument("--target", action="append")
    args = parser.parse_args(argv)
    environment = Environment(ROOT)
    try:
        if args.operation in lifecycle:
            result = environment.run(args.operation)
        else:
            scripted = args.operation == "progress" and (args.scripted or args.jira_python)
            with environment.locked(shared=not scripted):
                if args.operation == "inspect":
                    environment.status()
                    root = environment.worktree
                else:
                    environment.require_ready()
                    root = environment.candidate
                sys.path.insert(0, str(root / "automation"))
                from tools import local_run

                if args.operation == "pause":
                    environment.paused.mkdir(exist_ok=True)
                    result = {"automatic": False}
                elif args.operation == "resume":
                    from tools import local_daemon

                    if environment.paused.exists():
                        environment.paused.rmdir()
                    local_daemon.start(environment)
                    result = {"automatic": True}
                elif args.operation == "progress":
                    from tools import local_progress

                    if scripted:
                        from tools.local_delivery import configure, report

                        configure(environment, args.scripted, args.jira_python)
                        result = local_progress.progress(environment)
                        result.update(report(environment, args.scripted))
                    else:
                        result = local_progress.progress(environment)
                else:
                    result = local_run.command(environment, args)
    except BlockingIOError:
        result = {
            "error": "Local environment is busy. Check again before cleanup.",
            "termination": "uncertain",
        }
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        result = {"error": str(exc)}
    if args.json or args.operation not in lifecycle:
        print(json.dumps(result, indent=None if args.json else 2))
    else:
        display(result)
    if "error" in result:
        raise SystemExit(1)
