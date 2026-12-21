"""Drive one submission from concurrent child work through an installed release."""

from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import time
import traceback
from base64 import b64decode
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ..records import now, read, read_object, write
from .fixtures import archive

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject
    from test_delivery import Run

    from ..records import Assessment, Check, Observation


def run() -> JsonObject:
    from test_parallel import Parallel, ticket

    f = Parallel()
    proof: JsonObject = dict(
        steps=[],
        signals=[],
        simulated=[
            "GitHub",
            "Actions",
            "Jira MCP",
            "CodeRabbit",
            "CI",
            "scripted workers",
            "developer merge",
            "package registry",
        ],
        real=["agentworks CLI", "installed workflow", "local Git", "Python tests"],
    )
    f.setUp()
    home = f.home
    signals: JsonObject = {}
    current: Run | None = None

    def required(condition: object, reason: str) -> None:
        if not condition:
            proof["reason"] = reason
            raise ValueError(reason)

    def state() -> dict[str, Run]:
        nonlocal current
        current = json.loads(f.cli("status", identity))
        if current is None:
            raise ValueError("Missing run status")
        return current["issues"]

    def snapshot() -> Run:
        if current is None:
            raise ValueError("Missing run status")
        return current

    def save() -> None:
        proof["steps"].append(
            dict(
                step=len(proof["steps"]) + 1,
                at=now(),
                run=snapshot()["run"],
                revision=snapshot()["revision"],
                event=len(f.log()),
                issues=snapshot()["issues"],
            )
        )

    def signal(key: str, **settings: object) -> None:
        f.env["CLOCK"] = str(int(f.env["CLOCK"]) + 60)
        signals[key] = dict(settings, at=int(f.env["CLOCK"]))
        proof["signals"].append(dict(key=key, **signals[key]))
        write(home / "signals", signals)

    def check(name: str, **settings: object) -> Run:
        node = snapshot()["issues"][name]
        signal(node["issue"]["key"], **settings)
        number = node["draft"]["pr"].split("/")[-1]
        proof["signals"][-1].update(
            event=len(f.log()), head=read_object(home / f"draft{number}.json")["head"]
        )
        f.cli("check-pr", node["draft"]["pr"])
        return state()[name]

    def handoff(name: str) -> JsonObject:
        node = check(name, promoted="SUCCESS", rabbit="Review completed")
        required("handoff" in node, "Handoff missing for " + name)
        return node["handoff"]

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=f.product, env=f.env, text=True).strip()

    try:
        shutil.copytree(f.product, home / "site")
        (home / "site/AGENTS.md").write_text(
            "Use project UI and run git diff --check HEAD^ HEAD.\n"
        )
        git("-C", str(home / "site"), "branch", "-m", "stable")
        git("-C", str(home / "site"), "commit", "-qam", "Use UI defaults")
        for name in ("conflicting", "pause-draft", "journey"):
            (home / name).touch()
        (home / "sitecustomize.py").write_text(
            "import time, os\ntime.time = lambda: float(os.environ['CLOCK'])\n"
        )
        f.env.update(PYTHONPATH=str(home), CLOCK="1800000000")
        primary = ticket("library", "Story", outcome="Expose alpha and beta")
        items = [
            primary,
            *(
                dict(primary, id=name, parent="library", type="Sub-task")
                for name in ("alpha", "beta")
            ),
            ticket(
                "client",
                "Story",
                base="stable",
                target="team/site",
                push_target="team/site",
                push_remote="publish",
                depends_on=["release:library"],
            ),
            ticket(
                "pages",
                "Bug",
                title="Count pages " + secrets.token_hex(8),
                required_checks=["python3 -m unittest test_pages.Pagination.test_page_count"],
            ),
        ]
        signal("ENG-14", ci="SUCCESS", rabbit="Review skipped")
        with ThreadPoolExecutor() as workers:
            initial = workers.submit(f.start, *items)
            try:
                ready = home / "before-push"
                for _ in range(7200):
                    if ready.exists() or initial.done():
                        break
                    time.sleep(0.05)
                if not ready.exists():
                    current = initial.result(timeout=5)
                    raise ValueError("API draft not reached")
                identity = ready.read_text()
                issues: dict[str, Run] = {}
                for _ in range(100):
                    issues = state()
                    if (
                        issues["pages"]["stage"] == "checks"
                        or issues["pages"]["status"] == "failed"
                    ):
                        break
                    time.sleep(0.15)
                required(
                    len(f.events("create")) == 5 and issues["client"]["stage"] == "prerequisite",
                    "Issues or gate",
                )
                save()
                required(
                    len(f.events("combined")) == 1 and not (home / "draft1.json").exists(),
                    "Conflict resolution",
                )
                save()
                handoff("pages")
                save()
                items[0] = dict(primary, outcome="Expose alpha, beta and gamma")
                write(home / "tickets.json", items)
                f.cli(
                    "revise",
                    snapshot()["link"],
                    "--revision",
                    snapshot()["revision"],
                    "--file",
                    "tickets.json",
                    "--plan",
                    "tickets.json",
                    "--target",
                    "team/app",
                    "--target",
                    "team/site",
                    "--yes",
                )
            finally:
                (home / "resume-push").touch()
            initial.result(timeout=90)
        issues = state()
        required(
            len(f.events("blocked-push")) == 1
            and snapshot()["revision"] != proof["steps"][0]["revision"],
            "Supersession",
        )
        save()
        required(len(f.events("recovered-draft")) == 1, "Draft recovery")
        save()
        api = issues["library"]
        required(
            api["stage"] == "checks" and api["review"]["reviewed"] != api["review"]["tested"],
            "Correction",
        )
        save()
        check("library", ci="FAILURE")
        check("library", ci="SUCCESS", rabbit="Review skipped")
        check("library", promoted="SUCCESS", rabbit="Review completed", findings=[7])
        api_head = handoff("library")["tested"]
        save()
        git("fetch", str(home / "fork1"), str(primary["branch"]))
        git("merge", "--ff-only", "FETCH_HEAD")
        required(git("rev-parse", "HEAD") == api_head, "Merged head")
        write(home / "draft1.json", dict(read_object(home / "draft1.json"), merged_head=api_head))
        (home / "merged").touch()
        proof["merge"] = dict(actor="developer", head=git("rev-parse", "HEAD"), event=len(f.log()))
        check("library", promoted="SUCCESS", rabbit="Review completed")
        waiting = f.resume(snapshot(), "client")
        required(waiting["status"] == "waiting", "Premature consumer")
        proof["before_release"] = waiting
        package = home / "packages" / "tool-1.4.2"
        package.mkdir(parents=True)
        (package / "merge").write_text(api_head)
        shutil.copyfile(f.product / "commands.txt", package / "commands.txt")
        proof["package"] = dict(merge=api_head, contents=(package / "commands.txt").read_text())
        required(state()["client"]["status"] == "waiting", "Publication triggered work")
        save()
        signal("UI-13", ci="SUCCESS", rabbit="Review skipped")
        resumes: list[JsonObject] = []
        proof["resumes"] = resumes
        for _ in range(2):
            client = f.resume(snapshot(), "client")
            resumes.append(dict(stage=client["stage"], head=client.get("draft", {}).get("head")))
        state()
        handoff("client")
        proof["tips"] = {
            name: git(
                "-C",
                str(home / f"fork{number}"),
                "rev-parse",
                snapshot()["issues"][name]["item"]["branch"],
            )
            for name, number in (("pages", 5), ("library", 1), ("client", 4))
        }
        save()
    except Exception as exc:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        step = len(proof["steps"]) + 1
        proof["failure"] = dict(
            step=step,
            blocked=list(range(step + 1, 10)),
            kind=type(exc).__name__,
            source=f"{Path(frame.filename).name}:{frame.lineno}",
        )
    finally:
        try:
            proof.update(archive(f))
            proof["requests"] = [
                read(path)
                for path in f.checkout.glob("requests/*.json")
                if read_object(path)["operation"] in ("submit", "revise")
            ]
        finally:
            f.doCleanups()
    return proof


