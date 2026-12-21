"""Describe the next action from explicit capabilities without probing a client."""

import json
import sys
from collections.abc import Iterable


def recommend(
    intent: str,
    skills: Iterable[str] = (),
    verified: bool = False,
    cli: bool = False,
    hosted: bool = False,
) -> str:
    installed = set(skills)
    if intent == "plan":
        for name in ("grill-with-docs", "to-spec", "prototype"):
            if name == "grill-with-docs" and not {"grilling", "domain-modeling"} <= installed:
                continue
            if name in installed:
                return f"Consider $agentworks:{name} before approving a delivery plan."
        return "Write a local plan with agreed scope and testing seams."
    if intent == "onboard":
        if "agentworks-setup" in installed:
            return "Use $agentworks:agentworks-setup for gaps. Approve the combined local diff."
        return "Reuse shared team instructions or restore the onboarding skill."
    if intent == "status":
        if cli is True:
            return "Read agentworks status for the existing run. Keep the original receipt."
        return "Restore the installed CLI to inspect the existing run."
    if intent not in ("guided", "automated"):
        raise ValueError("Choose plan, onboard, guided, automated or status.")
    if verified is not True:
        return "Delivery needs verified private inputs. Restore the reviewed installation or continue planning."
    if intent == "guided":
        if "agentworks-guided" not in installed:
            return "Restore the Guided plugin entry for local delivery."
        return "Use $agentworks:agentworks-guided locally. Approve work and each PR publication separately."
    if cli is not True:
        return "Restore the installed agentworks CLI before Automated delivery."
    if hosted is not True:
        return "Review agentworks setup --plan and confirm storage and transfer permission before hosted setup."
    entry = "agentworks submit"
    if "agentworks-automated" in installed:
        entry += " or $agentworks:agentworks-automated submit"
    return f"With an approved plan, {entry} authorizes unattended implementation, publication and review."


if __name__ == "__main__":
    print(recommend(**json.load(sys.stdin)))
