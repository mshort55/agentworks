"""Synthetic inputs for use in disposable checkouts only."""

from pathlib import Path
from secrets import token_hex


def plant_markers(checkout: Path) -> dict[str, bytes]:
    markers = {
        "fleet-dependencies.json": token_hex(24).encode("ascii"),
        ".build/skills/private/SKILL.md": token_hex(24).encode("ascii"),
        ".scratch/plan.md": token_hex(24).encode("ascii"),
    }
    for name, marker in markers.items():
        path = checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(marker)
    return markers
