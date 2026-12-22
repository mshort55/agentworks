"""Private, versioned evidence and the shared catalog."""

import json
import re
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, Protocol, TypedDict, cast

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SKILL = ".agents/skills/verify-agentworks/SKILL.md"


class Details(TypedDict):
    id: str
    scope: str
    group: str
    mode: str
    step: int
    features: list[str]
    guide: str
    start: str
    interfaces: list[str]
    action: str
    expected: str
    forbidden: str
    requires: NotRequired[list[str]]
    position: NotRequired[int]
    fixtures: NotRequired[list[str]]
    steps: NotRequired[list[str]]


class CatalogEntry(Details):
    proof: str


class Check(CatalogEntry):
    area: str


class Outcome(TypedDict):
    state: str
    reason: str
    next_action: NotRequired[str]
    assignment_path: NotRequired[str]
    reviewer_path: NotRequired[str]
    originals: NotRequired[dict[str, str]]
    sha256: NotRequired[str]


class SavedOutcome(Outcome):
    proof: NotRequired[str]


class Attempt(SavedOutcome):
    attempt: int
    finished: NotRequired[str]


class Verdict(TypedDict):
    at: str
    matched: dict[str, bool]
    proof: str


class FixtureObservation(TypedDict):
    fixture: str
    origin_check: str
    reused: bool
    counts: dict[str, int] | None


class Result(Details, Outcome):
    observations: NotRequired[list[FixtureObservation]]
    substitutions: NotRequired[list[str]]
    attempt: NotRequired[int]
    finished: NotRequired[str]
    area: str
    proof: str | None
    attempts: NotRequired[list[Attempt]]
    assessments: NotRequired[list[Verdict]]
    planted_product: NotRequired[str]
    assignment: NotRequired[str]
    proof_requirement: NotRequired[str]


class Assignment(TypedDict):
    run: str
    assignment: str
    attempt: int
    checks: list[Check]


type Observation = Mapping[str, object]
type FixtureKey = tuple[str, bool, str, tuple[str, ...], frozenset[tuple[str, str]]]
type Assessment = tuple[str, str, str]


class Evidence(TypedDict):
    run: str
    attempt: int
    check: Check
    observation: Observation


class Shared(TypedDict, total=False):
    checkpoint: Callable[[Observation], None]
    cleanup: Callable[[], None]
    sample: Observation
    fixtures: dict[FixtureKey, Observation]
    pending: dict[str, int]


class Driver(Protocol):
    def run(self, check: Check, shared: Shared, /) -> Observation: ...
    def review(self, check: Check, observation: Observation, /) -> Assessment: ...


def read(path: Path) -> object:
    return json.loads(path.read_text())


def read_object(path: Path) -> "JsonObject":
    value = read(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return cast("JsonObject", value)


def write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + secrets.token_hex(6))
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def catalog() -> dict[str, Check]:
    checks: dict[str, Check] = {}
    for path in sorted(HERE.glob("*/catalog.json")):
        for item in cast(list[CatalogEntry], read(path)):
            if not re.fullmatch("[a-z][a-z0-9_.-]+", item["id"]) or not re.fullmatch(
                "[a-z0-9][a-z0-9_-]*", item["group"]
            ):
                raise ValueError("Invalid catalog identity")
            if item["id"] in checks:
                raise ValueError("Duplicate check " + item["id"])
            checks[item["id"]] = {**item, "area": path.parent.name}
    return checks


def now() -> str:
    from datetime import datetime

    return datetime.now(UTC).isoformat()


def assess(root: Path, run: str, check: Check, attempt: int) -> Assessment:
    from importlib import import_module

    proof = f"{check['group']}/{attempt}/{check['id']}.json"
    remedy = "Recover the original proof or rerun in isolation."
    try:
        record = cast(Evidence, read(root / proof))
        if record["check"] != check or record["run"] != run or record["attempt"] != attempt:
            return "conflicting", "Proof belongs to another selection or attempt", remedy
        observation = record["observation"]
        if "error" in observation:
            return "blocked", f"{observation['error']} at {observation['source']}", remedy
        driver = cast(Driver, import_module(f"acceptance.{check['area']}.driver"))
        state, reason, action = driver.review(check, observation)
        if check["mode"] == "live" and state == "passed":
            return "unrun", "Rehearsal only. " + reason, "Obtain separate live approval."
        return state, reason, action
    except (ValueError, KeyError, IndexError, OSError, TypeError):
        return "missing", "Missing or incomplete supporting observation in " + proof, remedy
