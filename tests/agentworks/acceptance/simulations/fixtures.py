"""Adapt individual regression scenarios, keeping observations before teardown."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import time
import traceback
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ..records import ROOT, now, read, read_object
from ..staging import install

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager
    from unittest import TestCase

    from agentworks.contracts import JsonObject
    from test_parallel import Parallel

    from ..records import Check, Shared

    class Fixture(TestCase):
        """Methods intercepted across dynamically selected test classes."""

        home: Path
        root: Path
        checkout: Path
        env: dict[str, str]
        fork: Path
        preview: JsonObject
        record: JsonObject
        reply: object
        dispatches: list[JsonObject]

        def git(self, *args: str, cwd: Path) -> str: ...
        def cli(self, *args: object, **kwargs: object) -> object: ...
        def run_setup(self, *args: object, **kwargs: object) -> object: ...
        def invoke_skill(self, *args: object, **kwargs: object) -> object: ...
        def updated(self, *args: object, **kwargs: object) -> object: ...
        def setup(self, *args: object, **kwargs: object) -> object: ...
        def call(self, *args: object, **kwargs: object) -> object: ...
        def invoke(
            self, skill: Path, name: str, request: str, commands: list[str], **kwargs: object
        ) -> list[str]: ...


def history(path: Path) -> list[list[str]]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def lines(path: Path) -> list[JsonObject]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def openshell(args: list[str]) -> list[object]:
    """Retain the scoped action and public resource names, never payloads or programs."""
    gateway = workspace = None
    if args[0] == "--gateway":
        gateway, args = args[1], args[2:]
    if args[0] == "--workspace":
        workspace, args = args[1], args[2:]
    n = 3 if args[:2] in (["sandbox", "provider"], ["workspace", "member"]) else 2
    verb = " ".join(args[:n]) if args[0] not in ("whoami", "--version") else args[0]
    record: list[object] = ["openshell", verb, gateway, workspace]
    if verb == "sandbox create":
        record.extend(
            [
                args[args.index("--name") + 1],
                "--no-auto-providers" in args,
                sorted(args[i + 1] for i, arg in enumerate(args) if arg == "--provider"),
            ]
        )
    elif verb == "provider create":
        record.append(args[args.index("--name") + 1])
    elif verb in ("sandbox upload", "sandbox download"):
        record.append(args[-1 if verb == "sandbox upload" else -2])
    elif verb == "policy get":
        record.append(args[3])
    elif verb == "sandbox exec":
        record.append(args[args.index("--") + 1])
    return record


def services(home: Path, offset: int = 0) -> list[list[object]]:
    # Keep ordered service verbs and resource paths. Drop payloads, provider
    # credentials, model instructions and client environments.
    result: list[list[object]] = []
    for request in history(home / "history")[offset:]:
        if request[:2] == ["gh", "api"]:
            method = request[request.index("-X") + 1] if "-X" in request else "GET"
            result.append([method, request[2].split("?")[0]])
        elif request[0] == "openshell":
            result.append(openshell(request[1:]))
        else:
            result.append([*request[:2]])
    return result


def snapshot(home: Path) -> JsonObject:
    saved: JsonObject = {}
    for pattern in (
        "jira.json",
        "ENG-*.json",
        "UI-*.json",
        "draft*.json",
        "pulls.json",
        "comments.json",
        "issues.json",
        "checkout/runs/*.json",
        "checkout/validations/*.json",
    ):
        for path in home.glob(pattern):
            saved[str(path.relative_to(home))] = read(path)
    return saved


def worker_versions(home: Path) -> Iterator[JsonObject]:
    for worker in lines(home / "workers"):
        files = worker.pop("files")
        worker["files_sha256"] = sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        yield worker


def sandbox_state(home: Path) -> JsonObject:
    return dict(
        retained=sorted(p.parent.name for p in home.glob("aw-*/product")),
        writers=sorted(
            p.parent.name
            for p in home.glob("aw-*/providers")
            if {"github-write", "jira-write"} & set(cast(list[str], read(p)))
        ),
    )


def archive(case: Fixture | Parallel) -> JsonObject:
    if hasattr(case, "record"):
        return dict(record=cast("Fixture", case).record, reply=cast("Fixture", case).reply)
    home = getattr(case, "home", None) or case.root
    events = lines(home / "events.jsonl")
    observations: JsonObject = dict(
        saved=snapshot(home),
        events=events,
        operations=services(home),
        counts=Counter(e["operation"] for e in events),
        workers=list(worker_versions(home)),
        schedule=(home / "schedule").read_text() if (home / "schedule").exists() else None,
    )
    if hasattr(case, "dispatches"):
        observations["dispatches"] = cast("Fixture", case).dispatches
    if (home / "private-markers").exists():
        markers = cast(list[str], read(home / "private-markers"))
        locations: dict[str, int] = {}
        observations["scan"] = dict(markers=len(markers), locations=locations)
        (selection,) = [
            read_object(p)["selection"]
            for p in case.checkout.glob("requests/*.json")
            if read_object(p)["operation"] == "submit"
        ]
        observations["scan"]["matches"] = all(
            base64.b64decode(selection["files"][name], validate=True) == (home / name).read_bytes()
            for name in ("plan.md", "spec.md")
        )
        for file in [
            *case.checkout.rglob("*"),
            *(
                home / x
                for x in (
                    "draft.json",
                    "jira.json",
                    "issues.json",
                    "history",
                    "events.jsonl",
                    "workers",
                )
            ),
        ]:
            if file.is_file():
                locations[str(file.relative_to(home))] = sum(
                    marker.encode() in file.read_bytes() for marker in markers
                )
    observations.update(sandbox_state(home))
    if (home / "registry").is_file():
        observations["digests"] = list(read_object(home / "registry").values())
    observations["pins"] = [read(p) for p in home.glob("checkout/workers/*/*.json")]
    observations["claims"] = [
        str(p.relative_to(home)) for p in home.glob("checkout/writers/**/*.json")
    ]
    snapshots: list[JsonObject] = []
    observations["snapshots"] = snapshots
    for path in home.glob("checkout/requests/*.json"):
        record = read_object(path)
        if "selection" in record:
            selection = record["selection"]
            snapshots.append(
                dict(
                    operation=record["operation"],
                    plans=selection["plans"],
                    files={
                        k: sha256(base64.b64decode(v, validate=True)).hexdigest()
                        for k, v in selection["files"].items()
                    },
                )
            )
    return observations


def setup_state(home: Path) -> JsonObject:
    def digest(path: Path) -> str | None:
        if path.is_file():
            return sha256(path.read_bytes()).hexdigest()

    def count(path: Path) -> int:
        return len(path.read_text().splitlines()) if path.exists() else 0

    baseline = home / ".config/agentworks/installation-11.json"
    active = home / "config/openshell/active_gateway"
    jobs = home / "worker-jobs"
    registrations = jobs.read_text().splitlines() if jobs.exists() else []
    return dict(
        baseline=baseline.stat().st_mtime_ns if baseline.exists() else None,
        active=active.read_text() if active.exists() else None,
        cli=digest(home / ".local/share/agentworks/bin/openshell"),
        artifact=digest(home / "artifact"),
        executed=(home / "executed").exists(),
        created=count(home / "created"),
        removed=count(home / "removed"),
        builds=count(home / "builds"),
        notes=digest(home / "checkout/notes.md"),
        managed=digest(home / "checkout/agentworks/cli.py"),
        providers=digest(home / "providers"),
        requests=sorted(p.name for p in home.glob("checkout/requests/*.json")),
        writes=[
            name
            for name in ("jira.json", "draft.json", "issues.json", "fork")
            if (home / name).exists()
        ],
        sandboxes=sorted(path.name for path in home.glob("aw-*") if path.is_dir()),
        registrations=len(set(registrations)),
        remaining=sum(Path(path).exists() for path in registrations),
        job=read(home / "run") if (home / "run").is_file() else None,
    )


def observe(name: str, setup: bool = False) -> JsonObject:
    """Record public command I/O alongside the regression's own assertions."""
    module, cls, method = name.rsplit(".", 2)
    fixture: type[Fixture] = getattr(import_module(module), cls)
    data: JsonObject = dict(fixture=name, started=now(), calls=[])
    if module == "automated_codex" or cls == "InstalledRecovery":
        install()
        data["codex"] = subprocess.check_output(["codex", "--version"], text=True).strip()

    if cls == "CheckNow":
        data["codex"] = subprocess.check_output(["codex", "--version"], text=True).strip()

    class Observed(fixture):
        def trace(self, fn: Callable[..., object], *args: object, **kwargs: object) -> object:
            home = getattr(self, "home", None) or self.root
            before = len(history(home / "history"))
            call: JsonObject = dict(command=fn.__name__, args=args, at=now(), fault="")
            if setup:
                call["offset"] = before
                call["before"] = setup_state(home)
                if args[:1] in (("validate",), ("submit",)):
                    call["selected"] = {
                        name: sha256((home / name).read_bytes()).hexdigest()
                        for name in ("spec.md", "plan.md")
                        if name in args and (home / name).is_file()
                    }
                if (home / "target-fault").exists():
                    call["fault"] = (home / "target-fault").read_text()
            if (home / "fault").exists():
                call["fault"] = (home / "fault").read_text()
            if fn.__name__ == "call":
                call["preview"] = self.preview.copy()
            result = fn(*args, **kwargs)
            if args[:1] == ("status",) and isinstance(result, str) and result.startswith("{"):
                state = json.loads(result)
                if state.get("status") == "failed" and "sandbox" in state:
                    call.update(sandbox_state(home), event=len(lines(home / "events.jsonl")))
            if fn.__name__ == "call":
                call["refs"] = self.git("show-ref", "--heads", cwd=self.fork)
                call["pulls"] = read(home / "pulls.json") if (home / "pulls.json").exists() else []
            if setup:
                call["after"] = setup_state(home)
            output = result
            if isinstance(result, str) and result.startswith("{"):
                output = json.loads(result)
            call.update(
                output=deepcopy(output),
                operations=services(home, before),
                finished=now(),
                success=kwargs.get("success", kwargs.get("ok", True)),
            )
            data["calls"].append(call)
            return result

        def subTest(self, *args: object, **kwargs: object) -> AbstractContextManager[None]:
            if "raw" in kwargs:
                data.setdefault("attempts", []).append(kwargs["raw"])
            return super().subTest(*args, **kwargs)

        def cli(self, *args: object, **kwargs: object) -> object:
            return self.trace(super().cli, *args, **kwargs)

        def run_setup(self, *args: object, **kwargs: object) -> object:
            return self.trace(super().run_setup, *args, **kwargs)

        def invoke_skill(self, *args: object, **kwargs: object) -> object:
            if setup:
                return self.trace(super().invoke_skill, *args, **kwargs)
            return super().invoke_skill(*args, **kwargs)

        def updated(self, *args: object, **kwargs: object) -> object:
            return self.trace(super().updated, *args, **kwargs)

        def setup(self, *args: object, **kwargs: object) -> object:
            return self.trace(super().setup, *args, **kwargs)

        def call(self, *args: object, **kwargs: object) -> object:
            return self.trace(super().call, *args, **kwargs)

        def invoke(
            self, skill: Path, name: str, request: str, commands: list[str], **kwargs: object
        ) -> list[str]:
            outputs = super().invoke(skill, name, request, commands, **kwargs)
            data["calls"].append(dict(command=name, args=commands, output=outputs, finished=now()))
            return outputs

    case = Observed(method)
    try:
        case.setUp()
        data["before"] = (
            snapshot(getattr(case, "home", None) or case.root)
            if not hasattr(case, "record")
            else {}
        )
        getattr(case, method)()
        if module == "automated_codex":
            # The terminal has its own environment with neither Codex nor a plugin.
            (case.home / "codex").unlink()
            data["excluded"] = dict(
                client=shutil.which("codex", path=case.env["PATH"]),
                skills=[
                    p.name for p in (case.home / ".codex").glob("plugins/cache/*/*/*/skills/*")
                ],
            )
            (current,) = (case.checkout / "runs").glob("*.json")
            case.cli("status", current.stem)
    except Exception as exc:
        frames = traceback.extract_tb(exc.__traceback__)
        frame = next((f for f in reversed(frames) if ROOT in Path(f.filename).parents), frames[-1])
        data["failure"] = dict(
            kind=type(exc).__name__, source=f"{Path(frame.filename).name}:{frame.lineno}"
        )
    finally:
        try:
            data.update(archive(case), finished=now())
            if setup:
                home = case.home
                data.update(canary=getattr(case, "canary", []), final=setup_state(home))
                for pattern in ("setup/*.json", "sandboxes/*.json", "usage/*/attempts/*.json"):
                    for path in (home / "checkout").glob(pattern):
                        data["saved"][str(path.relative_to(home))] = read(path)
        finally:
            if not case.doCleanups():
                data.setdefault("failure", dict(kind="CleanupError", source="doCleanups"))
    # Synthetic sentinels used by negative cases never belong in exported evidence.
    encoded = json.dumps(data, default=str).replace(str(ROOT), "$CHECKOUT")
    if "scan" in data:
        data["scan"]["export"] = sum(
            marker in encoded for marker in ("SOURCE_M19", "CREDENTIAL_F57", "NEIGHBOR_K61")
        )
        encoded = json.dumps(data, default=str).replace(str(ROOT), "$CHECKOUT")
    for marker in ("sensitive", "SOURCE_M19", "CREDENTIAL_F57", "NEIGHBOR_K61"):
        encoded = encoded.replace(marker, "[redacted]")
    return json.loads(encoded)


