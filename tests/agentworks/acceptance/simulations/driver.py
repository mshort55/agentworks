# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Reopen service observations without starting any workflows."""

from collections import Counter


def run(check, shared):
    if check["scope"] == "journey":
        from . import journey

        return journey.run()
    from .fixtures import gather

    return gather(check, shared)


def review(check, data):
    if check["scope"] == "journey":
        from . import journey

        return journey.review(check, data)
    retry = "bin/verify-agentworks run --check " + check["id"]
    cases = data["variants"]
    if [v["fixture"] for v in cases] != check["fixtures"]:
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
