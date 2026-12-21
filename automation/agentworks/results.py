"""Actions result protocol. Only a current task may advance a run."""

from __future__ import annotations

import json
import math
import re
import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING, TypeGuard, cast

from .contracts import is_object, is_rows

if TYPE_CHECKING:
    from .contracts import JsonObject


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


def required(obj: object, *fields: str) -> None:
    if not is_object(obj) or not all(
        isinstance(obj.get(field), str) and obj[field].strip() for field in fields
    ):
        raise ValueError("Missing evidence: " + ", ".join(fields))


def only(obj: object, *fields: str) -> None:
    """Reject extra data before any worker response is saved, including in history."""
    if not is_object(obj) or obj.keys() - set(fields):
        raise ValueError("Unexpected worker result fields")


def strings(values: object) -> TypeGuard[list[str]]:
    return isinstance(values, list) and all(
        isinstance(v, str) and v.strip() for v in cast(list[object], values)
    )


def repository(name: str) -> bool | None:
    return re.fullmatch(r"[\w-]+/[\w.-]+", name, re.ASCII) and name.split("/")[1] not in (".", "..")


def plan(record: JsonObject, evidence: JsonObject) -> list[JsonObject]:
    if record.get("previous"):
        for field in ("impact", "questions"):
            values = evidence.get(field, {})
            if not is_object(values) or not all(
                isinstance(v, str) and v.strip() for v in values.values()
            ):
                raise ValueError("Invalid change evidence")
        only(evidence, "items", "examined", "impact", "questions")
    else:
        only(evidence, "items", "examined")
    items = evidence.get("items")
    if (
        not is_rows(items)
        or not items
        or not strings(evidence.get("examined"))
        or sorted(evidence["examined"]) != sorted(record["files"])
    ):
        raise ValueError("Incomplete plan evidence")
    if record.get("playground") and len(items) != 1:
        raise ValueError("Reserve one primary change per Playground scenario")
    for item in items:
        only(
            item,
            "id",
            "epic",
            "parent",
            "title",
            "outcome",
            "target",
            "pr",
            "depends_on",
            "type",
            "key",
            "verified",
            "base",
            "push_target",
            "branch",
            "push_remote",
            "required_checks",
        )
        required(item, "title", "outcome", "target", "pr", "type")
        required(
            item,
            *(
                item.keys()
                & {"id", "epic", "parent", "key", "base", "push_target", "branch", "push_remote"}
            ),
        )
        if item["type"] not in ("Bug", "Story", "Task", "Sub-task") or (
            "epic" in item and not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9]\d*", item["epic"])
        ):
            raise ValueError("Invalid type or Epic")
        if (
            item["target"] not in record["targets"]
            or not strings(item.get("depends_on"))
            or ("verified" in item and type(item["verified"]) is not bool)
            or (
                "key" in item
                and (
                    item.get("verified") is not True
                    or not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", item["key"])
                )
            )
        ):
            raise ValueError("Unverified ticket, repository or dependency")
        if (record["delivery_enabled"] or "required_checks" in item) and not strings(
            item.get("required_checks")
        ):
            raise ValueError("Missing repository check requirements")
        if record["delivery_enabled"]:
            required(item, "base", "push_target")
            from . import targets

            targets.validate_plan(record, item)
            if not repository(item["push_target"]) or (
                item["target"].lower() == item["push_target"].lower()
                and item["base"] == item.get("branch")
            ):
                raise ValueError("Invalid push destination")
            for field in ("base", "branch"):
                if field in item:
                    check = subprocess.run(
                        ["git", "check-ref-format", "--branch", item[field]],
                        capture_output=True,
                        text=True,
                    )
                    if check.returncode or check.stdout.strip() != item[field]:
                        raise ValueError("Invalid base or branch")
    if len(items) > 1 or items[0]["type"] == "Sub-task" or items[0]["depends_on"]:
        validate_graph(items)
    if record.get("previous"):
        previous = record.get("issues", {})
        primaries = {item.get("id", "primary") for item in items if "parent" not in item}
        if (
            set(evidence.get("questions", {})) - primaries
            or set(evidence.get("impact", {})) - primaries - previous.keys()
        ):
            raise ValueError("Unknown revision impact or decision target")
        for item in items:
            prior = previous.get(item.get("id", "primary"), {})
            if "parent" in item:
                prior = previous.get(item["parent"], {}).get("children", {}).get(item["id"], {})
            if not prior:
                continue
            if (
                any(
                    item.get(k) != prior["item"].get(k)
                    for k in ("target", "type", "base", "push_target")
                )
                or (item.get("branch") and item["branch"] != prior["item"].get("branch"))
                or (
                    item.get("key")
                    and item["key"]
                    != prior.get("issue", {}).get(
                        "key", prior.get("saved_key", prior["item"].get("key"))
                    )
                )
            ):
                raise ValueError(
                    "Use distinct IDs for changed repositories, branches, keys or issue types"
                )
    return items


