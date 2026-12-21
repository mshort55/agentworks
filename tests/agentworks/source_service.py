"""GitHub observations in the controlled delivery workspace."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


HOME = Path.home()


def respond(path: str, body: JsonObject | None) -> JsonObject | list[list[JsonObject]]:
    def log(operation: str, *args: str, **kwargs: object) -> None:
        from bug_worker import log as event

        event(operation, *args, **kwargs)

    if path == "graphql" and body is None:
        raise ValueError("Missing GraphQL request")
    number = ""
    file = HOME / "draft.json"
    if (HOME / "tickets.json").exists():
        number = (
            body["variables"]["id"][2:]
            if path == "graphql" and body is not None
            else path.replace("/issues/", "/pulls/").split("/pulls/")[-1].split("/")[0]
        )
        if (HOME / "same-number").exists() and path != "graphql":
            number = {"app": "1", "site": "2"}[path.split("/")[2]]
            path = path.replace("/pulls/42", "/pulls/1")
        file = HOME / ("draft1.json" if number == "8" else f"draft{number}.json")
        path = path.replace("/pulls/" + number, "/pulls/1")
    draft = json.loads(file.read_bytes())
    if (HOME / "tickets.json").exists() and number == "8":
        draft["pr"] = draft["pr"][:-1] + "8"
    signals = HOME / "signals"
    settings: JsonObject = json.loads(signals.read_bytes()) if signals.exists() else {}
    if (HOME / "journey").exists():
        settings = settings.get(draft["key"], {})
    if path.endswith("/rerun"):
        log("rerun", job=int(path.split("/")[-2]))
        return {}
    if "/actions/jobs/" in path:
        return dict(head_sha=draft["head"], steps=[])
    findings = settings.get("findings", [])
    if path.endswith("/reviews"):
        if "summary" in settings:
            value = settings["summary"]
            if old := settings.get("old_head"):
                log("late-summary", head=old, current=draft["head"])
            return [
                [],
                [
                    dict(
                        id=value,
                        body="Consider " + str(value),
                        user=dict(login="coderabbitai[bot]"),
                        html_url=draft["pr"] + "#review-9",
                        commit_id=settings.get("old_head", draft["head"]),
                        submitted_at=datetime.fromtimestamp(time.time(), UTC).isoformat(),
                    )
                ],
            ]
        return [[]]
    if path.endswith("/pulls/1/comments"):
        return [
            [],
            [
                dict(
                    id=i,
                    body="Consider " + str(i),
                    user=dict(login="coderabbitai[bot]"),
                    html_url=draft["pr"] + "#discussion_r" + str(i),
                )
                for i in findings
            ],
        ]
    if path.endswith("/comments"):
        notices = draft.setdefault("notices", [])
        if body:
            log("notice", **body)
            notices.append(
                dict(**body, user=dict(login="dev"), html_url=draft["pr"] + "#issuecomment-2")
            )
            file.write_text(json.dumps(draft))
            return notices[-1]
        return [[], notices]
    if path == "graphql":
        assert body is not None
        assert body["variables"]["id"].startswith("pr")
        if "query Threads" in body["query"]:
            page = int(body["variables"]["cursor"] or 0)
            if settings.get("truncate") == "threads" and page:
                log("truncated", page=page, endpoint="threads")
                raise SystemExit(1)
            nodes = [
                dict(id=str(i), isResolved=False, comments=dict(nodes=[dict(databaseId=i)]))
                for i in findings[page : page + 1]
            ]
            threads = dict(
                nodes=nodes,
                pageInfo=dict(hasNextPage=len(findings) > page + 1, endCursor=str(page + 1)),
            )
            return dict(data=dict(node=dict(reviewThreads=threads)))
        if "mutation Promote" in body["query"]:
            assert draft["draft"]
            log(
                "authorized",
                stage="checks",
                role="promotion",
                sandbox=Path.cwd().name,
                tested=draft["head"],
                pr=draft["pr"],
            )
            draft["draft"] = False
            file.write_text(json.dumps(draft))
            log("promote")
            return {}
        ci = settings.get("ci", "PENDING")
        if not draft["draft"]:
            ci = settings.get("promoted", "PENDING")
        now = datetime.fromtimestamp(settings.get("at", time.time()), UTC).isoformat()
        checks: list[JsonObject] = [
            dict(
                id="build",
                context="build",
                state=ci,
                targetUrl="https://ci.invalid",
                description="build",
                createdAt=now,
                creator=dict(login="ci"),
                isRequired=True,
            )
        ]
        if "runner" in settings:
            url = "https://github.com/team/app/actions/runs/1/job/" + str(settings["runner"])
            checks = [
                dict(
                    id="build",
                    name="build",
                    status="COMPLETED",
                    conclusion="FAILURE",
                    detailsUrl=url,
                    startedAt=now,
                    completedAt=now,
                    title="Runner disconnected",
                    summary="",
                    checkSuite=dict(app=dict(slug="github-actions")),
                    isRequired=True,
                )
            ]
        if "check_start" in settings:
            start = datetime.fromtimestamp(settings["check_start"], UTC).isoformat()
            checks.append(
                dict(
                    id=start,
                    name="CodeRabbit",
                    status="COMPLETED",
                    conclusion="SUCCESS",
                    detailsUrl=None,
                    startedAt=start,
                    completedAt=now,
                    title=settings["rabbit"],
                    summary="",
                    checkSuite=dict(app=dict(slug="coderabbitai")),
                    isRequired=True,
                )
            )
        elif "rabbit" in settings:
            checks.append(
                dict(
                    id="attempt",
                    context="CodeRabbit",
                    state="SUCCESS",
                    targetUrl=None,
                    description=settings["rabbit"],
                    createdAt=now,
                    creator=dict(login="coderabbitai[bot]"),
                    isRequired=True,
                )
            )
        if "second" in settings:
            start = datetime.fromtimestamp(settings["second"], UTC).isoformat()
            checks.append(
                dict(
                    checks[-1],
                    id=start,
                    startedAt=start,
                    completedAt=None,
                    status="IN_PROGRESS",
                    conclusion=None,
                    title="Review in progress",
                )
            )
        more = False
        if extra := settings.get("required"):
            page = int(body["variables"]["cursor"] or 0)
            log("required", page=page, state=extra, head=draft["head"])
            if page and settings.get("truncate") == "checks":
                log("truncated", page=page, endpoint="checks")
                raise SystemExit(1)
            more = not page
            if page:
                checks = [dict(checks[0], id="release", context="release", state=extra)]
        contexts = dict(nodes=checks, pageInfo=dict(hasNextPage=more, endCursor="1"))
        commit = dict(oid=draft["head"], statusCheckRollup=dict(contexts=contexts))
        node = dict(
            headRefOid=draft["head"],
            isInMergeQueue=False,
            autoMergeRequest=None,
            commits=dict(nodes=[dict(commit=commit)]),
        )
        return dict(data=dict(node=node))
    if path == "repos/" + draft["destination"] + "/pulls/1":
        node_id = number if (HOME / "same-number").exists() else draft["pr"].split("/")[-1]
        first = draft["pr"].endswith("/1")
        merged = (
            draft["pr"].endswith("/8")
            or (HOME / ("merged-" + node_id)).exists()
            or (first and (HOME / "merged").exists())
        )
        closed = merged or (first and (HOME / "closed").exists())
        return dict(
            state="closed" if closed else "open",
            merged=merged,
            merge_commit_sha=draft.get("merged_head", "a" * 40),
            node_id="pr" + node_id,
            auto_merge=settings.get("auto"),
            html_url=draft["pr"],
            draft=draft["draft"],
            head=dict(
                ref=draft["branch"], sha=draft["head"], repo=dict(full_name=draft["push_target"])
            ),
            base=dict(ref=draft["base"], repo=dict(full_name=draft["destination"])),
        )
    raise AssertionError(path)