def plans_match(requests: list[JsonObject], previous: JsonObject, current: JsonObject) -> bool:
    if Counter(r["operation"] for r in requests) != {"submit": 1, "revise": 1}:
        return False
    for request in requests:
        node = previous if request["operation"] == "submit" else current
        selection = request["selection"]
        if (
            node["plans"] != selection["plans"]
            or node["plans"] != ["tickets.json"]
            or node["targets"] != selection["targets"]
            or node["targets"] != ["team/app", "team/site"]
            or list(selection["files"]) != node["files"]
            or node["files"] != ["tickets.json"]
            or json.loads(b64decode(selection["files"]["tickets.json"], validate=True))
            != node["plan"]
        ):
            return False
        if node is current and (
            request["revision"] != previous["revision"] or request["run"] != current["run"]
        ):
            return False
    before, after = previous["plan"], current["plan"]
    return (
        len(before) == 5
        and before[1:] == after[1:]
        and after[0] == dict(before[0], outcome="Expose alpha, beta and gamma")
        and before[3]["depends_on"] == ["release:library"]
        and set(current["impact"]) == {"library", "client"}
    )


def verified_pushes(data: JsonObject, pushes: list[JsonObject]) -> bool:
    # A stopped checkout may be reused for Git transfer. Each approved writer is fresh.
    names: set[str] = set()
    for push in pushes:
        name = push["sandbox"]
        (pin,) = [p for p in data["pins"] if p["worker"]["name"] == name]
        permission = pin["permission"]
        (transfer,) = [
            e for e in data["events"] if e["operation"] == "transfer" and e["sandbox"] == name
        ]
        before = data["events"][: data["events"].index(push)]
        if (
            name in names
            or pin["worker"]["role"] != "publisher"
            or pin["execution"] != push["execution"]
            or name == permission["source"]
            or not transfer["bare"]
            or transfer not in before
            or push["head"] != transfer["tested"]
            or push["head"] != permission["tested"]
            or (push["operation"] == "push" and push["branch"] != permission["branch"])
            or not any(
                e["operation"] == "stop-source" and e["source"] == permission["source"]
                for e in before[before.index(transfer) :]
            )
        ):
            return False
        names.add(name)
    return not data["writers"]


