"""Coordinate the latest tested head under the shared PR writer claim."""

from __future__ import annotations

import json
import re
import subprocess
import time
from typing import TYPE_CHECKING

from . import delivery, followup, gateway, jobs, ownership, release, results, review, watchers
from .contracts import is_object, load_record

if TYPE_CHECKING:
    from collections.abc import Callable

    from observe import PROMOTE, Signal, seconds
    from observe import Source as Evidence

    from .contracts import Config, JsonObject
    from .gateway import Workspace
    from .github import Store

else:
    from .observe import PROMOTE, seconds
    from .observe import Source as Evidence


class Source(Evidence):
    def __init__(
        self, command: list[str], record: JsonObject, workspace: Workspace | None = None
    ) -> None:
        super().__init__(command, {"draft": record["draft"], "github": record["github"]})
        self.record = record
        self.workspace = workspace

    def fetch(self, path: str) -> JsonObject:
        response = self.api(path)
        if not is_object(response):
            raise ValueError("Invalid GitHub response")
        return response

    def write(self, operation: str, head: str, endpoint: str, body: object) -> None:
        from hashlib import sha256

        from . import roles

        workspace = self.workspace
        if workspace is None:
            raise ValueError("Missing writer workspace")
        sandbox = ownership.reserve(workspace, self.record["execution"], operation)
        scope = dict(
            kind=operation,
            target=self.draft["destination"],
            pr=self.draft["pr"],
            tested=head,
            endpoint=endpoint,
            body=sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(),
        )
        roles.authorize(self.record, scope)
        gateway.create(workspace, sandbox, operation)
        try:
            gateway.inspect(workspace, sandbox, operation)
            writer = Evidence(
                gateway.inside(workspace, sandbox), {"draft": self.draft, "github": self.owner}
            )
            writer.read(head)
            if operation == "promotion" and not jobs.manual_merge(scope["target"], self.record):
                raise ValueError("Check manual merge controls before promotion")
            roles.authorize(self.record, scope)
            writer.api(endpoint, body)
        finally:
            gateway.remove(workspace, sandbox)

    def notice(self, head: str, message: str) -> str:
        from .notifications import DISCLOSURE

        body = f"{DISCLOSURE}\n\n{message}\n\nCommit {head}"

        def existing() -> str | None:
            return next(
                (
                    row["html_url"]
                    for row in self.comments()
                    if row["user"]["login"] == self.owner and row["body"] == body
                ),
                None,
            )

        url = existing()
        if not url:
            self.read(head)
            self.write(
                "notice", head, self.root + "/issues/" + self.number + "/comments", dict(body=body)
            )
            url = existing()
        if not url:
            raise ValueError("Unverified discussion")
        return url


def block(record: JsonObject, reason: str, discussion: str | None = None) -> None:
    draft = record["draft"]
    record.update(
        status="waiting",
        blocker=dict(
            reason=reason,
            affected=[draft["key"]],
            discussion=discussion or draft["pr"],
            head=record["checks"]["head"],
            needed="Verify the issue and supply evidence before Resume",
        ),
    )


def concern(source: Source, record: JsonObject, reason: str) -> None:
    discussion = source.notice(record["checks"]["head"], reason)
    block(record, reason, discussion)


