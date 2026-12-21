"""Read the expected selection created in the disposable verifier checkout."""

import json
from pathlib import Path


def expected():
    return json.loads(Path(__file__).with_name("skill-inputs.json").read_bytes())


def role(name):
    return expected()["roles"][name]