def review(check: Check, data: Observation) -> Assessment:
    data = cast("JsonObject", data)
    retry = "bin/verify-agentworks run --check journey.dependent-release"
    if "failure" in data:
        return "failed", "First failed step " + str(data["failure"]), retry
    steps, saved = data["steps"], data["saved"]
    if [s["step"] for s in steps] != list(range(1, 10)):
        return "missing", "All nine ordered steps are required.", retry
    identity = steps[0]["run"]
    root = saved["checkout/runs/" + identity + ".json"]
    (previous,) = root["snapshots"]
    boundaries = [s["event"] for s in steps]
    events = data["events"]
    if (
        any(s["run"] != identity for s in steps)
        or boundaries != sorted(boundaries)
        or boundaries[-1] != len(events)
        or root["issues"] != steps[-1]["issues"]
        or [s["revision"] for s in steps] != [previous["revision"]] * 3 + [root["revision"]] * 6
        or previous["revision"] == root["revision"]
    ):
        return "conflicting", "Different run, revision or service histories.", retry
    if not plans_match(data["requests"], previous, root):
        return (
            "conflicting",
            "The original or revised approved selection disagrees with the saved plan.",
            retry,
        )
    counts = Counter(e["operation"] for e in events)
    required = {
        "create": 5,
        "link": 3,
        "draft-open": 3,
        "handoff": 3,
        "promote": 3,
        "stale-push": 0,
        "recovered-draft": 1,
        "blocked-push": 1,
        "report": 6,
        "ci": 1,
        "batch": 1,
        "corrected": 3,
        "reply": 1,
        "install": 1,
        "implement": 2,
        "closed": 0,
        "push": 3,
        "combined": 2,
    }
    if counts != data["counts"] or any(counts[name] != n for name, n in required.items()):
        return "failed", "Unexpected service effects or replay.", retry

    def observed(name: str) -> list[JsonObject]:
        return [event for event in events if event["operation"] == name]

    from .proof import worker_pins

    first = steps[0]["issues"]
    original = first["library"]
    api = root["issues"]["library"]
    if not worker_pins(data, original) or not verified_pushes(
        data, observed("push") + observed("corrected")
    ):
        return "failed", "Worker identity, permissions or publication transfer changed.", retry
    if (
        original["implementation"]["tested"] != observed("combined")[0]["head"]
        or api["implementation"]["tested"] != observed("combined")[1]["head"]
        or [e["revision"] for e in observed("combined")] != [previous["revision"], root["revision"]]
        or {w["name"] for w in observed("work")[:2]} != {"alpha", "beta"}
        or observed("work")[0]["start"] != observed("work")[1]["start"]
        or len({w["directory"] for w in observed("work")[:2]}) != 2
        or not any(r["operation"] == "resolve" for r in events[: boundaries[1]])
        or "gamma" in original["item"]["outcome"]
        or "gamma" not in api["item"]["outcome"]
        or any(s["issues"]["pages"] != steps[2]["issues"]["pages"] for s in steps[3:])
        or any(s["issues"]["client"]["stage"] != "prerequisite" for s in steps[:7])
    ):
        return "failed", "Conflict, dependency or unchanged Bug evidence disagrees.", retry
    if (
        saved["UI-13.json"]["blocks"] != {"ENG-10": "release"}
        or any(saved[k + ".json"]["parent"] != "ENG-10" for k in ("ENG-11", "ENG-12"))
        or {e["key"] for e in observed("create")}
        != {"ENG-10", "ENG-11", "ENG-12", "UI-13", "ENG-14"}
    ):
        return "failed", "Wrong Jira identities or dependency.", retry
    promotions = [e for e in observed("authorized") if e["role"] == "promotion"]
    if (
        len(promotions) != 3
        or len({e["pr"] for e in promotions}) != 3
        or {e["key"] for e in observed("mcp-readback") if e["stage"] == "handoff"}
        != {"ENG-10", "ENG-14", "UI-13"}
    ):
        return "failed", "Missing PR promotion or Jira handoff readback.", retry
    for name, number in (("pages", 5), ("library", 1), ("client", 4)):
        node = root["issues"][name]
        pr = saved[f"draft{number}.json"]
        issue = saved[node["issue"]["key"] + ".json"]
        (promoted,) = [p for p in promotions if p["pr"] == pr["pr"]]
        if (
            node["issue"]["key"] != first[name]["issue"]["key"]
            or issue["status"] != "Review"
            or pr["pr"] != node["draft"]["pr"]
            or pr["draft"]
            or pr["destination"] != node["item"]["target"]
            or pr["branch"] != node["item"]["branch"]
            or pr["comments"] != [node["review"]["body"]]
            or (name != "library" and promoted["tested"] != pr["head"])
            or issue["links"] != [pr["pr"]]
            or issue["comments"] != [node["handoff"]["body"]]
            or data["tips"][name] != pr["head"]
            or node["handoff"]["tested"] != pr["head"]
            or node["checks"]["ci"] != "passed"
            or node["checks"]["signal"]["description"] != "Review completed"
            or pr["head"] not in issue["comments"][0]
        ):
            return "stale", "Unverified final handoff for " + name, retry
        reviewed = node["review"]["reviewed"]
        reports = [e for e in observed("report") if e["head"] == reviewed]
        if (
            sorted(e["axis"] for e in reports) != ["Spec", "Standards"]
            or reviewed != node["verification"]["tested"]
        ):
            return "failed", "Reviewer pair or draft head disagrees for " + name, retry
        for report in reports:
            result = node["review"]["reports"][report["axis"]]
            if (
                result["execution"] != report["execution"]
                or result["revision"] != node["revision"]
                or result["evidence"] != dict(reviewed=reviewed, findings=report["findings"])
            ):
                return "conflicting", "Reviewer result disagrees for " + name, retry
    (published,) = [e for e in observed("draft-open") if e["key"] == "ENG-10"]
    (recovered,) = observed("recovered-draft")
    stops = [
        e
        for e in events[events.index(published) : events.index(recovered)]
        if e["operation"] == "stopped"
    ]
    (blocked,) = observed("blocked-push")
    attempts = [
        (e["started"], e["recovery"])
        for e in api["history"]
        if e.get("stage") == "draft" and "started" in e
    ]
    if (
        len(stops) != 1
        or not stops[0]["removed"]
        or stops[0]["execution"] != published["execution"]
        or len({e["execution"] for e in (published, recovered, blocked)}) != 3
        or blocked["execution"] != original["execution"]
        or events.index(blocked) > events.index(published)
        or any(e["execution"] == blocked["execution"] for e in observed("push"))
        or any(published[k] != recovered[k] for k in ("pr", "branch", "head"))
        or attempts
        != [
            (blocked["execution"], False),
            (published["execution"], False),
            (recovered["execution"], True),
        ]
    ):
        return "failed", "Missing stopped writer or wrong draft recovery.", retry
    head = published["head"]
    for change in observed("corrected"):
        if change["start"] != head or not any(
            t["head"] == change["head"] and events.index(t) < events.index(change)
            for t in observed("tested")
        ):
            return "stale", "Unverified correction or missing retest.", retry
        head = change["head"]
    draft = saved["draft1.json"]
    (promotion,) = [p for p in promotions if p["pr"] == draft["pr"]]
    corrected, repaired, fixed = observed("corrected")
    signals = [s for s in data["signals"] if s["key"] == "ENG-10"]
    if (
        signals[0]["ci"] != "FAILURE"
        or signals[0]["head"] != corrected["head"]
        or signals[1]["ci"] != "SUCCESS"
        or signals[1]["head"] != repaired["head"]
        or promotion["tested"] != repaired["head"]
        or not signals[1]["event"] <= events.index(promotion) < signals[2]["event"]
        or signals[2]["findings"] != [7]
        or signals[3]["head"] != fixed["head"]
        or signals[3]["rabbit"] != "Review completed"
        or signals[3]["promoted"] != "SUCCESS"
        or api["review"]["tested"] != corrected["head"]
        or api["checks"]["batches"] != 1
        or data["merge"] != dict(actor="developer", head=head, event=boundaries[6])
    ):
        return "failed", "CI correction, promotion, CodeRabbit batch or merge out of order.", retry
    if (
        len(draft["comments"]) != 1
        or "gamma" not in draft["comments"][0]
        or head not in draft["replies"]["thread7"]
        or draft["merged_head"] != head
        or steps[6]["issues"]["library"]["handoff"]["tested"] != head
    ):
        return "failed", "API correction, reply or handoff before merge missing.", retry
    (installed,) = observed("install")
    package = data["package"]
    starts = [e for e in observed("implement") if e["item"] == "client"]
    gate = root["issues"]["client"]["gates"]["library"]
    release = gate["release"]
    if (
        data["before_release"]["status"] != "waiting"
        or steps[7]["issues"]["client"]["status"] != "waiting"
        or gate["condition"] != "release"
        or gate["merge"] != head
        or release["merge"] != head
        or release["installed"] is not True
        or release["contains_change"] is not True
        or release["version"] != "1.4.2"
        or "release" in data["before_release"]["gates"]["library"]
        or events.index(installed) < boundaries[7]
        or installed["merge"] != head
        or package["merge"] != head
        or installed["digest"] != sha256(package["contents"].encode()).hexdigest()
        or package["contents"].splitlines() != ["alpha", "beta", "gamma", "help", "version"]
        or len(starts) != 1
        or events.index(starts[0]) <= events.index(installed)
        or len(data["resumes"]) != 2
        or data["resumes"][0] != data["resumes"][1]
    ):
        return "failed", "Missing exact package or incorrect client release.", retry
    return (
        "passed",
        "One controlled run, five Jira keys, three reviewed PRs and one verified package install.",
        "No live credit.",
    )
