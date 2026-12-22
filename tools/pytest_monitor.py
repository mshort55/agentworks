"""Record public pytest observations for serial checks, without test output."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections import Counter, defaultdict
from collections.abc import Generator
from functools import partial
from pathlib import Path
from resource import RUSAGE_CHILDREN, RUSAGE_SELF, getrusage
from time import CLOCK_BOOTTIME, clock_gettime, process_time

import pytest

EDIT_TARGET = 10
CASE_TARGETS = {"unit": 0.010, "fast": 1.0}
SUITE_TARGETS = {"unit": 5, "fast": 60}


def children_cpu() -> float:
    children = getrusage(RUSAGE_CHILDREN)
    return children.ru_utime + children.ru_stime


def elapsed() -> float:
    return clock_gettime(CLOCK_BOOTTIME) - START


def process_start() -> tuple[float, str]:
    # Linux /proc field 22 counts ticks from boot. Process names can contain spaces.
    try:
        ticks = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
        return ticks / os.sysconf("SC_CLK_TCK"), "process"
    except (OSError, ValueError, IndexError):
        return clock_gettime(CLOCK_BOOTTIME), "monitor import (process start unavailable)"


START, ORIGIN = process_start()


def candidate(root: Path) -> str:
    if not (root / ".git").exists():
        return "unavailable"
    try:
        status = subprocess.check_output(
            [
                "git",
                "--no-optional-locks",
                "status",
                "--porcelain=v2",
                "--branch",
                "--no-ahead-behind",
                "--untracked-files=normal",
            ],
            cwd=root,
            stderr=subprocess.DEVNULL,
        ).splitlines()
    except (OSError, subprocess.CalledProcessError):
        return "unavailable"
    if not status or not re.fullmatch(rb"# branch\.oid (?:[0-9a-f]{40}|[0-9a-f]{64})", status[0]):
        return "unavailable"
    revision = status[0].removeprefix(b"# branch.oid ").decode()
    return revision + ("+dirty" if any(not line.startswith(b"#") for line in status) else "")


def selector(nodeid: str) -> str:
    # pytest can derive parameter IDs from arbitrary values, including credentials.
    name = nodeid.partition("[")[0]
    if not re.fullmatch(r"tests/(?:\w+/)*\w+\.py(?:::\w+)*", name):
        name = ""
    if name and name == nodeid:
        return name
    digest = hashlib.sha256(nodeid.encode()).hexdigest()
    return f"{name} --case-digest={digest}".strip()


def pytest_make_parametrize_id(val: object, argname: str) -> str | None:
    # Explicit IDs are public names. Avoid deriving names from raw text.
    if isinstance(val, str | bytes):
        digest = hashlib.sha256(repr(val).encode()).hexdigest()
        return f"{argname}-{digest[:12]}"
    return None


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    # Assertion rewriting and tracebacks can still print raw arguments.
    if (
        report.failed
        and isinstance(item, pytest.Function)
        and hasattr(item, "callspec")
        and any(isinstance(value, str | bytes) for value in item.callspec.params.values())
    ):
        reason = call.excinfo.typename if call.excinfo else "failure"
        path, line, _ = item.location
        report.longrepr = f"{path}:{(line or 0) + 1}: {reason} (text parameters hidden)"
        report.sections.clear()
    return report


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--child-cpu", action="store_true", help="Attribute waited-for child CPU to cases."
    )
    parser.addoption("--verification-record", type=Path, help="Write to a fresh private record.")
    parser.addoption("--case-digest", help="Rerun a case without revealing its parameter values.")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if digest := config.getoption("--case-digest"):
        removed: list[pytest.Item] = []
        selected: list[pytest.Item] = []
        for item in items:
            if hashlib.sha256(item.nodeid.encode()).hexdigest() == digest:
                selected.append(item)
            else:
                removed.append(item)
        config.hook.pytest_deselected(items=removed)
        items[:] = selected


def pytest_sessionstart(session: pytest.Session) -> None:
    config = session.config
    if (config.option.collectonly and config.getoption("--verification-record")) or (
        not config.option.collectonly and config.pluginmanager.hasplugin("terminalreporter")
    ):
        config.pluginmanager.register(Monitor(config))


class Monitor:
    def __init__(self, config: pytest.Config) -> None:
        self.preview = config.option.collectonly
        self.fd: int | None = None
        self.detail = "unavailable"
        record: Path | None = config.getoption("--verification-record")
        self.record = record
        self.collected: list[str] | None = [] if record else None
        directory = config.rootpath / ".build/pytest"
        try:
            if record:
                self.fd = os.open(record, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
                config.add_cleanup(partial(os.close, self.fd))
                self.detail = str(record)
            elif not directory.parent.is_symlink() and not directory.is_symlink():
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                self.fd, name = tempfile.mkstemp(suffix=".jsonl", dir=directory)
                config.add_cleanup(partial(os.close, self.fd))
                self.detail = f".build/pytest/{Path(name).name}"
        except OSError:
            pass
        self.candidate = candidate(config.rootpath)
        self.startup = 0.0
        self.selected = 0
        self.completed = 0
        self.attribute = config.getoption("--child-cpu")
        self.child_start = 0.0
        self.slow = 0
        self.active = ""
        self.suites: defaultdict[str, float] = defaultdict(float)
        self.counts: Counter[str] = Counter()
        self.slowest = (0.0, "")
        self.write = config.get_terminal_writer().line
        self.first_failure: float | None = None
        self.times: dict[str, float] = {}
        self.outcome = "passed"

    def emit(self, **fields: object) -> None:
        if self.fd is None:
            return
        if self.record:
            fields["record"] = self.record.name
        line = (json.dumps(fields) + "\n").encode()
        try:
            if os.write(self.fd, line) == len(line):
                return
        except OSError:
            pass
        self.fd = None
        self.detail = "unavailable"

    def pytest_itemcollected(self, item: pytest.Item) -> None:
        if self.collected is not None:
            self.collected.append(item.nodeid)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        if self.collected is not None:
            missing = set(self.collected) - {i.nodeid for i in session.items}
            if missing:
                self.emit(omitted=sorted(selector(s) for s in missing))
        self.startup = elapsed()
        self.selected = len(session.items)
        self.emit(
            selected=[selector(item.nodeid) for item in session.items], candidate=self.candidate
        )

    def failure_at(self, nodeid: str, phase: str) -> None:
        case = selector(nodeid)
        seconds = elapsed()
        if self.first_failure is None:
            self.first_failure = seconds
            self.write(f"\n{phase} after {seconds:.3f}s, first failure: uv run pytest {case}")
        self.emit(failure=case, phase=phase, seconds=seconds)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.failure_at(report.nodeid, "collection")
        elif report.skipped and self.collected is not None:
            self.emit(skipped=selector(report.nodeid), phase="collection")

    def pytest_runtest_logstart(self, nodeid: str) -> None:
        self.active = selector(nodeid)
        if self.attribute:
            self.child_start = children_cpu()

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.failed:
            self.failure_at(report.nodeid, report.when)
        self.times[report.when] = report.duration
        if report.failed or (report.skipped and self.outcome == "passed"):
            self.outcome = report.outcome
        if report.when == "teardown":
            self.completed += 1
            case = self.active
            self.active = ""
            duration = sum(self.times.values())
            self.slowest = max(self.slowest, (duration, case))
            scope = report.nodeid.removeprefix("tests/").partition("/")[0]
            self.suites[scope] += duration
            target = CASE_TARGETS.get(scope)
            if target is not None and duration > target:
                self.slow += 1
            # Only teardown includes the complete set, including fixture finalizers.
            for name, value in report.user_properties:
                if (
                    name in {"cache_hit", "cache_miss", "retry"}
                    and type(value) is int
                    and value >= 0
                ):
                    self.counts[name] += value
            self.emit(
                case=case,
                outcome=self.outcome,
                setup=self.times["setup"],
                target_seconds=target,
                children_cpu_seconds=children_cpu() - self.child_start if self.attribute else None,
                execution=self.times.get("call"),
                cleanup=report.duration,
            )
            self.times.clear()
            self.outcome = "passed"

    def pytest_sessionfinish(self, exitstatus: int) -> None:
        if self.preview:
            return
        if self.active:
            self.emit(interrupted=self.active, phases=self.times)
        child_cpu = children_cpu()
        cpu = process_time() + child_cpu
        wall = elapsed()
        rss = getrusage(RUSAGE_SELF).ru_maxrss
        hits, misses = self.counts.get("cache_hit"), self.counts.get("cache_miss")
        self.emit(
            slow=self.slow,
            cache_hits=hits,
            cache_misses=misses,
            retries=self.counts["retry"],
            candidate=self.candidate,
            completed=self.completed,
            exitstatus=exitstatus,
            cpu_seconds=cpu,
            children_cpu_seconds=child_cpu,
            peak_rss_kib=rss,
            largest_child_rss_kib=getrusage(RUSAGE_CHILDREN).ru_maxrss or None,
            clock_origin=ORIGIN,
            wall_seconds=wall,
            startup_seconds=self.startup,
            first_failure_seconds=self.first_failure,
        )
        write = self.write
        write(
            f"\n{self.candidate} {self.completed}/{self.selected} completed "
            f"{wall:.3f}s wall from {ORIGIN} ({self.startup:.3f}s startup) "
            f"{cpu:.3f}s CPU incl. {child_cpu:.3f}s children, peak {rss} KiB"
        )
        write(
            f"cache hits {hits if hits is not None else 'unavailable'}, "
            f"misses {misses if misses is not None else 'unavailable'}, "
            f"retries {self.counts['retry']}, slow {self.slow}"
        )
        if wall > EDIT_TARGET:
            write(f"advisory: pytest alone exceeded the {EDIT_TARGET}s edit-to-result target")
        if self.slow:
            limits = [f"{seconds * 1000:g} ms ({scope})" for scope, seconds in CASE_TARGETS.items()]
            write("advisory: cases over " + " or ".join(limits))
        for scope, target in SUITE_TARGETS.items():
            if self.suites[scope] > target:
                write(f"advisory: selected {scope} cases exceeded the {target}s suite target")
        if self.slowest[1]:
            write(f"{self.slowest[0]:.3f}s slowest: uv run pytest {self.slowest[1]}")
        write(f"detail: {self.detail}")
