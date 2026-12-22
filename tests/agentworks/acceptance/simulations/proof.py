"""Check individual claims again using only private synthetic service observations."""

from __future__ import annotations

import json
import shlex
from hashlib import sha256
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


def faults(v: JsonObject) -> dict[str, str]:
    return {
        c["fault"]: c["output"]["blocker"]
        for c in v["calls"]
        if c["fault"] and isinstance(c["output"], dict) and c["output"].get("blocker")
    }


def runs(v: JsonObject) -> list[JsonObject]:
    return [r for k, r in v["saved"].items() if k.startswith("checkout/runs/")]


def outputs(v: JsonObject) -> list[JsonObject]:
    return [c["output"] for c in v["calls"] if isinstance(c["output"], dict)]


def status(v: JsonObject) -> list[JsonObject]:
    return [
        c["output"]
        for c in v["calls"]
        if c["args"][:1] == ["status"] and isinstance(c["output"], dict)
    ]


def effects(v: JsonObject, **expected: int) -> bool:
    return all(v["counts"].get(k, 0) == n for k, n in expected.items())


def inventory_digest(skills: list[str], files: dict[str, str]) -> str:
    return sha256(json.dumps([skills, files], sort_keys=True).encode()).hexdigest()


def worker_pins(observations: JsonObject, initial: JsonObject) -> bool:
    """Compare installed files, submitted release and actual role bindings across fresh workers."""
    roles = {
        "read-only": (["github-read", "jira-read", "openai"], "read", "read", "read"),
        "coding": (["github-read", "jira-read", "openai"], "read", "read", "write"),
        "publisher": (["github-write", "openai"], "scoped", "none", "read"),
        "reply": (["github-write", "openai"], "scoped", "none", "read"),
        "jira": (["jira-write", "openai"], "none", "scoped", "read"),
    }
    baseline = next((p["worker"] for p in observations["pins"] if p["stage"] == "validate"), None)
    if baseline is None:
        raise ValueError("Missing validation worker")
    skills = baseline["skills"]
    if inventory_digest(skills, baseline["files"]) != observations["expected_worker"]:
        return False
    for pin in observations["pins"]:
        w = pin["worker"]
        role = w["role"]
        expected = "read-only" if pin["stage"] in ("validate", "Spec", "Standards") else "coding"
        if pin["permission"]:
            expected = pin["permission"]["kind"]
        if (
            role != expected
            or pin["release"] != initial["release"]
            or w["matt"] != initial["matt"]
            or w["image"] != initial["image"]
            or role not in roles
            or w["skills"] != skills
            or w["files"] != baseline["files"]
            or w["permissions"]["protected"] != "read"
            or (w["providers"], *(w["permissions"][k] for k in ("github", "jira", "checkout")))
            != roles[role]
        ):
            return False
    workers = [w for w in observations["workers"] if w["stage"] != "setup"]
    return len({w["files_sha256"] for w in workers}) == 1 and all(
        w["release"] == initial["release"]
        and w["matt"] == initial["matt"]
        and w["skills"] == skills
        for w in workers
    )