def validate_graph(items: list[JsonObject]) -> None:
    from graphlib import TopologicalSorter

    by_id: dict[str, JsonObject] = {}
    branches: set[tuple[str, str | None]] = set()
    groups: set[tuple[str, str]] = set()
    keys: set[str] = set()
    for item in items:
        required(item, "id")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", item["id"]) or item["id"] in by_id:
            raise ValueError("Invalid or duplicate issue ID")
        by_id[item["id"]] = item
        if "key" in item:
            if item["key"] in keys:
                raise ValueError("Repeated Jira issue")
            keys.add(item["key"])
        if item["type"] == "Sub-task":
            required(item, "parent")
            if "epic" in item:
                raise ValueError("Sub-tasks must use the primary parent")
            continue
        ref = item.get("push_target", "").lower(), item.get("branch")
        group = item["target"].lower(), item["pr"]
        if "parent" in item or ("branch" in item and ref in branches) or group in groups:
            raise ValueError("Unexpected parent, duplicate PR or branch")
        branches.add(ref)
        groups.add(group)
    graph: TopologicalSorter[str] = TopologicalSorter()
    for item in items:
        parent = by_id.get(item.get("parent", ""))
        if "parent" in item and (
            not parent
            or "parent" in parent
            or any(
                item.get(k) != parent.get(k)
                for k in (
                    "target",
                    "pr",
                    "base",
                    "push_target",
                    "branch",
                    "push_remote",
                    "required_checks",
                )
            )
        ):
            raise ValueError("Sub-task must share the primary PR and checkout")
        seen: set[str] = set()
        for edge in item["depends_on"]:
            condition, _, source = edge.partition(":")
            upstream = by_id.get(source)
            if (
                not upstream
                or source in seen
                or (
                    parent
                    and (condition != "integrate" or upstream.get("parent") != item["parent"])
                )
                or (not parent and (condition not in ("merge", "release") or "parent" in upstream))
            ):
                raise ValueError("Invalid dependency")
            seen.add(source)
        graph.add(item["id"], *seen)
    graph.prepare()


def confirmed(evidence: JsonObject, *fields: str) -> None:
    if any(evidence.get(k) is not True for k in fields):
        raise ValueError("Missing confirmation: " + ", ".join(fields))


def issue(record: JsonObject, evidence: JsonObject) -> JsonObject:
    creation = ()
    if "reference" in record:
        creation = (
            "reference",
            "grade",
            "grades",
            "improvements",
            "duplicates_checked",
            "disclosure_verified",
        )
        if evidence.get("assignee") != record["jira"]:
            confirmed(evidence, "reassignment_verified")
            required(evidence, "reassignment")
            creation += ("reassignment", "reassignment_verified")
    only(
        evidence,
        "key",
        "project",
        "type",
        "assignee",
        "activity",
        "activity_reason",
        "priority",
        "visibility",
        "parent",
        "links",
        "fields_verified",
        "points",
        *creation,
    )
    required(
        evidence, "key", "project", "type", "assignee", "activity", "activity_reason", "priority"
    )
    confirmed(evidence, "fields_verified")
    item = record["item"]
    points = evidence.get("points")
    if (
        not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", evidence["key"])
        or evidence["key"].split("-")[0] != evidence["project"]
        or evidence.get("visibility")
        != record["destinations"][record["item"]["target"]]["visibility"]
        or evidence["type"] != item["type"]
        or evidence["priority"].lower() == "undefined"
        or evidence.get("parent") != record.get("parent_key", item.get("epic"))
        or "parent" not in evidence
        or not strings(evidence.get("links"))
        or (evidence["parent"] is not None and not isinstance(evidence["parent"], str))
        or (
            points is not None
            and (
                type(points) not in (int, float)
                or points < 0
                or (type(points) is float and not math.isfinite(points))
            )
        )
        or ("key" in item and item["key"] != evidence["key"])
        or ("saved_key" in record and record["saved_key"] != evidence["key"])
    ):
        raise ValueError("Unverified Jira issue")
    if "reference" in record:
        confirmed(evidence, "duplicates_checked", "disclosure_verified")
        grades = evidence.get("grades")
        if (
            evidence.get("reference") != record["reference"]
            or evidence.get("grade") not in ("A", "B")
            or not strings(grades)
            or not grades
            or grades[-1] != evidence["grade"]
            or not set(grades) <= {"A", "B", "C", "D"}
            or points is None
        ):
            raise ValueError("Unverified creation or grading")
        if len(grades) > 1 or "improvements" in evidence:
            required(evidence, "improvements")
    return evidence