def rabbit(source: Source, record: JsonObject) -> bool | None:
    state = record["checks"]
    head, signal = state["head"], state["signal"]
    now = time.time()
    since = state.get("requested", state["since"])
    text = ""
    before = state.get("before")
    start = signal and (signal.get("start") or signal["at"])
    # A CheckRun keeps its ID as its title, conclusion and completion time change.
    if (
        signal
        and signal != before
        and not (before and "start" in signal and signal["id"] == before["id"])
        and start >= max(int(since), state.get("attempt_at", 0))
    ):
        state["attempt_at"] = start
        text = signal["description"].strip().lower()
    if "rate limit" in text or "rate-limit" in text:
        if state.get("rate_retry"):
            return concern(
                source, record, "CodeRabbit rate limit repeated. Please check the account."
            )
        retry = re.search(
            r"(?i)retry (?:at |after )?(\d{4}-\d\d-\d\dT[\d:]+Z)", signal["description"]
        )
        after = re.search(r"retry (?:in|after) (\d+) (second|minute|hour)", text)
        if retry:
            deadline = seconds(retry[1])
        elif after:
            deadline = (
                signal["at"] + int(after[1]) * {"second": 1, "minute": 60, "hour": 3600}[after[2]]
            )
        else:
            deadline = signal["at"] + 1800
        state.setdefault("rate_deadline", deadline)
    elif text and "skip" not in text:
        state.pop("rate_deadline", None)
    # GitHub can stop returning the rate-limit signal before the retry is due.
    if "rate_deadline" in state and not state.get("rate_retry"):
        if now >= state["rate_deadline"]:
            source.notice(head, "@coderabbitai review\n\nRetry after rate limit.")
            state.update(requested=now, before=signal, rate_retry=True)
        return
    if "in progress" in text or "reviewing" in text:
        if now >= start + 3600 and "delay" not in state:
            state["delay"] = source.notice(
                head, "CodeRabbit has been reviewing for an hour. Still watching."
            )
        return
    if not text or "skip" in text:
        if now >= since + 1800:
            if "requested" in state:
                return concern(
                    source, record, "CodeRabbit did not start. Please verify review availability."
                )
            source.notice(head, "@coderabbitai review")
            state.update(requested=now, before=signal)
        return

    if signal["state"] == "SUCCESS" and re.fullmatch(
        r"review completed(?: successfully)?[.!]?", text
    ):
        return True
    concern(source, record, "CodeRabbit completion unverified. Please inspect the latest review.")


def disconnected(
    source: Source, record: JsonObject, check: Signal, save: Callable[[], None]
) -> bool:
    url = check["url"] or ""
    path = "https://github.com/" + source.draft["destination"] + "/actions/runs/"
    job = re.fullmatch(re.escape(path) + r"[0-9]+/job/([0-9]+)", url)
    if (
        check["app"] != "github-actions"
        or not job
        or not re.search("runner.*(disconnect|lost communication)", check["description"], re.I)
    ):
        return False
    head = record["checks"]["head"]
    endpoint = source.root + "/actions/jobs/" + job[1]
    details = source.fetch(endpoint)
    if details["head_sha"] != head or any(
        step["name"] != "Set up job" and step["conclusion"] != "skipped"
        for step in details["steps"]
    ):
        return False
    retries = record["checks"]["retries"].setdefault(head + ":" + check["name"], [])
    if job[1] in retries:
        return True
    if len(retries) >= 3:
        concern(
            source,
            record,
            f"Runner disconnected. After three retries tests never ran. Check {url}.",
        )
        return True
    source.read(head)
    retries.append(job[1])
    save()
    source.write("rerun", head, endpoint + "/rerun", {})
    return True


