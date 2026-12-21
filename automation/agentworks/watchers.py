"""Only the private repository is read while looking for eligible watches."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .contracts import load_record
from .github import api

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .contracts import JsonObject
    from .github import Repository


def eligible(record: JsonObject) -> bool:
    return record.get("stage") in ("checks", "check-cleanup") and record["status"] in (
        "queued",
        "running",
    )


def runs(
    repo: Repository, *, include_validations: bool = False
) -> Iterator[tuple[str, JsonObject]]:
    tree = api(repo.root + "/git/trees/" + repo.branch + "?recursive=1")
    if tree.get("truncated"):
        raise ValueError("Incomplete private watch list")
    for item in tree["tree"]:
        path = item["path"]
        if re.fullmatch(r"runs/[0-9a-f]{64}\.json", path) or (
            include_validations and re.fullmatch(r"validations/[0-9a-f]{64}\.json", path)
        ):
            yield path, load_record(repo.read(path)[0])


def watches(repo: Repository) -> Iterator[tuple[str, JsonObject]]:
    for path, record in runs(repo):
        for watch in targets(record):
            yield path, watch


def targets(record: JsonObject) -> Iterator[JsonObject]:
    if eligible(record):
        yield record
    if "issues" not in record or record["stage"] != "delivery":
        return
    from .dependencies import pending

    active: dict[str, JsonObject] = {}
    for identity, issue in record.get("issues", {}).items():
        if eligible(issue):
            active[issue["draft"]["pr"]] = dict(issue, portfolio_id=identity)
    for _, identity, url in pending(record):
        issue = record["issues"][identity]
        draft = dict(issue["draft"], pr=url)
        active.setdefault(
            url,
            dict(
                issue,
                draft=draft,
                portfolio_id=identity,
                replacement_watch=url != issue["draft"]["pr"],
            ),
        )
    yield from active.values()


def schedule(repo: Repository) -> None:
    """Recheck after a change, including a concurrent first or last watch."""
    from . import readiness

    url = repo.root + "/actions/workflows/agentworks-watch.yml"
    while True:
        desired = "active" if readiness.waiting(repo) or any(watches(repo)) else "disabled_manually"
        if api(url)["state"] == desired:
            return
        api(url + ("/enable" if desired == "active" else "/disable"), "PUT")
        if api(url)["state"] != desired:
            raise ValueError("Inspect the private watch workflow")
