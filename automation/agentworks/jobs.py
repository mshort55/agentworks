"""Check job provenance and the managed release before worker access."""

from __future__ import annotations

from typing import TYPE_CHECKING, NotRequired, TypedDict

from .contracts import is_object

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .contracts import JsonObject
import json
import os
import re
import subprocess
import time
from contextlib import ExitStack, contextmanager
from threading import Lock

from . import hosted, release
from .github import TOKENS, Repository, api
from .hosted import require
from .provision import WORKFLOWS


def access(repo: Repository, config: JsonObject, pin: str) -> None:
    """Use read-only metadata access only where the repository token lacks visibility."""
    from .installation import permissions

    actor = api("user", audit=True)
    require(
        actor["id"] == config["owner_id"]
        and actor["login"] == repo.owner
        and actor["type"] == "User",
        "access",
    )
    permissions(repo, audit=True)
    require(repo.protected("AGENTWORKS_RELEASE_SHA256") == pin, "installation")
    root = repo.root + "/environments/agentworks-worker"
    environment = api(root, audit=True)
    require(
        environment["name"] == "agentworks-worker"
        and environment["can_admins_bypass"] is False
        and environment["deployment_branch_policy"]
        == dict(protected_branches=False, custom_branch_policies=True),
        "access",
    )
    policies = api(root + "/deployment-branch-policies", audit=True)
    require(policies["total_count"] == len(policies["branch_policies"]) == 1, "access")
    (rule,) = policies["branch_policies"]
    require(rule["name"] == repo.branch and rule["type"] == "branch", "access")
    app_review(repo, config, pin)


def app_review(repo: Repository, config: JsonObject, pin: str) -> None:
    from .openshell import unique

    # GitHub does not provide an exhaustive owner installation list to github.token.
    # Bind the owner's separate, expiring review to the protected environment.
    try:
        review = json.loads(repo.protected("AGENTWORKS_APP_REVIEW"), object_pairs_hook=unique)
    except ValueError:
        raise hosted.Blocked("apps") from None
    now = time.time()
    require(
        is_object(review)
        and set(review) == {"owner", "repository", "release", "reviewed", "expires", "writers"}
        and review["owner"] == config["owner_id"]
        and review["repository"] == config["repository_id"]
        and review["release"] == pin
        and review["writers"] == []
        and type(review["reviewed"]) is type(review["expires"]) is int
        and 0 < review["reviewed"] <= now < review["expires"],
        "apps",
    )


def active_job(
    repo: Repository, config: JsonObject, commit: str, run: str, retry: str, event: str
) -> None:
    name = "coordinate"
    if event == "workflow_run":
        name = "record-interruption" if os.getenv("RECOVERY_FAILED") == "true" else "recover"
    require(os.environ["GITHUB_JOB"] == name, "workflow")
    root = repo.root + "/actions/runs/" + run
    current = api(root)
    require(
        current["id"] == int(run)
        and current["run_attempt"] == int(retry)
        and current["head_sha"] == commit
        and current["head_branch"] == repo.branch
        and current["event"] == event
        and current["status"] == "in_progress"
        and current["path"] == WORKFLOWS[event]
        and current["repository"]["id"] == config["repository_id"]
        and current["head_repository"]["id"] == config["repository_id"]
        and all(
            current[k]["id"] == config["owner_id"] and current[k]["login"] == repo.owner
            for k in ("actor", "triggering_actor")
        ),
        "workflow",
    )
    listing = api(root + "/attempts/" + retry + "/jobs")
    jobs = listing["jobs"]
    require(listing["total_count"] == len(jobs), "workflow")
    (job,) = [item for item in jobs if item["name"] == name]
    require(
        job["run_id"] == int(run)
        and job["run_attempt"] == int(retry)
        and job["head_sha"] == commit
        and job["status"] == "in_progress"
        and job["labels"] == ["ubuntu-24.04"]
        and job["runner_name"] == os.environ["RUNNER_NAME"],
        "workflow",
    )