def interactions(name: str, cases: list[JsonObject]) -> bool | None:
    v = cases[0]
    if name == "interaction.privacy":
        first, final = status(v)
        scan = v["scan"]
        (selection,) = v["snapshots"]
        return (
            first["status"] == "failed"
            and final["stage"] == "checks"
            and effects(v, push=1)
            and set(selection["files"]) == {"spec.md", "plan.md"}
            and scan["markers"] == 3
            and scan["matches"]
            and scan["export"] == 0
            and not any(scan["locations"].values())
            and {"draft.json", "jira.json", "issues.json", "history", "events.jsonl", "workers"}
            <= scan["locations"].keys()
            and runs(cases[1])[0]["status"] == "failed"
            and effects(cases[1], draft=0)
            and "print((count" not in json.dumps(cases)
        )
    if name == "interaction.resume-after-upgrade":
        first, withdrawn, missing, final = status(v)
        refused = [c for c in v["calls"] if c["args"][:1] == ["retry"] and not c["success"]]
        paused = [c for c in v["calls"] if c["args"][:1] == ["status"]][:-1]
        (native,) = [c for c in v["calls"] if c["command"].endswith(":agentworks-automated")]
        return (
            first == withdrawn == missing
            and first["status"] == "failed"
            and first["recovery"]
            and all(first["sandbox"] in c["retained"] and not c["writers"] for c in paused)
            and len(refused) == 2
            and all(
                "Recovery unsupported" in c["output"]
                and "pinned runtime" in c["output"]
                and "Reconcile" in c["output"]
                for c in refused
            )
            and all(
                [
                    e["operation"]
                    for e in v["events"][: c["event"]]
                    if e["operation"] in ("push", "draft-open")
                ]
                == ["push"]
                for c in paused
            )
            and final["history"][: len(first["history"])] == first["history"]
            and final["stage"] == "checks"
            and native["output"][0].strip() == first["link"]
            and all(
                final[k] == first[k]
                for k in ("release", "revision", "runtime", "files", "image", "verification")
            )
            and final["draft"]["head"] == first["verification"]["tested"]
            and effects(v, push=1, implement=1, **{"draft-open": 1})
        )
    if name == "interaction.stale-alert":
        original, current, replay = status(v)
        (pending,) = original["notification"]["failures"]
        old, replaced = status(cases[1])
        (delivered,) = [
            e for e in old["notification"]["sent"] if e in replaced["notification"]["superseded"]
        ]
        superseded = replaced["notification"]["superseded"][delivered]
        return (
            replay == current
            and current["revision"] != original["revision"]
            and pending in replay["notification"]["superseded"]
            and not v["saved"]["issues.json"][0]["comments"]
            and superseded["revision"] == old["revision"]
            and superseded["superseded_by"] == replaced["revision"]
            and superseded["sent"] == old["notification"]["sent"][delivered]
            and len(cases[1]["saved"]["issues.json"][0]["comments"]) == 1
        )
    if name in ("interaction.guided-resume", "interaction.approval-drift"):
        preview, *refusals, opened, again = v["calls"]
        original = preview["preview"]
        if (
            len(refusals) != 5
            or any(c["success"] or c["refs"] != preview["refs"] or c["pulls"] for c in refusals)
            or opened["args"] != ["draft", preview["output"]["digest"]]
            or len(opened["pulls"]) != 1
            or opened["refs"] != again["refs"]
            or original["head"] not in opened["refs"]
            or opened["pulls"] != again["pulls"]
            or again["output"]["head"] != original["head"]
        ):
            return False
        if name == "interaction.approval-drift":
            old, denied, fresh, published = cases[2]["calls"]
            return (
                all(
                    any(c["preview"].get(k) != original.get(k) for c in refusals)
                    for k in ("body", "base", "children", "head")
                )
                and not cases[1]["calls"][-1]["success"]
                and not cases[1]["calls"][-1]["pulls"]
                and denied["refs"] == old["refs"]
                and not denied["success"]
                and fresh["preview"]["head"] != old["preview"]["head"]
                and fresh["preview"]["checks"]
                and published["args"] == ["draft", fresh["output"]["digest"]]
                and fresh["preview"]["head"] == published["output"]["head"]
                and len(published["pulls"]) == 1
            )
        selected, pushed, rejected, fresh, lost, found = cases[1]["calls"]
        return (
            pushed["args"] == ["push", selected["output"]["push_digest"]]
            and not rejected["success"]
            and not rejected["pulls"]
            and not lost["success"]
            and found["args"] == ["draft", fresh["output"]["digest"]]
            and pushed["refs"] == rejected["refs"] == found["refs"]
            and found["pulls"] == lost["pulls"]
            and len(found["pulls"]) == 1
            and not cases[2]["calls"][-1]["success"]
        )
    if name == "interaction.parallel-outcomes":
        _, first, second, final = [s["issues"] for s in status(v)]
        return (
            first["denied"]["status"] == "failed"
            and first["decision"]["status"] == "waiting"
            and first["complete"]["stage"] == "handoff"
            and second["decision"] == first["decision"]
            and second["denied"]["stage"] == "checks"
            and second["denied"] == final["denied"]
            and final["decision"]["stage"] == "checks"
            and final["complete"] == first["complete"]
            and effects(v, draft=3, handoff=1, create=3)
            and v["saved"]["issues.json"][0]["state"] == "open"
        )
    if name == "interaction.partial-results":
        ci, thread, issue = cases
        return (
            all(
                effects(c, truncated=1, **{"jira-handoff": 0}) and runs(c)[0]["stage"] == "checks"
                for c in cases
            )
            and effects(ci, promote=0, **{"fix-push": 1})
            and effects(thread, reply=2, **{"fix-push": 1})
            and effects(issue, create=1, implement=1)
            and any(
                e["operation"] == "search-result"
                and e["matching"] == ["ENG-42"]
                and e["candidates"][-1] == "ENG-42"
                for e in issue["events"]
            )
        )
    if name == "interaction.assignment":
        children = cases[-1]["saved"]
        return (
            [c["saved"].get("jira.json", {}).get("assignee") for c in cases[:5]]
            == ["developer", "developer", None, "teammate", "teammate"]
            and effects(cases[2], create=0, implement=0)
            and all(
                children[k]["parent"] == "ENG-10" and children[k]["assignee"] == "developer"
                for k in ("ENG-11.json", "ENG-12.json", "ENG-13.json")
            )
        )
    if name == "interaction.expiry":
        for case, stage, pushes in zip(
            cases, ("implement", "draft", "assess", "draft", "draft"), (0, 1, 1, 0, 0), strict=True
        ):
            stopped = next((c for c in case["calls"] if c["args"][:1] == ["status"]), None)
            if stopped is None:
                raise ValueError("Missing status observation")
            failed, final = stopped["output"], runs(case)[0]
            before = case["events"][: stopped["event"]]
            retry = [c for c in case["calls"] if c["args"][:1] == ["retry"]]
            if (
                failed["status"] != "failed"
                or failed["stage"] != stage
                or stopped["writers"]
                or case["writers"]
                or (stage != "assess" and failed["sandbox"] not in stopped["retained"])
                or sum(e["operation"] == "push" for e in before) != pushes
                or len(retry) != 1
                or retry[0]["args"] != ["retry", failed["link"]]
                or final["stage"] != "checks"
                or final["run"] != failed["run"]
                or final["draft"]["head"] != final["verification"]["tested"]
                or not effects(case, push=1, implement=1, Spec=1, Standards=1, **{"draft-open": 1})
            ):
                return False
        return (
            all("expired" in status(c)[0]["error"] for c in cases[:3])
            and "denied" in status(cases[-1])[0]["error"].lower()
        )
    if name == "interaction.revision-race":
        final = status(v)[-1]
        return (
            len(final["snapshots"]) == len(final["conflicts"]) == 1
            and final["conflicts"][0]["request"] != final["revision"]
            and final["conflicts"][0]["accepted"] == final["revision"]
            and final == status(v)[-2]
            and effects(v, jira=1, draft=0)
        )
    if name == "interaction.upstream-change":
        initial, revised, late, latest = status(v)
        return (
            initial["issues"]["unrelated"] == late["issues"]["unrelated"]
            and late["issues"]["client"]["stage"]
            == late["issues"]["consumer"]["stage"]
            == "prerequisite"
            and latest["issues"]["client"]["revision"] == revised["revision"]
            and latest["issues"]["client"]["stage"] == "checks"
            and len([e for e in v["events"] if e["operation"] == "draft" and e["item"] == "client"])
            == 1
        )
    if name == "interaction.required-ci":
        waiting, done = status(v)[-2:]
        return (
            "handoff" not in waiting
            and waiting["checks"]["ci"] == "pending"
            and done["handoff"]["tested"] == waiting["checks"]["head"]
            and effects(v, **{"jira-handoff": 1})
            and effects(cases[1], promote=0, **{"fix-push": 1})
        )
    if name == "interaction.branch-rules":
        (tested,) = [e for e in v["events"] if e["operation"] == "branch-test"]
        guides = [e for e in v["events"] if e["operation"] == "guide"]
        (final,) = runs(v)
        return (
            final["implementation"]["tested"] != tested["head"] == final["handoff"]["tested"]
            and {g["axis"] for g in guides} == {"Spec", "Standards"}
            and tested["exit"] == 0
            and all(g["head"] == tested["head"] and tested["command"] in g["text"] for g in guides)
        )
    if name == "interaction.delayed-feedback":
        initial, fix, waiting, final = status(v)
        return (
            any(
                e["operation"] == "late-summary"
                and e["head"] == initial["review"]["tested"]
                and e["current"] == fix["checks"]["head"]
                for e in v["events"]
            )
            and "handoff" not in waiting
            and final["handoff"]["tested"] == fix["checks"]["head"]
            and effects(v, batch=1, reply=2, **{"fix-push": 1})
        )
    if name == "interaction.pr-number":
        pending, first, last = [s["issues"] for s in status(v)]
        return (
            first["app"] == pending["app"]
            and [e["item"] for e in v["events"] if e["operation"] == "handoff"]
            == ["site", "site", "app"]
            and all(
                v["saved"][key]["links"] == ["https://github.com/team/" + repo + "/pull/42"]
                and len(v["saved"][key]["comments"]) == 1
                and not last[repo]["checks"]["retries"]
                for key, repo in (("ENG-10.json", "app"), ("UI-11.json", "site"))
            )
        )
    if name == "interaction.worker-pins":
        first = status(v)[0]
        (blocked,) = runs(cases[1])
        return (
            {"Spec", "Standards", "implement", "verify", "validate", "ci", "publish-fix"}
            <= {p["stage"] for p in v["pins"]}
            and worker_pins(v, first)
            and len(set(v["digests"])) == 2
            and first["image"].split("@")[1] in v["digests"]
            and effects(v, **{"fix-push": 1})
            and effects(cases[1], jira=0, create=0, push=0)
            and blocked["status"] == "failed"
            and "worker digest" in blocked["error"]
        )
    if name == "interaction.upgrade":
        first, *_, completed, new, final = status(v)
        return (
            first["release"] != new["release"]
            and completed == final
            and final["stage"] == "handoff"
            and all(
                first[k] == final[k] for k in ("revision", "release", "runtime", "image", "files")
            )
            and effects(v, push=1, **{"draft-open": 1})
            and sum("active work" in c["output"] for c in v["calls"]) == 2
        )