def tested(record: JsonObject, evidence: JsonObject) -> None:
    required(evidence, "key", "start", "tested")
    checks = evidence.get("checks")
    if (
        evidence["key"] != record["issue"]["key"]
        or any(not re.fullmatch("[0-9a-f]{40}", evidence[k]) for k in ("start", "tested"))
        or not is_object(checks)
        or not checks
        or any(not name.strip() or state != "passed" for name, state in checks.items())
    ):
        raise ValueError("Missing current passing evidence")


def implemented(record: JsonObject, evidence: JsonObject) -> JsonObject:
    only(
        evidence,
        "key",
        "start",
        "tested",
        "checks",
        "destination",
        "base",
        "branch",
        "push_remote",
        "push_target",
        "cause",
        "correction",
        "before",
        "after",
        "status",
        "coverage_gap",
        "regression",
        "warning",
    )
    tested(record, evidence)
    required(evidence, "destination", "base", "branch", "push_remote", "push_target", "status")
    if record["item"]["type"] == "Bug":
        required(evidence, "cause", "correction", "before", "after")
        if ("coverage_gap" in evidence) == ("regression" in evidence):
            raise ValueError("Expected a regression or a coverage gap")
    required(evidence, *(evidence.keys() & {"coverage_gap", "regression", "warning"}))
    item = record["item"]
    for field in ("base", "push_target", "branch", "push_remote"):
        if field in item and evidence[field] != item[field]:
            raise ValueError("Implementation differs from the approved destination")
    if (
        evidence["destination"] != record["item"]["target"]
        or evidence["start"] == evidence["tested"]
        or (
            evidence["status"] != "In Progress"
            and evidence["key"] not in evidence.get("warning", "")
        )
        or not repository(evidence["push_target"])
        or not re.fullmatch(r"[\w.][\w.-]*", evidence["push_remote"])
        or (
            evidence["push_target"].lower() == item["target"].lower()
            and evidence["branch"] == evidence["base"]
        )
    ):
        raise ValueError("Unverified implementation")
    return evidence


def verified(record: JsonObject, evidence: JsonObject) -> JsonObject:
    only(
        evidence,
        "key",
        "start",
        "tested",
        "checks",
        "documentation",
        "findings",
        "findings_verified",
        "findings_comment_id",
        "disclosure_verified",
        "commits_verified",
        "full_diff_verified",
        "failures",
        "rewrite",
    )
    failures = evidence.get("failures", [])
    if not is_rows(failures):
        raise ValueError("Invalid failure history")
    for failure in failures:
        only(failure, "head", "check")
        required(failure, "head", "check")
        if not re.fullmatch("[0-9a-f]{40}", failure["head"]):
            raise ValueError("Invalid failure head")
    tested(record, evidence)
    required(evidence, "documentation", "findings")
    confirmed(
        evidence,
        "findings_verified",
        "disclosure_verified",
        "commits_verified",
        "full_diff_verified",
    )
    if evidence["start"] != record["implementation"]["tested"]:
        raise ValueError("Unexpected integrated head")
    if "rewrite" in evidence:
        rewrite = evidence["rewrite"]
        only(rewrite, "pairs", "unpublished", "owned", "signatures_verified", "signing_required")
        confirmed(rewrite, "unpublished", "owned", "signatures_verified")
        if type(rewrite.get("signing_required")) is not bool or not isinstance(
            rewrite.get("pairs"), list
        ):
            raise ValueError("Missing metadata correction evidence")
        replacements: dict[str, str] = {}
        for pair in rewrite["pairs"]:
            only(pair, "old", "new")
            required(pair, "old", "new")
            if (
                not all(re.fullmatch("[0-9a-f]{40}", value) for value in pair.values())
                or pair["old"] in replacements
                or pair["old"] == pair["new"]
            ):
                raise ValueError("Invalid replacement commit")
            replacements[pair["old"]] = pair["new"]
        if (
            evidence["start"] not in replacements
            or len(set(replacements.values())) != len(replacements)
            or replacements.keys() & set(replacements.values())
        ):
            raise ValueError("Incomplete replacement map")
    if not set(record["item"]["required_checks"]) <= evidence["checks"].keys():
        raise ValueError("Missing required publication checks")
    return evidence


