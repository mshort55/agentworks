"""Read the expected selection created in the disposable verifier checkout."""

import json
from pathlib import Path
from typing import TypedDict


class SkillInputs(TypedDict):
    roles: dict[str, str]
    worker: list[str]
    files: dict[str, str]


def expected() -> SkillInputs:
    return json.loads(Path(__file__).with_name("skill-inputs.json").read_bytes())


def role(name: str) -> str:
    return expected()["roles"][name]