def original(name: str, cases: list[JsonObject]) -> bool | None:
    if name == "commands.all-nine":
        (v,) = cases
        native: dict[str, tuple[list[str], str]] = {}
        terminal: dict[str, tuple[list[str], str]] = {}
        previous = None
        for command in v["calls"]:
            if command["command"].endswith(":agentworks-automated"):
                line = command["args"][0].split("; agentworks ")[1].split(" 2>&1")[0]
                args = shlex.split(line)
                calls, output = native, command["output"][0]
            elif command["command"] == "cli":
                args = command["args"]
                calls, output = terminal, command["output"]
            else:
                continue
            if args[0] == "revise":
                # The first replacement advances the revision. Verify each approval
                # against its own status read, then compare the remaining selection.
                if (
                    not previous
                    or previous["args"] != ["status", args[1]]
                    or args[2:4] != ["--revision", previous["output"]["revision"]]
                ):
                    return False
                args = args[:2] + args[4:]
            calls.setdefault(args[0], (args, output))
            previous = command
        commands = {
            "setup",
            "validate",
            "submit",
            "status",
            "resume",
            "revise",
            "retry",
            "check-pr",
            "review-pr",
        }
        if set(native) != commands or set(terminal) != commands:
            return False
        for verb in commands:
            args, value = native[verb]
            if verb == "status":
                value = json.loads(value)
            if verb == "validate":
                value = value.splitlines()[-1] + "\n"
            if (args, value) != terminal[verb]:
                return False
        (current,) = runs(v)
        return (
            v["excluded"]["client"] is None
            and "agentworks-automated" not in v["excluded"]["skills"]
            and dict(current, link=native["submit"][1].strip()) == status(v)[-1]
            and all(
                not c["success"] for c in v["calls"] if c["args"][0] in ("check-pr", "review-pr")
            )
            and "/validations/" in native["validate"][1]
            and effects(v, implement=1)
        )
    if name == "commands.check-now":
        (v,) = cases
        history = status(v)
        first, *later = history
        dispatches = v["dispatches"]
        invocations = [c for c in v["calls"] if c["command"].endswith(":agentworks-automated")]
        return (
            len(invocations) == len(dispatches) == len(later) == 2
            and effects(v, review=1)
            and [d["selection"] for d in dispatches] == ["installed", "repeat"]
            and all(
                d["request"]
                == dict(
                    operation="check-pr",
                    run=first["run"],
                    pr=first["draft"]["pr"],
                    revision=previous["revision"],
                    execution=previous["execution"],
                )
                and d["schedule"] == "active"
                and result["review"] == first["review"]
                and command["output"][0].strip() == first["link"]
                for d, result, command, previous in zip(
                    dispatches, later, invocations, history[:-1], strict=True
                )
            )
        )
    if name == "handoff.lost-receipt":
        (v,) = cases
        (current,) = runs(v)
        draft, jira = v["saved"]["draft.json"], v["saved"]["jira.json"]
        handoff = current["handoff"]
        body = handoff["body"]
        return (
            effects(v, handoff=2, review=1, comment=1, **{"jira-handoff": 1})
            and handoff["tested"] == draft["head"] == current["review"]["tested"]
            and jira["comments"] == [body]
            and draft["comments"] == [current["review"]["body"]]
            and all(
                phrase in body for phrase in ("ready for final review", draft["head"], draft["pr"])
            )
            and "ready for final review" not in draft["comments"][0]
            and "ready to merge" not in json.dumps([jira["comments"], draft["comments"]]).lower()
            and v["schedule"] == "disabled_manually"
        )
    if name == "receipts.draft-result":
        current, invalid = cases
        record = current["record"]
        attempts = invalid["attempts"]
        typed = [json.loads(r) for r in attempts if r.startswith('{"')]
        return (
            record["stage"] == "review"
            and record["status"] == "queued"
            and len(record["history"]) == 1
            and current["reply"]["evidence"] == record["draft"]
            and record["draft"]["key"] == "ENG-42"
            and record["draft"]["tested"] == "b" * 40
            and record["draft"]["checks"]
            == {"python3 -m unittest test_pages.Pagination.test_page_count": "passed"}
            and record["draft"]["pr"] == "https://github.com/team/app/pull/2"
            and {"success", "{"} <= set(attempts)
            and any(r["execution"] == "previous" for r in typed)
            and any(not r["evidence"]["tested"] for r in typed)
            and invalid["record"]["stage"] == "draft"
            and not invalid["record"]["history"]
        )