def draft(record: JsonObject, evidence: JsonObject) -> JsonObject:
    only(
        evidence,
        "key",
        "destination",
        "base",
        "branch",
        "pr",
        "tested",
        "checks",
        "jira_link_verified",
        "draft_verified",
        "disclosure_verified",
        "push_remote",
        "push_target",
        "head",
    )
    required(evidence, "key", "destination", "base", "branch", "pr", "tested")
    checks = evidence.get("checks")
    prefix = "https://github.com/" + evidence["destination"] + "/pull/"
    if (
        not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", evidence["key"])
        or not re.fullmatch("[0-9a-f]{40}", evidence["tested"])
        or evidence["destination"] not in record["targets"]
        or not re.fullmatch(re.escape(prefix) + "[1-9][0-9]*", evidence["pr"])
        or evidence.get("jira_link_verified") is not True
        or not is_object(checks)
        or not checks
        or any(not name.strip() or state != "passed" for name, state in checks.items())
    ):
        raise ValueError("Unverified draft")
    if "verification" in record:
        confirmed(evidence, "draft_verified", "disclosure_verified")
        if record.get("draft") and evidence["pr"] != record["draft"]["pr"]:
            raise ValueError("Do not replace an existing PR")
        if (
            any(
                evidence.get(k) != record["implementation"][k]
                for k in ("key", "branch", "base", "destination", "push_remote", "push_target")
            )
            or evidence.get("head") != evidence["tested"]
            or any(evidence[k] != record["verification"][k] for k in ("tested", "checks"))
        ):
            raise ValueError("Draft differs from tested checkout")
    return evidence


def current(record: JsonObject, raw: str | bytes) -> JsonObject:
    result = json.loads(raw)
    only(result, "run", "revision", "execution", "stage", "outcome", "evidence")
    required(result, "run", "revision", "execution", "stage", "outcome")
    if record.get("status") != "running" or any(
        result[k] != record[k] for k in ("run", "revision", "execution", "stage")
    ):
        raise ValueError("Stale or replayed result")
    evidence = result.get("evidence")
    if not is_object(evidence):
        raise ValueError("Expected evidence object")
    return result


def accept(record: JsonObject, raw: str | bytes) -> None:
    result = current(record, raw)
    evidence = result["evidence"]
    if result["outcome"] in ("wait", "denied"):
        optional = {
            "key",
            "discussion",
            "options",
            "recommendation",
            "account",
            "destination",
            "error",
            "improvements",
        }
        if (
            record["stage"] == "jira"
            and result["outcome"] == "wait"
            and "reference" in record
            and not record.get("recovery")
            and "saved_key" not in record
            and "key" not in evidence
        ):
            optional.add("candidate")
        only(evidence, "reason", "needed", "affected", *optional)
        required(evidence, "reason", "needed")
        required(evidence, *(evidence.keys() & optional))
        if not strings(evidence.get("affected")) or not evidence["affected"]:
            raise ValueError("Missing affected work")
        change: JsonObject = dict(
            status="waiting", blocker=dict(evidence, discussion=record["url"])
        )
        if "candidate" in evidence:
            candidate = evidence["candidate"]
            if not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9]\d*", candidate):
                raise ValueError("Invalid duplicate candidate")
            change["blocker"]["needed"] = f"Resume with 'reuse {candidate}' or 'create separately'"
        if (
            result["outcome"] == "wait"
            and "issue" in record
            and record["issue"]["visibility"]
            == record["destinations"][record["item"]["target"]]["visibility"]
        ):
            discussion = evidence.get("discussion", "")
            key = record["issue"]["key"]
            if "draft" in record and re.fullmatch(
                re.escape(record["draft"]["pr"])
                + r"#(?:discussion_r|issuecomment-|pullrequestreview-)\d+",
                discussion,
            ):
                change["blocker"]["discussion"] = discussion
            if re.fullmatch(r"https://[^/@]+/browse/" + key + r"(?:[?#]\S+)?", discussion):
                change["blocker"]["discussion"] = discussion
        if record["stage"] == "jira" and evidence.get("key"):
            if (
                not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9]\d*", evidence["key"])
                or record.get("saved_key", record["item"].get("key", evidence["key"]))
                != evidence["key"]
            ):
                raise ValueError("Unexpected Jira recovery key")
            change["saved_key"] = evidence["key"]
        if result["outcome"] == "denied":
            change.update(status="failed", error=evidence["reason"] + ". Restore access and Retry.")
    elif result["outcome"] == "complete" and record["stage"] == "validate":
        change = dict(stage="validated", status="stopped", plan=plan(record, evidence))
    elif result["outcome"] == "complete" and record["stage"] == "jira":
        change = dict(stage="implement", status="queued", issue=issue(record, evidence))
    elif result["outcome"] == "complete" and record["stage"] == "implement":
        change = dict(stage="verify", status="queued", implementation=implemented(record, evidence))
    elif result["outcome"] == "complete" and record["stage"] == "verify":
        change = dict(stage="draft", status="queued", verification=verified(record, evidence))
    elif result["outcome"] == "complete" and record["stage"] == "draft":
        change = dict(stage="review", status="queued", draft=draft(record, evidence))
    else:
        raise ValueError("Unsupported outcome")
    record.update(change)
    record["history"].append(dict(at=timestamp(), result=result))
