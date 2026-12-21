"""Worker stdio tool. Derive all gh paths and request fields from one assignment."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast, overload
from urllib.parse import quote

if TYPE_CHECKING:
    from .contracts import JsonObject


def require(condition: object) -> None:
    if not condition:
        raise ValueError("Unverified publication")


@overload
def api(
    path: str, method: str = "GET", *, pages: Literal[True], **fields: object
) -> list[JsonObject]: ...
@overload
def api(
    path: str, method: str = "GET", *, pages: Literal[False] = False, **fields: object
) -> JsonObject: ...
def api(
    path: str, method: str = "GET", *, pages: bool = False, **fields: object
) -> JsonObject | list[JsonObject]:
    args = ["/usr/local/bin/gh", "api", path, "--hostname", "github.com", "-X", method]
    if pages:
        args += ["--paginate", "--slurp"]
    if fields:
        args += ["--input", "-"]
    token = os.environ["GH_TOKEN"]
    require(re.fullmatch(r"openshell:resolve:env:(?:v[0-9]+_)?GH_TOKEN", token))
    env = dict(GH_TOKEN=token, HOME="/nonexistent", PATH="/usr/bin:/bin", GH_PROMPT_DISABLED="1")
    raw = subprocess.check_output(
        args,
        env=env,
        timeout=60,
        stderr=subprocess.DEVNULL,
        input=json.dumps(fields).encode() if fields else b"",
    )
    if pages:
        result: object = json.loads(raw)
        if not isinstance(result, list) or not result:
            raise ValueError("Incomplete GitHub result")
        rows: list[JsonObject] = []
        for page in cast(list[object], result):
            if not isinstance(page, list):
                raise ValueError("Incomplete GitHub page")
            for row in cast(list[object], page):
                if not isinstance(row, dict):
                    raise ValueError("Invalid GitHub item")
                rows.append(cast("JsonObject", row))
        return rows
    return json.loads(raw)


def current(p: JsonObject) -> JsonObject | None:
    require(api("user")["login"] == p["owner"])
    for name in (p["target"], p["push_target"]):
        require(
            re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", name)
            and name.split("/")[1] not in (".", "..")
        )
    source = p["push_target"]
    branch = p["branch"]
    refs = api("repos/" + source + "/git/matching-refs/heads/" + quote(branch, safe=""), pages=True)
    require(
        [r["object"]["sha"] for r in refs if r["ref"] == "refs/heads/" + branch] == [p["tested"]]
    )
    head = quote(source.split("/")[0] + ":" + branch, safe="")
    prs = api("repos/" + p["target"] + "/pulls?state=all&head=" + head, pages=True)
    if not prs:
        require(not p["pr"] and p["kind"] == "publisher" and p["operation"] == "draft")
        return None
    (pr,) = prs
    require(
        pr["html_url"] == f"https://github.com/{p['target']}/pull/{pr['number']}"
        and type(pr["number"]) is int
        and pr["number"] > 0
        and (not p["pr"] or p["pr"] == pr["html_url"])
        and pr["user"]["login"] == p["owner"]
        and not pr["merged_at"]
        and not pr["auto_merge"]
        and (pr["state"] == "open" or (p["kind"] == "close" and pr["state"] == "closed"))
        and pr["head"]["sha"] == p["tested"]
        and pr["head"]["ref"] == branch
        and pr["head"]["repo"]["full_name"] == source
        and pr["base"]["repo"]["full_name"] == p["target"]
        and pr["base"]["ref"] == p["base"]
    )
    return pr


def description(p: JsonObject, body: str) -> None:
    link = p["jira_site"] + "/browse/" + p["key"]
    require(body.startswith(p["disclosure"]) and re.search(re.escape(link) + r"(?=$|[\s)>])", body))


def comments(
    p: JsonObject, pr: JsonObject, thread: str | None = None
) -> tuple[str, list[JsonObject]]:
    root = f"repos/{p['target']}"
    number = pr["number"]
    path = root + f"/issues/{number}/comments"
    relation = None
    if thread is not None:
        finding = p["threads"][thread]
        match = re.fullmatch("(thread|comment|review)([0-9]+)", thread)
        if match is None:
            raise ValueError("Invalid thread")
        require(finding["url"].startswith(pr["html_url"] + "#"))
        if match[1] == "thread":
            relation = int(match[2])
            require(finding["url"] == pr["html_url"] + "#discussion_r" + match[2])
            path = root + f"/pulls/{number}/comments"
    saved = [
        item
        for item in api(path, pages=True)
        if item["user"]["login"] == p["owner"] and item.get("in_reply_to_id") == relation
    ]
    if relation is not None:
        path += f"/{relation}/replies"
    return path, saved


def matches(p: JsonObject, thread: str, body: str) -> bool:
    if (
        body.count(p["disclosure"].strip()) != 1
        or not body.startswith(p["disclosure"])
        or p["tested"] not in body
    ):
        return False
    if thread.startswith("thread"):
        return True
    return bool(re.search(re.escape(p["threads"][thread]["url"]) + r"(?=$|[\s)>.,])", body))


def comment(p: JsonObject, pr: JsonObject, args: JsonObject) -> JsonObject:
    thread = args.get("thread")
    body = args["body"]
    require(p["kind"] == "reply" and body.startswith(p["disclosure"]))
    if p["operation"] == "review-post":
        require(args == dict(action="review", body=p["body"]))
    else:
        require(
            p["operation"] == "publish-fix"
            and thread is not None
            and thread in p["threads"]
            and args == dict(action="reply", body=body, thread=thread)
            and matches(p, thread, body)
        )
    path, saved = comments(p, pr, thread)
    previous = p["comment"] if thread is None else None
    existing = [item for item in saved if item["body"] == body]
    if previous:
        (row,) = [item for item in saved if item["html_url"] == previous]
        require(previous == pr["html_url"] + "#issuecomment-" + str(row["id"]))
        if row["body"] != body:
            require(not existing and row["body"].startswith(p["disclosure"]))
            api(f"repos/{p['target']}/issues/comments/{int(row['id'])}", "PATCH", body=body)
    elif not existing:
        if thread is not None:
            require(not any(matches(p, thread, c["body"]) for c in saved))
        api(path, "POST", body=body)
    (result,) = [item for item in comments(p, pr, thread)[1] if item["body"] == body]
    require(not previous or result["html_url"] == previous)
    current(p)
    return dict(url=result["html_url"], head=p["tested"])


def existing(p: JsonObject) -> JsonObject:
    pr = current(p)
    if pr is None:
        raise ValueError("Expected an existing pull request")
    return pr


def invoke(p: JsonObject, args: JsonObject) -> JsonObject:
    pr = current(p)
    action = args["action"]
    path = "repos/" + p["target"] + "/pulls"
    if pr is None and action not in ("draft", "inspect"):
        raise ValueError("Expected an existing pull request")
    if action in ("review", "reply") and pr is not None:
        return comment(p, pr, args)
    if action == "draft":
        require(
            p["kind"] == "publisher"
            and p["operation"] == "draft"
            and not p["pr"]
            and set(args) == {"action", "title", "body"}
            and args["title"].strip()
        )
        description(p, args["body"])
        if not pr:
            head = p["push_target"].split("/")[0] + ":" + p["branch"]
            api(
                path,
                "POST",
                title=args["title"],
                body=args["body"],
                base=p["base"],
                head=head,
                draft=True,
                maintainer_can_modify=False,
            )
        pr = existing(p)
        require(pr["draft"] is True and pr["title"] == args["title"] and pr["body"] == args["body"])
    elif action == "description" and pr is not None:
        require(
            p["kind"] == "publisher"
            and set(args) == {"action", "body"}
            and p["tested"] in args["body"]
        )
        description(p, pr["body"])
        body = args["body"]
        if body not in pr["body"]:
            body = pr["body"] + "\n\n" + body
            api(path + "/" + str(pr["number"]), "PATCH", body=body)
            pr = existing(p)
            require(pr["body"] == body)
    elif action == "close" and pr is not None:
        require(p["kind"] == "close" and p["pr"] and args == {"action": "close"})
        if pr["state"] == "open":
            api(path + "/" + str(pr["number"]), "PATCH", state="closed")
            pr = existing(p)
        require(pr["state"] == "closed")
    else:
        require(args == {"action": "inspect"})
    return dict(
        head=p["tested"],
        pr=pr and {k: pr[k] for k in ("html_url", "draft", "state", "title", "body")},
    )


def verify(p: JsonObject, evidence: JsonObject) -> None:
    pr = existing(p)
    if p["kind"] == "close":
        require(
            pr["state"] == "closed" and evidence["pr"] == p["pr"] and evidence["closed"] is True
        )
        return
    require(evidence["head"] == p["tested"])
    if p["operation"] == "draft":
        require(pr["draft"] is True and pr["title"].strip() and evidence["pr"] == pr["html_url"])
        description(p, pr["body"])
    if p["kind"] == "reply":
        if p["operation"] == "review-post":
            (item,) = [c for c in comments(p, pr)[1] if c["body"] == p["body"]]
            require(
                evidence["comment"] == item["html_url"]
                and evidence["body"] == p["body"]
                and (not p["comment"] or p["comment"] == item["html_url"])
            )
        else:
            require(
                evidence["replies"].keys() == p["threads"].keys()
                and len(set(evidence["replies"].values())) == len(p["threads"])
            )
            for thread, link in evidence["replies"].items():
                (item,) = [c for c in comments(p, pr, thread)[1] if matches(p, thread, c["body"])]
                require(item["html_url"] == link)
        current(p)


def serve(permission: JsonObject) -> None:
    fields = {k: dict(type="string") for k in ("action", "title", "body", "thread")}
    tool = dict(
        name="github",
        description="Inspect the assigned PR or execute its approved draft, description, "
        "review, reply or close action. Supply the review body verbatim. For replies pass the finding ID as thread.",
        inputSchema=dict(
            type="object", properties=fields, required=["action"], additionalProperties=False
        ),
    )
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        reply: JsonObject = dict(jsonrpc="2.0", id=message["id"])
        try:
            method = message["method"]
            if method == "initialize":
                result = dict(
                    protocolVersion=message["params"]["protocolVersion"],
                    capabilities={"tools": {}},
                    serverInfo=dict(name="github", version="1"),
                )
            elif method == "tools/list":
                result = dict(tools=[tool])
            elif method == "tools/call":
                params = message["params"]
                require(params["name"] == "github")
                result = dict(
                    content=[
                        dict(type="text", text=json.dumps(invoke(permission, params["arguments"])))
                    ]
                )
            else:
                require(method == "ping")
                result = {}
            reply["result"] = result
        except (
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
            OSError,
            subprocess.SubprocessError,
        ):
            reply["error"] = dict(
                code=-32602, message="Outside approved GitHub operation or unverified result"
            )
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    permission = json.loads(Path("assignment.json").read_bytes())["permission"]
    if sys.argv[1:] == ["verify"]:
        verify(permission, json.load(sys.stdin))
        print("true")
    else:
        serve(permission)
