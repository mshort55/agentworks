"""A setup request and two independently claimed jobs per installation attempt."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .contracts import is_object, load_record

if TYPE_CHECKING:
    from .contracts import JsonObject
    from .gateway import Workspace
    from .github import Repository
import json
import re
import subprocess
import time
import uuid
from hashlib import sha256

from . import hosted, ownership, permissions, sandbox, watchers
from .hosted import require

CURRENT = "setup/current.json"


def latest(repo: Repository) -> tuple[JsonObject, str | None]:
    data, sha = repo.read(CURRENT)
    if not data:
        return {}, sha
    request = load_record(data)
    fields = {"version", "operation", "installation", "release", "access", "execution", "controls"}
    require(
        set(request) == fields
        and request["version"] == 2
        and request["operation"] == "setup"
        and permissions.digest(request["controls"])
        and re.fullmatch("[a-f0-9]{32}", request["execution"])
        and re.fullmatch("[a-f0-9]{64}", request["release"])
        and re.fullmatch("[a-f0-9]{64}", request["access"]),
        "evidence",
    )
    return request, sha


def renewal(repo: Repository, request: JsonObject, failed: JsonObject | None = None) -> str:
    original = request["execution"]
    path = f"setup/renewals/{original}.json"
    raw, sha = repo.read(path)
    prior = json.loads(raw or "[]")
    require(
        isinstance(prior, list) and all(re.fullmatch("[a-f0-9]{32}", key) for key in prior),
        "evidence",
    )
    key = sha256(f"renew:{original}:{len(prior)}".encode()).hexdigest()[:32]
    if failed:
        require(key == failed, "evidence")
        repo.put(path, json.dumps(prior + [key]).encode(), sha)
    return key


def waiting(repo: Repository) -> bool:
    request, _ = latest(repo)
    if not request:
        return False
    key = request["execution"]
    first = repo.read(f"setup/{key}.json")[0]
    return (
        first
        and json.loads(first)["state"] == "observed"
        and not repo.read(f"setup/{renewal(repo, request)}.json")[0]
    )


def start(
    repo: Repository,
    info: JsonObject,
    config: JsonObject,
    request: JsonObject | None,
    binding: JsonObject,
) -> None:
    """Claim the probe before registering the worker. Old pushes and early ticks cannot obtain access."""
    current, _ = latest(repo)
    if not current or (request and current != request):
        return
    key = current["execution"]
    require(
        current["installation"] == config["installation"]
        and current["release"] == binding["release"]
        and load_record(repo.read(f"requests/{key}.json")[0]) == current,
        "workflow",
    )
    result = hosted.report()
    hosted.installation(repo, info, config, current["release"], result)
    if not request:
        first = hosted.receipt(repo, config, result.copy(), key)
        if first["state"] != "observed" or time.time() <= first["proof"]["expires"]:
            return
        if binding["attempt"].split("/")[0] == first["proof"]["attempt"].split("/")[0]:
            return
        key = renewal(repo, current)
    claim = f"setup/claims/{key}.json"
    if repo.read(claim)[0] or repo.read(f"setup/{key}.json")[0]:
        return
    repo.put(claim, json.dumps(binding).encode())
    hosted.coordinate(repo, info, config, key, binding, current["controls"])
    watchers.schedule(repo)
    progress(repo, status(repo, config, result, current))


def progress(repo: Repository, checked: JsonObject) -> None:
    path = f"setup/attempts/{checked['execution']}.json"
    previous, sha = repo.read(path)
    data = json.dumps(checked).encode()
    if previous != data:
        repo.put(path, data, sha)


def dispatch(repo: Repository, current: JsonObject) -> None:
    key = f"requests/{current['execution']}.json"
    content = json.dumps(current).encode()
    try:
        repo.put(key, content)
    except RuntimeError:
        require(
            repo.read(key)[0] == content and repo.read(f"setup/{current['execution']}.json")[0],
            "workflow",
        )


def cleanup(workspace: Workspace, job: JsonObject, *, plan: bool = False) -> None:
    """Reconcile only a marked read-only worker belonging to this execution."""
    saved = job["cleanup"]
    proof = job["proof"]
    saved.update(sandbox="uncertain", access="uncertain")
    try:
        (worker,) = ownership.reservations(workspace.config, proof["execution"])
        name = worker["name"]
        if (
            proof.get("sandbox", name) != name
            or worker["role"] != "read-only"
            or not worker["attempted"]
        ):
            return
        if plan:
            if sandbox.get(workspace, name) is not None:
                return
        else:
            sandbox.remove(workspace, name)
        saved.update(sandbox="removed", access="removed")
    except (hosted.Blocked, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return


def reconcile(repo: Repository, workspace: Workspace, checked: JsonObject) -> bool:
    key = checked["proof"]["execution"]
    path = f"setup/{key}.json"
    data, sha = repo.read(path)
    job = load_record(data)
    require(job["proof"] == checked["proof"], "evidence")
    cleanup(workspace, job)
    if "uncertain" in job["cleanup"].values():
        return False
    if not all(k in job["proof"] for k in ("worker", "shell", "login", "mcp")):
        return False
    job.pop("blocker")
    job["capabilities"]["github"] = "observed"
    job.update(
        state="observed",
        responsible="actions",
        next_action="Inspect both hosted probes.",
        action="wait",
        first_incomplete="renewal",
        reason="expiry",
    )
    repo.put(path, json.dumps(job).encode(), sha)
    watchers.schedule(repo)
    return True


def interrupted_probe(
    repo: Repository, workspace: Workspace, current: JsonObject, key: str, plan: bool
) -> bool:
    """A missing receipt alone cannot retire an Actions claim."""
    config = workspace.config
    from .github import api
    from .provision import WORKFLOWS

    raw = repo.read(f"setup/claims/{key}.json")[0]
    if not raw:
        return False
    claim = load_record(raw)
    event = "push" if key == current["execution"] else "schedule"
    require(
        claim["event"] == event
        and claim["workflow"] == WORKFLOWS[event]
        and claim["release"] == current["release"]
        and claim["installation"] == current["installation"]
        and re.fullmatch(r"[1-9]\d*/attempts/[1-9]\d*", claim["attempt"])
        and re.fullmatch("[a-f0-9]{40}", claim["revision"]),
        "evidence",
    )
    job = api(repo.root + "/actions/runs/" + claim["attempt"])
    require(
        f"{job['id']}/attempts/{job['run_attempt']}" == claim["attempt"]
        and job["head_sha"] == claim["revision"]
        and job["head_branch"] == repo.branch
        and job["event"] == event
        and job["path"] == WORKFLOWS[event]
        and job["repository"]["id"] == config["repository_id"]
        and all(
            job[k]["id"] == config["owner_id"] and job[k]["login"] == repo.owner
            for k in ("actor", "triggering_actor")
        ),
        "workflow",
    )
    if job["status"] != "completed" or repo.read(f"setup/{key}.json")[0]:
        return False
    require(job["conclusion"] in ("cancelled", "failure", "timed_out"), "evidence")
    # Launch requires both an indexed reservation and a persisted attempt.
    try:
        reserved = ownership.reservations(config, key)
    except (ValueError, KeyError, TypeError):
        raise hosted.Blocked("cleanup") from None
    if not reserved or (
        len(reserved) == 1 and reserved[0]["role"] == "read-only" and not reserved[0]["attempted"]
    ):
        return True
    stopped = dict(proof=dict(claim, execution=key), cleanup={})
    cleanup(workspace, stopped, plan=plan)
    require(stopped["cleanup"] == dict(access="removed", sandbox="removed"), "cleanup")
    return True


def inspect(
    repo: Repository,
    config: JsonObject,
    result: JsonObject,
    access: str,
    plan: bool,
    workspace: Workspace,
) -> JsonObject:
    current, sha = latest(repo)
    scope = dict(
        version=2,
        operation="setup",
        installation=config["installation"],
        release=result["release"],
        access=access,
    )
    checks, evidence = permissions.inspect(repo, config, result["release"])
    if not all(checks[key]["status"] == "verified" for key in permissions.PROBE):
        result["checks"] = checks
        result["capabilities"].update(validation="blocked", delivery="blocked")
        hosted.block(result, "qualification")
        return result
    scope["controls"] = sandbox.digest(evidence["scope"])
    matched = current and current == dict(scope, execution=current["execution"])
    if matched:
        raw = repo.read(f"requests/{current['execution']}.json")[0]
        if not raw:
            checked = status(repo, config, result, current)
            require(checked["state"] == "pending", "evidence")
            if plan:
                checked.update(
                    action="command",
                    next_action="agentworks setup --json",
                    responsible="developer",
                    reason="missing-request",
                )
                return checked
            progress(repo, checked)
            dispatch(repo, current)
            return status(repo, config, result, current)
        require(load_record(raw) == current, "evidence")
        checked = status(repo, config, result, current)
        if checked["first_incomplete"] in ("probe", "renewal"):
            key = renewal(repo, current) if checked["jobs"] else current["execution"]
            if interrupted_probe(repo, workspace, current, key, plan):
                if plan:
                    checked.update(
                        action="command",
                        reason="interrupted",
                        responsible="developer",
                        next_action="agentworks setup --json",
                    )
                    return checked
                # Replace only the stopped claim via the same conditional writes as a failed probe.
                checked.update(state="blocked", reason="interrupted", proof=dict(execution=key))
            elif not plan and checked["jobs"]:
                watchers.schedule(repo)
        if not plan and checked.get("blocker") == "cleanup":
            if reconcile(repo, workspace, checked):
                checked = status(repo, config, result, current)
                progress(repo, checked)
            return checked
        if plan or checked["state"] != "blocked" or checked.get("blocker") == "qualification":
            return checked
        if checked.get("jobs"):
            # Only the renewal failed. Retain the first read and all earlier failures.
            renewal(repo, current, failed=checked["proof"]["execution"])
            watchers.schedule(repo)
            checked = status(repo, config, result, current)
            progress(repo, checked)
            return checked
    if plan:
        result.update(
            state="planned",
            responsible="developer",
            next_action="agentworks setup --json",
            first_incomplete="probe",
            reason="stale" if current else "unrun",
            action="command",
        )
        return result
    current = dict(scope, execution=uuid.uuid4().hex)
    content = json.dumps(current).encode()
    repo.put(CURRENT, content, sha)
    progress(repo, status(repo, config, result, current))
    dispatch(repo, current)
    return status(repo, config, result, current)


def status(
    repo: Repository, config: JsonObject, result: JsonObject, current: JsonObject
) -> JsonObject:
    execution = current["execution"]
    first = hosted.receipt(repo, config, result.copy(), execution)
    link = f"https://github.com/{repo.name}/blob/{repo.branch}/setup/attempts/{execution}.json"
    report = dict(
        first,
        capabilities=first["capabilities"].copy(),
        warnings=result["warnings"].copy(),
        link=link,
        jobs=[],
        laptop_offline="unobserved",
        attempt=execution,
        version=current["version"],
        access_review=current["access"],
    )
    report["capabilities"].update(targets="pending", demonstrated_writes="unproven")
    report["usage"] = dict(
        probe_seconds=0, watches=f"https://github.com/{repo.name}/tree/{repo.branch}/usage"
    )
    for key in (execution, renewal(repo, current)):
        job = first if key == execution else hosted.receipt(repo, config, result.copy(), key)
        if job["state"] == "blocked":
            return dict(job, execution=execution, attempt=execution, link=link, jobs=report["jobs"])
        if job["state"] == "pending":
            if key != execution:
                report.update(
                    responsible="actions",
                    first_incomplete="renewal",
                    action="wait",
                    reason="expiry",
                    next_action="Wait for a fresh job after the first credential expires.",
                )
            return report
        proof = job["proof"]
        require(sandbox.digest(proof["scope"]) == current.get("controls"), "evidence")
        report["usage"]["probe_seconds"] += proof["seconds"]
        report["jobs"].append(
            dict(
                attempt=proof["attempt"],
                access=proof["access"],
                expires=proof["expires"],
                seconds=proof["seconds"],
                cleanup=job["cleanup"],
                link=job["link"],
            )
        )
    one, two = report["jobs"]
    require(
        one["expires"] < two["access"]
        and one["attempt"].split("/")[0] != two["attempt"].split("/")[0],
        "evidence",
    )
    qualify(repo, config, report)
    return report


def qualify(repo: Repository, config: JsonObject, report: JsonObject) -> None:
    checks, evidence = permissions.inspect(repo, config, report["release"])
    report["checks"] = checks
    bound = evidence.get("scope") == report["proof"]["scope"]
    # A second hosted attempt alone says nothing about the laptop's connection.
    offline = evidence.get("offline")
    second = report["jobs"][1]
    if (
        bound
        and is_object(offline)
        and set(offline) == {"execution", "attempt", "start", "end", "readback"}
        and offline["execution"] == report["execution"]
        and offline["attempt"] == second["attempt"]
        and type(offline["start"]) is type(offline["end"]) is int
        and 0
        < offline["start"]
        <= second["access"]
        < second["access"] + second["seconds"]
        <= offline["end"]
        <= time.time()
        and permissions.digest(offline["readback"])
    ):
        report.update(laptop_offline="observed", offline_observation=offline)
    validation = bound and all(checks[k]["status"] == "verified" for k in permissions.COMMON)
    delivery = validation and all(checks[k]["status"] == "verified" for k in permissions.DELIVERY)
    remedy = hosted.REMEDIES["qualification"]
    report["capabilities"].update(
        validation="available" if validation else "blocked",
        delivery="ready" if delivery else "blocked",
        targets="pending",
    )
    for name, available in (("validation", validation), ("delivery", delivery)):
        checks[name] = dict(
            status=report["capabilities"][name],
            responsible="developer" if available else "administrator",
            next_action="Select approved files and targets." if available else remedy,
            proof=list(permissions.COMMON if name == "validation" else permissions.DELIVERY),
        )
    if not validation:
        hosted.block(report, "qualification")
    elif not delivery:
        report.update(
            state="validation",
            responsible="administrator",
            action="decision",
            first_incomplete="delivery",
            reason="qualification",
            next_action=remedy,
        )
    else:
        report.update(
            state="ready",
            responsible="developer",
            action="command",
            first_incomplete="targets",
            reason="pending",
            next_action="Ready for first submission. Select targets for verification.",
        )


def verify(repo: Repository, config: JsonObject, pin: str, *, delivery: bool = True) -> None:
    """Check the current attempt and independently matched controls on both sides of dispatch."""
    current, _ = latest(repo)
    require(
        current and current["installation"] == config["installation"] and current["release"] == pin,
        "installation",
    )
    require(
        current == load_record(repo.read(f"requests/{current['execution']}.json")[0]), "evidence"
    )
    result = hosted.report()
    hosted.installation(repo, repo.verify(), config, pin, result)
    ready = status(repo, config, result, current)["capabilities"]
    require(
        ready["validation"] == "available" and (not delivery or ready["delivery"] == "ready"),
        "qualification",
    )


MENTION = "setup/mention.json"


def notify(repo: Repository, result: JsonObject, opt_in: bool) -> JsonObject:
    status = result["notification"] = dict(
        post="skipped",
        closure="skipped",
        receipt="unverified",
        settings="https://github.com/settings/notifications",
        retest="agentworks setup --test-mention",
    )
    try:
        raw, sha = repo.read(MENTION)
        if opt_in and result["state"] != "blocked" and raw:
            previous = load_record(raw)
            event = previous["execution"]
            require(re.fullmatch("[0-9a-f]{32}", event), "evidence")
            saved = load_record(repo.read(f"setup/mentions/{event}.json")[0] or "{}")
            if (
                saved.get("post") not in ("verified", "denied")
                or saved.get("closure") != "verified"
            ):
                # Spend this opt-in on the outstanding event. Only Actions may repair closure.
                opt_in = False
                if not repo.read(f"requests/{event}.json")[0] and not saved:
                    repo.create_once(f"requests/{event}.json", raw)
                else:
                    check = dict(
                        operation="reconcile-mention",
                        execution=uuid.uuid4().hex,
                        release=result["release"],
                        setup=result["execution"],
                        previous=event,
                    )
                    repo.put(f"requests/{check['execution']}.json", json.dumps(check).encode())
        if opt_in and result["state"] != "blocked":
            event = uuid.uuid4().hex
            request = dict(
                operation="test-mention",
                execution=event,
                release=result["release"],
                setup=result["execution"],
            )
            raw = json.dumps(request).encode()
            repo.put(MENTION, raw, sha)
            repo.put(f"requests/{event}.json", raw)
        if raw:
            event = load_record(raw)["execution"]
            require(re.fullmatch("[0-9a-f]{32}", event), "evidence")
            data = repo.read(f"setup/mentions/{event}.json")[0]
            saved = json.loads(data or "{}")
            for field in ("post", "closure"):
                value = saved.get(field, "pending")
                require(value in ("uncertain", "pending", "denied", "verified"), "evidence")
                status[field] = value
            if type(saved.get("number")) is int:
                status["link"] = f"https://github.com/{repo.name}/issues/{saved['number']}"
    except (hosted.Blocked, RuntimeError, TypeError, KeyError, ValueError, OSError):
        status.update(post="uncertain", closure="uncertain")
    return result


def mention(repo: Repository, request: JsonObject, pin: str) -> None:
    from . import notifications

    current, _ = latest(repo)
    if (
        not current
        or request["setup"] != current["execution"]
        or pin != request["release"]
        or pin != current["release"]
    ):
        return
    saved = load_record(repo.read(MENTION)[0])
    if request["operation"] == "reconcile-mention":
        if saved["execution"] == request["previous"] and re.fullmatch(
            "[0-9a-f]{32}", saved["execution"]
        ):
            notifications.test_mention(repo, saved, reconcile=True)
    elif saved == request:
        notifications.test_mention(repo, request)
