"""Controlled observations only. No live access from the catalog."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, cast

from . import repeat
from .claims import SCENARIOS

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject

    from ..records import Assessment, Check, Observation, Shared


def run(check: Check, shared: Shared) -> JsonObject:
    if check["mode"] == "simulation":
        return repeat.run(shared)
    if "sample" not in shared:
        from .rehearse import Laptops, journey

        with tempfile.TemporaryDirectory() as directory:
            shared["sample"] = journey(Laptops(Path(directory)))
    return dict(
        real=["bin/verify-agentworks", "Guided resume helper", "v1 Python and JavaScript tests"],
        simulated=["GitHub", "Actions", "Jira MCP", "approvals", "changes", "reviews", "setup"],
        run="trial",
        fixture="v1",
        request=check["action"],
        pending=check["proof"],
        **shared["sample"],
    )


def review(check: Check, observation: Observation) -> Assessment:
    observation = cast("JsonObject", observation)
    if check["mode"] == "simulation":
        return repeat.review(observation)
    d = observation
    c = d["competition"]
    retry = "Rehearse with bin/verify-agentworks run --check " + check["id"]
    if (
        sorted(item["state"] for item in c["race"]) != ["inspect-only", "reserved"]
        or any(
            item["state"] != "blocked"
            for item in (
                d["takeover"],
                d["stale"],
                c["late"],
                c["no_proof"],
                c["wrong_scope"],
                c["late_lead"],
                c["conflict"],
                c["stale"],
            )
        )
        or c["lost"]["exit"] != 75
        or c["lost"]["reply"]
        or c["conflict_writes"]
        or c["lost"]["writes"] != ["Jira MCP create_issue LAB-7"]
        or len(c["retained"]) != 1
        or c["recovered"]["reservation"]["assignments"]["guided-api"]["issue"]
        != c["retained"][0]["key"]
    ):
        return (
            "failed",
            "Rehearsal failed to protect the original writer or recover one issue",
            retry,
        )
    if (
        len(d["before"]) != 1
        or d["before"] != d["after"]
        or d["resume"]["next"] != "pair"
        or d["resume"]["head"] != d["after"][0]["head"]["sha"]
    ):
        return "failed", "Guided resume changed or lost the original PR", retry
    if d["released"]["state"] != "updated":
        return "blocked", "Inspect unresolved rehearsal assignments", retry
    assignments = d["released"]["reservation"]["assignments"]
    for scenario in SCENARIOS:
        claim = assignments[scenario]
        tests = d["tests"][scenario]
        matches = [pr for pr in d["retained"]["prs"] if pr["html_url"] == claim["pr"]]
        if (
            claim["state"] != "verified"
            or len(matches) != 1
            or tests["red"] != 1
            or tests["green"]
            or matches[0]["head"]["ref"] != claim["branch"]
        ):
            return "failed", "Incomplete rehearsal for " + scenario, retry
        if claim["head"] != matches[0]["head"]["sha"]:
            return "stale", "Changed head for " + scenario, retry
    return (
        "unrun",
        "Rehearsal only. Four fixture changes and reservation recovery observed.",
        "After qualification and separate live permission, collect " + check["proof"],
    )