def batch(checks: list[Check]) -> Shared:
    """Only one staged worker and one ordered set of checks may share these observations."""
    return {
        "fixtures": {},
        "pending": Counter(name for check in checks for name in check.get("fixtures", [])),
    }


def gather(check: Check, shared: Shared) -> JsonObject:
    from skill_inputs import expected

    from .proof import inventory_digest

    selection = expected()
    digest = inventory_digest(selection["worker"], selection["files"])
    observed: list[JsonObject] = []
    cache = shared.get("fixtures")
    pending = shared.get("pending")
    roles = frozenset(selection["roles"].items())
    setup = check["scope"] == "setup"
    for fixture in check.get("fixtures", []):
        key = (fixture, setup, digest, tuple(check.get("requires", [])), roles)
        started = time.monotonic()
        previous = cache.get(key) if cache is not None else None
        if pending is not None:
            pending[fixture] -= 1
        if previous is None:
            variant = dict(observe(fixture, setup=setup), origin_check=check["id"])
            if cache is not None and "failure" not in variant and (not pending or pending[fixture]):
                cache[key] = deepcopy(variant)
        else:
            variant = dict(deepcopy(previous))
        observed.append(
            dict(
                variant,
                expected_worker=digest,
                reused=previous is not None,
                seconds=round(time.monotonic() - started, 4),
            )
        )
        if "failure" in variant:
            if cache is not None:
                cache.clear()
            break
        if cache is not None and pending is not None and not pending[fixture]:
            cache.pop(key, None)
    return dict(
        real=["Product commands in calls", "local Git where used"],
        scripted="All worker replies, model choices and approvals. Native client only with codex version.",
        simulated=["GitHub", "Jira", "Actions runner", "OpenShell", "registry", "clock signals"],
        variants=observed,
    )
