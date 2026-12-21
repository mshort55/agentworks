"""Synthetic inputs for use in disposable checkouts only."""

from pathlib import Path


def plant_markers(checkout: Path) -> dict[str, bytes]:
    markers = {
        "fleet-dependencies.json": b"synthetic-local-pin",
        ".build/skills/private/SKILL.md": b"synthetic-private-skill",
        ".scratch/plan.md": b"synthetic-private-plan",
    }
    for name, marker in markers.items():
        path = checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(marker)
    return markers
