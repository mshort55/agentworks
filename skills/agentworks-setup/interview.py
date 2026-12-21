"""Form one interview and a read-only combined preview from supplied facts."""

import difflib
import json
import sys
from collections.abc import Collection, Mapping, Sequence
from typing import TypedDict


class Interview(TypedDict):
    questions: dict[str, str]
    preview: str


QUESTIONS = {
    "build": "Which build command and working directory should teammates use?",
    "lint": "Which lint or formatting checks are required?",
    "test": "Which tests are required, and how do you target one behavior?",
    "review": "Which review commands, CI checks and approvals are required?",
    "tracker": "Where do specs, tickets and private planning notes belong?",
    "triage": "Which tracker labels correspond to the five triage roles?",
    "domain": "Which glossary and decision records should contributors consult?",
    "project": "Which Jira project applies to this repository, or is there no default?",
    "components": "Which Jira components apply, or should there be no default?",
}


def interview(
    *,
    known: Collection[str] = (),
    conflicts: Collection[str] = (),
    changes: Mapping[str, Sequence[str]] | None = None,
    approved_preview: str | None = None,
) -> Interview:
    unknown = (set(known) | set(conflicts)) - QUESTIONS.keys()
    if unknown:
        raise ValueError("Unknown interview fields")
    questions = {
        field: prompt
        for field, prompt in QUESTIONS.items()
        if field not in known or field in conflicts
    }
    if questions:
        return {"questions": questions, "preview": ""}
    sections: list[str] = []
    for path, (before, after) in sorted((changes or {}).items()):
        if before == after:
            continue
        sections.extend(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile="a/" + path,
                tofile="b/" + path,
            )
        )
    preview = "".join(
        s if s.endswith("\n") else s + "\n\\ No newline at end of file\n" for s in sections
    )
    if approved_preview is not None:
        if not preview or approved_preview != preview:
            return {"questions": {}, "preview": "No edits approved. Leave the checkout unchanged."}
        return {
            "questions": {},
            "preview": "Preview matches. Verify the branch and files before editing.",
        }
    return {"questions": {}, "preview": preview}


if __name__ == "__main__":
    result = interview(**json.load(sys.stdin))
    for field, question in result["questions"].items():
        print(field, question)
    if not result["questions"]:
        print(result["preview"] or "No changes proposed.\n", end="")
