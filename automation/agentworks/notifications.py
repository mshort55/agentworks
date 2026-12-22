"""Actions-authored private run issue. Reconfirm observed issues before use."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from .contracts import load_record
from .github import api

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .contracts import JsonObject
    from .github import Repository


DISCLOSURE = "Co-authored with agentworks AI agents."


def run_issue(run: str, url: str) -> JsonObject:
    return dict(title="agentworks " + run, body=DISCLOSURE + "\n\n" + url)


def match_issue(
    rows: list[JsonObject], expected: JsonObject, destination: str
) -> JsonObject | None:
    """Only a unique, exact issue at the approved destination proves creation."""
    matches = [
        row for row in rows if "pull_request" not in row and row["title"] == expected["title"]
    ]
    if not matches:
        return None
    issue = matches[0]
    number = issue["number"]
    if (
        len(matches) != 1
        or issue["body"] != expected["body"]
        or issue["user"]["login"] != "github-actions[bot]"
        or type(number) is not int
        or number <= 0
        or issue["html_url"] != f"{destination}/{number}"
    ):
        raise ValueError("Issue creation uncertain. Inspect before Retry.")
    return issue


def open_run(repo: Repository, record: JsonObject, *, first: bool) -> None:
    expected = run_issue(record["run"], record["url"])
    destination = f"https://github.com/{repo.name}/issues"
    path = repo.root + "/issues"
    notice = record.setdefault("notification", {})
    if "url" in notice:
        return
    uncertain = not first
    for attempt in range(2):
        try:
            issue = match_issue(api(path + "?state=all", pages=True), expected, destination)
            if issue is None and not uncertain:
                uncertain = True
                number = api(path, "POST", expected)["number"]
                issue = match_issue([api(f"{path}/{number}")], expected, destination)
            if issue is None:
                raise ValueError("Issue creation uncertain. Inspect before Retry.")
            for key in ("error", "operation", "destination", "needed", "uncertain"):
                notice.pop(key, None)
            notice.update(url=issue["html_url"], number=issue["number"])
            return
        except ERRORS as exc:
            denied = any(x in str(exc) for x in ("HTTP 401", "HTTP 403"))
            if attempt or denied or not isinstance(exc, RuntimeError):
                notice.update(
                    operation="create",
                    destination=repo.name,
                    uncertain=uncertain and not denied,
                    error=str(exc),
                    needed="Inspect Issues and permissions, then Retry",
                )
                return


ERRORS = (RuntimeError, ValueError, KeyError, TypeError, OSError)


def recheck_run(repo: Repository, record: JsonObject) -> None:
    """Creation is optional. Once observed, require the same unique issue."""
    notice = record.get("notification", {})
    if "url" not in notice:
        return
    try:
        issue = match_issue(
            api(repo.root + "/issues?state=all", pages=True),
            run_issue(record["run"], record["url"]),
            f"https://github.com/{repo.name}/issues",
        )
    except ERRORS as error:
        raise ValueError("Cannot reconfirm the private run issue") from error
    if (
        issue is None
        or issue["html_url"] != notice["url"]
        or issue["number"] != notice.get("number")
    ):
        raise ValueError("Private run issue changed before use")


def mention(repo: Repository, issue: int, event: str, action: str, uncertain: bool = False) -> str:
    path = repo.root + f"/issues/{issue}/comments"
    body = f"{DISCLOSURE}\n\n@{repo.owner} {action}\n\n<!-- agentworks:{event} -->"

    def find() -> str | None:
        return next(
            (
                row["html_url"]
                for row in api(path, pages=True)
                if row["user"]["login"] == "github-actions[bot]" and row["body"] == body
            ),
            None,
        )

    url = find()
    if not url and not uncertain:
        api(path, "POST", dict(body=body))
        url = find()
    if not url:
        raise ValueError("Mention uncertain. Inspect the issue before Retry.")
    return url


def state(repo: Repository, number: int, desired: str) -> None:
    path = repo.root + f"/issues/{number}"
    if api(path)["state"] != desired:
        api(path, "PATCH", dict(state=desired))
        if api(path)["state"] != desired:
            raise ValueError("Issue state unverified")


def test_mention(repo: Repository, request: JsonObject, *, reconcile: bool = False) -> None:
    """Claim once before any post. Resolve a lost reply by reading the same event."""
    event = request["execution"]
    path = f"setup/mentions/{event}.json"
    data, sha = repo.read(path)
    if not data and not reconcile:
        repo.put(path, b'{"post":"uncertain","closure":"pending"}')
        _, sha = repo.read(path)
    record: JsonObject = dict(
        run="mention test", url="Optional notification test. This issue is reused."
    )
    status: JsonObject = dict(post="uncertain", closure="pending")
    open_run(repo, record, first=not (data or reconcile))
    issue = record["notification"]
    if "number" in issue:
        number = status["number"] = issue["number"]
        for recovery in (False, True):
            try:
                mention(
                    repo,
                    number,
                    event,
                    "agentworks test mention. Confirm receipt locally.",
                    uncertain=bool(data) or recovery or reconcile,
                )
                status["post"] = "verified"
                break
            except ERRORS as exc:
                if "403" in str(exc) or "401" in str(exc):
                    status["post"] = "denied"
                    break
        try:
            state(repo, number, "closed")
            status["closure"] = "verified"
        except ERRORS:
            status["closure"] = "uncertain"
    # A reconciliation request can arrive before the authorized job claims the event.
    if not reconcile or data or status["post"] == "verified":
        repo.put(path, json.dumps(status).encode(), sha)


def events(record: JsonObject) -> Iterator[tuple[str, JsonObject]]:
    """Use stable discussion and commit evidence across retries."""
    from hashlib import sha256

    primaries = list(record.get("issues", {"": record}).values())
    if "issues" in record and record["stage"] == "validate":
        primaries.append(record)
    for primary in primaries:
        for node in [primary, *primary.get("children", {}).values()]:
            if node["stage"] == "handoff":
                discussion = node["handoff"]["comment"]
                action = "Ready for final review"
                identity = node["draft"]["pr"] + node["handoff"]["tested"]
            elif node["status"] in ("failed", "waiting") and ("blocker" in node or "error" in node):
                blocker = node.get("blocker", {})
                discussion = blocker.get("discussion", record["url"])
                action = (
                    "Restore access or inspect failure and Retry"
                    if node["status"] == "failed"
                    else "Decision needed. Respond here, then Resume"
                )
                identity = json.dumps(
                    [
                        node["revision"],
                        node.get("item", {}).get("id"),
                        node["stage"],
                        discussion,
                        blocker.get("reason", node.get("error")),
                    ]
                )
            else:
                continue
            yield sha256(identity.encode()).hexdigest(), dict(action=action, discussion=discussion)


def sync(repo: Repository, path: str, retry: str | None = None) -> None:
    """Serialize one issue's operations. Never retry unrelated work."""
    from .review import attempt

    while True:
        data, sha = repo.read(path)
        root = load_record(data)
        if "notification" not in root:
            return
        notice = root["notification"]
        failures = notice.setdefault("failures", {})
        sent = notice.setdefault("sent", {})
        owner = notice.get("writer")
        if owner and api(repo.root + "/actions/runs/" + owner)["status"] != "completed":
            return
        pending = {
            k: v
            for k, v in events(root)
            if k not in sent and k not in failures and k not in notice.get("superseded", {})
        }
        finished = root["stage"] != "validate" and all(
            n["stage"] in ("handoff", "dropped") for n in root.get("issues", {"": root}).values()
        )
        desired = "closed" if finished else "open"
        if retry:
            if retry == "create" and "error" in notice:
                event, detail = retry, {}
            elif retry in failures and "url" in notice:
                event, detail = retry, failures[retry]
                if event in ("closed", "open") and event != desired:
                    return
            else:
                return
        elif "url" not in notice:
            if "error" not in notice or not pending:
                return
            if finished:
                pending["closed"] = {}
            for name, detail in pending.items():
                failures[name] = dict(
                    detail,
                    operation=name,
                    destination=repo.name,
                    error="Missing run issue",
                    needed=f"Retry create, then --notification {name}",
                )
            repo.put(path, json.dumps(root).encode(), sha)
            return
        elif (
            desired == "open" and notice.get("state", "open") != desired and desired not in failures
        ):
            event, detail = desired, {}
        elif pending:
            event, detail = next(iter(pending.items()))
        elif notice.get("state", "open") != desired and desired not in failures:
            event, detail = desired, {}
        else:
            return
        notice["writer"] = attempt()
        previous = notice.get("pending")
        notice["pending"] = event
        try:
            repo.put(path, json.dumps(root).encode(), sha)
        except RuntimeError as error:
            if "HTTP 409" in str(error):
                continue
            raise
        if event == "create":
            first = not notice.get("uncertain")
            open_run(repo, root, first=first)
        else:
            uncertain = previous == event or detail.get("uncertain", False)
            for index in range(2):
                try:
                    recheck_run(repo, root)
                    if event in ("closed", "open"):
                        current = load_record(repo.read(path)[0])
                        if current != root:
                            break
                        state(repo, notice["number"], event)
                        notice["state"] = event
                    else:
                        current = load_record(repo.read(path)[0])
                        if current["revision"] != root["revision"] or event in current[
                            "notification"
                        ].get("superseded", {}):
                            return
                        action = detail["action"] + " " + detail["discussion"]
                        sent[event] = mention(repo, notice["number"], event, action, uncertain)
                    failures.pop(event, None)
                    break
                except ERRORS as exc:
                    denied = any(code in str(exc) for code in ("HTTP 401", "HTTP 403"))
                    uncertain |= not denied and ("POST " in str(exc) or "uncertain" in str(exc))
                    if index or denied or not isinstance(exc, RuntimeError):
                        failures[event] = dict(
                            detail,
                            operation=event,
                            error=str(exc),
                            uncertain=uncertain,
                            destination=notice["url"],
                            needed="Inspect issue and retry --notification " + event,
                        )
                        break
        notice.pop("writer")
        notice.pop("pending")
        while True:
            raw, sha = repo.read(path)
            latest = load_record(raw)
            if (
                latest["revision"] != root["revision"]
                or latest["notification"].get("writer") != attempt()
            ):
                return
            latest["notification"] = notice
            try:
                repo.put(path, json.dumps(latest).encode(), sha)
                break
            except RuntimeError as error:
                if "HTTP 409" not in str(error):
                    raise
        if retry:
            return