def observe(source: Source, record: JsonObject, save: Callable[[], None]) -> str | None:
    state = record["checks"]
    head = state["head"]
    pr, manual, checks, signal = source.inspect(head)
    state.update(ci="pending", required=checks, signal=signal)
    for check in checks:
        if check["state"] in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED"):
            if disconnected(source, record, check, save):
                return
            state.update(failure=check, work={})
            return "ci"
    if not checks or any(c["state"] != "SUCCESS" for c in checks):
        if not pr["draft"] and "since" in state:
            rabbit(source, record)
        return
    state["ci"] = "passed"
    if pr["draft"]:
        if not manual or not jobs.manual_merge(source.draft["destination"], record):
            return block(
                record,
                "Cannot verify manual merge after promotion. Check queue, bots and auto-merge.",
            )
        state.update(before=signal, since=time.time())
        save()
        current, still_manual, latest, prior = source.inspect(head)
        if (
            not current["draft"]
            or not still_manual
            or not jobs.manual_merge(source.draft["destination"], record)
        ):
            return block(record, "Recheck manual merge before promotion.")
        if (
            not latest
            or any(c["state"] != "SUCCESS" for c in latest)
            or {c["name"] for c in checks} != {c["name"] for c in latest}
            or signal != prior
        ):
            return
        source.write(
            "promotion", head, "graphql", dict(query=PROMOTE, variables=dict(id=pr["node_id"]))
        )
        if source.read(head)["draft"]:
            raise ValueError("Promotion unverified")
        return observe(source, record, save)
    if "since" not in state:
        return block(record, "Confirm the promotion time and previous CodeRabbit attempt")
    if rabbit(source, record):
        since = state.get("requested", state["since"])
        feedback = source.feedback(pr, since)
        handled = state.get("handled", {})
        state["feedback"] = feedback
        state["work"] = {k: v for k, v in feedback.items() if handled.get(k) != v}
        if state["work"]:
            return "batch"
        latest, manual, ci, signal = source.inspect(head)
        if not manual or not jobs.manual_merge(source.draft["destination"], record):
            return block(record, "Confirm manual merge before final review.")
        if (
            not latest["draft"]
            and ci
            and {c["name"] for c in ci} == {c["name"] for c in checks}
            and all(c["state"] == "SUCCESS" for c in ci)
            and signal == state["signal"]
            and source.feedback(latest, since) == feedback
        ):
            return "handoff"


