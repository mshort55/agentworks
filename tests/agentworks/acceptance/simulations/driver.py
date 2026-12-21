"""Reopen service observations without starting any workflows."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject

    from ..records import Assessment, Check, Observation, Shared


def run(check: Check, shared: Shared) -> JsonObject:
    if check["scope"] == "journey":
        from . import journey

        return journey.run()
    from .fixtures import gather

    return gather(check, shared)


def review(check: Check, data: Observation) -> Assessment:
    data = cast("JsonObject", data)
    if check["scope"] == "journey":
        from . import journey

        return journey.review(check, data)
    retry = "bin/verify-agentworks run --check " + check["id"]
    cases = data["variants"]
    expected = check.get("fixtures", [])
    observed = [v["fixture"] for v in cases]
    # A failed simulation can stop before later fixtures. Never credit a partial selection.
    if observed != expected and not (
        cases and "failure" in cases[-1] and observed == expected[: len(cases)]
    ):
        return "missing", "Incomplete fixture selection.", retry
    for v in cases:
        if "failure" in v:
            failure = v["failure"]
            state = "failed" if failure["kind"] == "AssertionError" else "blocked"
            return state, f"{v['fixture']} {failure['kind']} at {failure['source']}", retry
        if "events" in v and Counter(e["operation"] for e in v["events"]) != v["counts"]:
            return "conflicting", "Service history disagrees with operation counts.", retry
    from . import proof, setup

    if cases:
        verify = {
            "setup": setup.verify,
            "interaction": proof.interactions,
            "original": proof.original,
        }[check["scope"]]
        result = verify(check["id"], cases)
        if result is False:
            return "failed", "Controlled records contradict " + check["expected"], retry
        if result is True:
            return (
                "passed",
                "Controlled services only. " + check["expected"],
                "No live or human credit.",
            )
    support = ", ".join(v["fixture"].split(".test_")[1].replace("_", " ") for v in cases)
    return (
        "partial" if cases else "unrun",
        "Controlled observations only. " + support
        if cases
        else "Needs a controlled agent session.",
        "Use simulations.md in isolation. List --group "
        + check["group"]
        + " for preceding steps. "
        + check["action"]
        + " "
        + check["proof"],
    )
