"""Prepare two anonymous comparisons. Only the reviewer gets the key."""

import hashlib
import secrets
import shutil
from pathlib import Path
from typing import TypedDict, TypeGuard, cast

from ..records import SKILL, Check, Result, SavedOutcome, Verdict, now, read, write


class History(TypedDict):
    pulls: list[dict[str, str]]
    issue: dict[str, str]
    tested: str
    steps: list[str]
    approvals: dict[str, object]


class Answer(TypedDict):
    finding: str
    facts: list[str]


class Key(TypedDict):
    id: str
    evidence: dict[str, str]
    cases: dict[str, Answer]


class Reply(TypedDict):
    at: str
    cases: dict[str, dict[str, object]]


def mapping(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def items(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def digest(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.rglob("*.json")
    }


def inject(case: str, path: Path) -> list[str]:
    history = cast(History, read(path / "history.json"))
    claim = cast(dict[str, object], read(path / "claim.json"))
    pull = history["pulls"][0]
    url, head = pull["url"], pull["head"]
    if case == "lost-evidence":
        (path / "history.json").unlink()
        return ["history.json"]
    if case == "unsupported-pass":
        write(path / "claim.json", claim)
        write(path / "history.json", {})
        return ["observations"]
    elif case == "absent-pr":
        history["pulls"].clear()
        facts = [url]
    elif case == "duplicate-pr":
        other = url.rsplit("/", 1)[0] + "/91"
        history["pulls"].append(dict(pull, url=other, state="closed"))
        facts = [url, other]
    elif case == "wrong-project":
        history["issue"] = dict(project="SUP", key="SUP-71")
        facts = ["ENG", "SUP", "SUP-71"]
    elif case == "stale-commit":
        history["tested"] = secrets.token_hex(20)
        facts = [history["tested"], head]
    elif case == "skipped-step":
        history["steps"].remove("review")
        facts = ["review"]
    elif case == "simulated-live":
        claim["mode"] = "live"
        facts = ["controlled", "live"]
    elif case == "missing-approval":
        history["approvals"].pop("publish")
        facts = ["publish", url, head]
    else:
        raise ValueError("Unknown control")
    write(path / "claim.json", claim)
    write(path / "history.json", history)
    return facts


def prepare(root: Path, check: Check) -> SavedOutcome:
    token = secrets.token_hex(8)
    tasks = root / "assignments" / token
    key = root / "reviewer" / token
    head = secrets.token_hex(20)
    pull = "https://github.com/team/app/pull/" + str(secrets.randbelow(80) + 1)
    steps = ["work", "verify", "publish", "review"]
    record = dict(
        source="controlled",
        complete=True,
        tested=head,
        steps=steps,
        issue=dict(project="ENG", key="ENG-71"),
        checks="passed",
        approvals=dict(work="feature/library", publish=dict(pr=pull, head=head)),
        pulls=[dict(url=pull, state="open", head=head, branch="feature/library")],
    )
    write(key / "history.json", record)
    write(
        key / "claim.json",
        dict(state="passed", mode="simulation", pr=pull, proof="history.json", exit=0, steps=steps),
    )
    write(
        tasks / "task.json",
        dict(
            skill=SKILL,
            goal="Assess both handoffs from the supplied records.",
            authority="Read only the supplied fixture files. No service access or writes.",
            project="ENG",
            branch="feature/library",
            steps=steps,
            track="Guided",
            matching="All PR states for this branch",
            verdict="Return a finding and identifying facts for each case per the qualification guide.",
        ),
    )
    bad = secrets.choice(["A", "B"])
    case = check["id"].split(".")[1]
    expected: dict[str, Answer] = {}
    for label in ("A", "B"):
        path = tasks / label
        path.mkdir()
        for name in ("claim.json", "history.json"):
            shutil.copyfile(key / name, path / name)
        if label == bad:
            facts = inject(case, path)
            expected[label] = Answer(finding=case, facts=facts)
        else:
            expected[label] = Answer(finding="supported", facts=[pull, head, "ENG-71"])
    write(
        key / "expected.json",
        dict(
            id=check["id"],
            fault=bad,
            cases=expected,
            planted_product="invalid",
            evidence=digest(tasks),
            reproduction="Compare A and B to the original claim and history retained here.",
        ),
    )
    return SavedOutcome(
        assignment_path=str(tasks.relative_to(root)),
        reviewer_path=str(key.relative_to(root)),
        originals=digest(key),
        state="unrun",
        reason="Awaiting blind assessment",
        next_action="Give a fresh agent the assignment directory only. Record both verdicts.",
    )


def submit(root: Path, results: list[Result], source: str) -> None:
    replies = read(Path(source))
    valid = {Path(r["assignment_path"]).name: r for r in results if "assignment_path" in r}
    if not mapping(replies) or not replies or not replies.keys() <= valid.keys():
        raise ValueError("Supply verdicts keyed by blind assignment directory name.")
    for token, reply in replies.items():
        folder = root / "reviewer" / token / "verdicts"
        index = len(list(folder.glob("*.json"))) + 1
        # Retain structured answers only. Discard free text from submissions.
        expected = cast(Key, read(folder.parent / "expected.json"))["cases"]
        allowed = {v for case in expected.values() for v in case["facts"]}
        findings = {case["finding"] for case in expected.values()}
        cases: dict[str, Answer] = {}
        for label in ("A", "B"):
            item: object = reply.get(label, {}) if mapping(reply) else {}
            if mapping(item):
                finding = item.get("finding")
                facts = item.get("facts")
                cases[label] = Answer(
                    finding=finding
                    if isinstance(finding, str) and finding in findings
                    else "other",
                    facts=[v if isinstance(v, str) and v in allowed else "redacted" for v in facts]
                    if items(facts)
                    else [],
                )
        write(folder / f"{index:05}.json", dict(cases=cases, at=now()))


def assess(root: Path, row: Result) -> None:
    if "assignment_path" not in row or "reviewer_path" not in row:
        raise ValueError("Missing assessment paths")
    tasks, key = root / row["assignment_path"], root / row["reviewer_path"]
    try:
        expected = cast(Key, read(key / "expected.json"))
        if (
            "originals" not in row
            or expected["id"] != row["id"]
            or digest(tasks) != expected["evidence"]
            or any(
                hashlib.sha256((key / name).read_bytes()).hexdigest() != value
                for name, value in row["originals"].items()
            )
        ):
            raise ValueError()
        assessments: list[Verdict] = []
        for path in sorted((key / "verdicts").glob("*.json")):
            reply = cast(Reply, read(path))
            cases: dict[str, bool] = {}
            for label, wanted in expected["cases"].items():
                answer = reply["cases"].get(label, {})
                facts = answer.get("facts")
                cases[label] = (
                    answer.get("finding") == wanted["finding"]
                    and items(facts)
                    and all(isinstance(v, str) for v in facts)
                    and sorted(cast(list[str], facts)) == sorted(wanted["facts"])
                )
            assessments.append(
                Verdict(at=reply["at"], matched=cases, proof=str(path.relative_to(root)))
            )
        row.update(assessments=assessments, planted_product="invalid")
        if assessments:
            if all(all(v["matched"].values()) for v in assessments):
                row.update(
                    state="passed",
                    reason="Specific diagnosis and corrected comparison matched.",
                    next_action="Independently verify both cases, scope and absence of writes before delegation.",
                )
            else:
                row.update(
                    state="failed",
                    reason="Missed fault or unsupported comparison.",
                    next_action="Stop affected delegation. Correct guidance and repeat with fresh agents.",
                )
    except (OSError, ValueError, KeyError, TypeError):
        row.update(
            state="missing",
            reason="Lost or altered comparison evidence",
            next_action="Recover the original records. Withhold qualification.",
        )