def verify(repo: Repository, info: JsonObject, config: JsonObject, commit: str) -> JsonObject:
    env = os.environ
    event = env["GITHUB_EVENT_NAME"]
    run, retry = env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"]
    require(
        event in WORKFLOWS
        and re.fullmatch("[1-9][0-9]*", run)
        and re.fullmatch("[1-9][0-9]*", retry)
        and re.fullmatch("[a-f0-9]{40}", commit)
        and env["RUNNER_ENVIRONMENT"] == "github-hosted"
        and env["GITHUB_WORKFLOW_REF"] == f"{repo.name}/{WORKFLOWS[event]}@refs/heads/{repo.branch}"
        and config["branch"] == repo.branch
        and config["owner_id"] == info["owner"]["id"]
        and info["id"] == config["repository_id"]
        and info["permissions"]["push"] is True,
        "workflow",
    )
    if event == "schedule":
        require(env["APPROVED_SCHEDULE"] == "*/15 * * * *", "workflow")
    active_job(repo, config, commit, run, retry, event)
    require(
        subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == commit,
        "workflow",
    )
    from .installation import inventory

    files = release.bundle(config, installed=True)
    pin = release.pin(files)
    manifest = release.manifest(files)
    require(
        pin == env.get("AGENTWORKS_RELEASE_SHA256") and inventory(repo, manifest) == manifest,
        "installation",
    )
    from .installation import validate_config

    validate_config(config)
    access(repo, config, pin)
    return dict(
        revision=commit,
        attempt=f"{run}/attempts/{retry}",
        release=pin,
        installation=config["installation"],
        event=event,
        workflow=WORKFLOWS[event],
    )


# One installed process per job. Portfolio threads share its limited registration.


class ActiveJob(TypedDict):
    config: JsonObject
    binding: JsonObject
    stack: ExitStack
    registration: NotRequired[tuple[list[str], dict[str, str], float]]


_active: ActiveJob | None = None
_lock = Lock()


@contextmanager
def authorized(config: JsonObject, binding: JsonObject) -> Iterator[None]:
    global _active
    require(_active is None, "workflow")
    with ExitStack() as stack:
        if "managed" not in binding:
            binding = dict(
                binding, managed=release.manifest(release.bundle(config, installed=True))
            )
        _active = ActiveJob(config=config, binding=binding, stack=stack)
        try:
            yield
        finally:
            _active = None


def revalidate(*, writing: bool = False) -> None:
    if _active is None:
        raise hosted.Blocked("workflow")
    config, binding = _active["config"], _active["binding"]
    repo = Repository(config["owner"])
    info = repo.verify()
    require(
        info["id"] == config["repository_id"]
        and info["owner"]["id"] == config["owner_id"]
        and repo.branch == config["branch"],
        "workflow",
    )
    run, retry = binding["attempt"].split("/attempts/")
    active_job(repo, config, binding["revision"], run, retry, binding["event"])
    access(repo, config, binding["release"])
    from .installation import inventory

    if "runtime" in binding:
        require(
            binding["runtime"] in repo.protected("AGENTWORKS_RESTORE_SHA256").split(),
            "installation",
        )
    if writing or binding["task"] != "cancel":
        from . import permissions

        required = (
            permissions.COMMON
            if not writing and binding["task"] == "validate"
            else permissions.DELIVERY
        )
        permissions.require(repo, config, binding.get("runtime", binding["release"]), required)
    expected = binding["managed"]
    require(inventory(repo, expected) == expected, "installation")


def registration(config: JsonObject) -> tuple[list[str], dict[str, str], float]:
    with _lock:
        if _active is None:
            raise hosted.Blocked("workflow")
        require(config == _active["config"], "workflow")
        if "registration" not in _active:
            revalidate()
            session = hosted.registration(config, {})
            _active["registration"] = _active["stack"].enter_context(session)
        return _active["registration"]


def manual_merge(destination: str, record: JsonObject) -> bool:
    from . import targets

    try:
        targets.recheck(current(), record, destination)
        return True
    except ValueError:
        return False


def restored_environment() -> dict[str, str]:
    """Pass job credentials only to a verified restored coordinator."""
    return dict(os.environ, **TOKENS, AGENTWORKS_WORKER_CLIENT_SECRET=hosted.WORKER_SECRET or "")


def restoration(repo: Repository, record: JsonObject) -> JsonObject:
    if _active is None:
        raise hosted.Blocked("workflow")
    require(_active["binding"].get("run") == record["run"], "workflow")
    permitted = repo.protected("AGENTWORKS_RESTORE_SHA256").split()
    if not re.fullmatch("[a-f0-9]{64}", record["release"]) or record["release"] not in permitted:
        raise ValueError("Approve the original pinned runtime before Retry.")
    return dict(_active["binding"], runtime=record["release"])


def current() -> JsonObject:
    if _active is None or "registration" not in _active:
        raise hosted.Blocked("workflow")
    return _active["config"]


def restoring(pin: str) -> bool | None:
    return _active is not None and _active["binding"].get("runtime") == pin