def recheck(
    workspace: Workspace,
    source: Source,
    record: JsonObject,
    files: dict[str, str],
    save: Callable[[], None],
) -> bool:
    state = record["checks"]
    head = state["recheck"] or source.fetch(source.root + "/pulls/" + source.number)["head"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", head):
        raise ValueError("Invalid head")
    source.read(head)
    if head == state["head"]:
        state.pop("recheck")
        return True
    if "sandbox" in state:
        gateway.remove(workspace, state.pop("sandbox"))
    sandbox = state["sandbox"] = ownership.reserve(workspace, record["execution"], "coding")
    state["recheck"] = head
    save()
    review.checkout(workspace, sandbox, dict(record["draft"], head=head))
    result = followup.invoke(
        workspace,
        record,
        files,
        save,
        "retest",
        """
Verify the developer's change at checks.recheck against the approved scope,
prior findings and current repository instructions. Run all required checks.
Do not edit, push or post. Wait if unresolved. Return key, start and tested
(both the exact PR head), and checks (command to passed).""",
    )
    if result is None:
        return False
    evidence = result["evidence"]
    results.only(evidence, "key", "start", "tested", "checks")
    results.tested(record, evidence)
    git = gateway.inside(workspace, sandbox) + ["git", "-C", "product"]
    if (
        head != evidence["start"]
        or head != evidence["tested"]
        or not set(record["item"]["required_checks"]) <= evidence["checks"].keys()
        or subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip() != head
        or subprocess.check_output(git + ["status", "--porcelain"])
    ):
        raise ValueError("Unverified developer fix")
    source.read(head)
    record["history"].append(dict(at=results.timestamp(), result=result))
    for field in (
        "before",
        "delay",
        "requested",
        "attempt_at",
        "rate_deadline",
        "feedback",
        "failure",
        "work",
        "handled",
        "recheck",
    ):
        state.pop(field, None)
    state.update(head=head, since=time.time())
    gateway.remove(workspace, sandbox)
    state.pop("sandbox")
    save()
    return True


def proceed(
    workspace: Workspace,
    source: Source,
    record: JsonObject,
    files: dict[str, str],
    save: Callable[[], None],
) -> None:
    state = record["checks"]
    if "sandbox" in state and not review.stopped(workspace, state["sandbox"]):
        state.pop("sandbox")
    if "recheck" in state and not recheck(workspace, source, record, files, save):
        return
    action = "publish-fix" if "pending" in state else observe(source, record, save)
    if not action:
        return
    if "sandbox" not in state:
        state["sandbox"] = ownership.reserve(workspace, record["execution"], "coding")
        save()
        review.checkout(
            workspace,
            state["sandbox"],
            dict(record["draft"], head=state["head"]),
            recover=action == "publish-fix",
        )
    if action == "handoff":
        return followup.handoff(workspace, record, files, save)
    if action != "publish-fix":
        goal = followup.BATCH if action == "batch" else followup.CI
        result = followup.invoke(workspace, record, files, save, action, followup.FIX + goal)
        if result is None:
            return
        problem = followup.correction(record, result)
        if problem:
            return concern(source, record, problem)
        record["history"].append(dict(at=results.timestamp(), result=result))
        pending = state["pending"]
        if pending["tested"] != state["head"]:
            delivery.confirm_checkout(workspace, state["sandbox"], pending, record)
        source.read(state["head"])
        state["push_time"] = time.time()
    if (
        followup.publish(workspace, source, record, files, save)
        and observe(source, record, save) == "handoff"
    ):
        followup.handoff(workspace, record, files, save)


def advance(
    repo: Store, path: str, config: Config, files: dict[str, str], *, retry: bool = False
) -> None:
    data, sha = repo.read(path)
    record = load_record(data)
    if retry and record["stage"] == "checks" and record["status"] in ("failed", "waiting"):
        record.pop("error", None)
        record.pop("blocker", None)
        record.update(status="queued", recovery=True)
    if not watchers.eligible(record):
        return
    if record["release"] != release.pin(release.bundle(config, installed=True)):
        raise ValueError("Restore pinned release for monitoring")
    workspace = gateway.connect(config)
    with review.writer(repo, record, workspace) as active:
        if active or repo.read(path)[0] != data:
            return

        def save() -> None:
            nonlocal sha
            payload = json.dumps(record).encode()
            repo.put(path, payload, sha)
            saved, sha = repo.read(path)
            if saved != payload:
                raise RuntimeError("Superseded check")

        if "checks" not in record:
            state = record["checks"] = dict(head=record["review"]["tested"], batches=0, retries={})
            if "limits" in record:
                state.update(record.pop("limits"), since=time.time())
        state = record["checks"]
        if "cleanup" not in state:
            if record["status"] == "running" and not delivery.reconcile_attempt(
                repo, workspace, record
            ):
                return
            previous = state.get("monitor")
            if previous and review.stopped(workspace, previous):
                gateway.remove(workspace, previous)
            state["monitor_attempt"] = review.attempt()
            sandbox = state["monitor"] = ownership.reserve(
                workspace, record["execution"], "read-only"
            )
            save()
            try:
                gateway.create(workspace, sandbox, "read-only")
                gateway.verify_claim(workspace, sandbox, repo, path, json.dumps(record).encode())
                source = Source(gateway.inside(workspace, sandbox), record, workspace)
                proceed(workspace, source, record, files, save)
            except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as exc:
                record.update(status="failed", error=f"Checks: {exc}. Inspect before Retry.")
            remove = [state.pop("monitor")]
            if record["status"] != "failed" and "sandbox" in state:
                remove.append(state.pop("sandbox"))
            state["cleanup"] = dict(remove=remove, stage=record["stage"], status=record["status"])
            record.update(stage="check-cleanup", status="queued")
            save()
        cleanup = state["cleanup"]
        for sandbox in cleanup["remove"]:
            if review.stopped(workspace, sandbox):
                gateway.remove(workspace, sandbox)
    # Keep recovery eligible through writer release, even after the last handoff.
    state.pop("cleanup")
    record.update(stage=cleanup["stage"], status=cleanup["status"])
    save()
