#!/usr/bin/env python3
"""A process-shared gh double. Serialize individual service requests, never sessions."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Never

    from agentworks.contracts import JsonObject


path = Path(os.environ["PLAYGROUND_DOUBLE"])
args = sys.argv[1:]
assert args[0] == "api"
endpoint = args[1]
method = args[args.index("-X") + 1] if "-X" in args else "GET"
body: JsonObject = json.load(sys.stdin) if "--input" in args else {}
repo = "dev/agentworks-playground"


def fail(n: int) -> Never:
    print(f"gh: simulated error (HTTP {n})", file=sys.stderr)
    sys.exit(1)


def fixture(tree: list[JsonObject]) -> list[JsonObject]:
    for item in tree:
        blob = item.pop("content").encode()
        item["sha"] = hashlib.sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest()
    return tree


def respond(db: JsonObject) -> JsonObject | list[list[JsonObject]]:
    if endpoint == "user/repos":
        assert body["private"] and body["name"] == "agentworks-playground"
        db["repo"] = db["initial"]
        return db["repo"]
    if endpoint == "user/installations":
        return dict(
            installations=[dict(id=7, app_slug="coderabbitai", suspended_at=None)]
            if db["installed"]
            else []
        )
    if endpoint == "user/installations/7/repositories":
        return dict(repositories=[db["repo"]])
    if endpoint == "user":
        return dict(login="dev", id=11)
    key = endpoint.removeprefix("repos/" + repo)
    if not key:
        if "repo" not in db:
            fail(404)
        return db["repo"]
    if key == "/actions/permissions":
        return dict(enabled=True)
    if key == "/git/trees":
        db["tree"] = fixture(body["tree"])
        return dict(sha="a" * 40)
    if key.startswith("/git/trees/"):
        return dict(tree=db["tree"], truncated=False)
    if key == "/git/commits":
        return dict(sha="c" * 40)
    if key.startswith("/git/refs"):
        db["refs"][body.get("ref", key[5:])] = body["sha"]
        return {}
    if key.startswith("/git/ref/"):
        ref = key.replace("/git/ref/", "refs/")
        if ref not in db["refs"]:
            fail(404)
        return dict(object=dict(sha=db["refs"][ref]))
    if key.endswith("/protection"):
        if method == "PUT":
            db["protection"] = dict(
                required_status_checks=body["required_status_checks"],
                **{
                    k: dict(enabled=body[k])
                    for k in ("allow_force_pushes", "allow_deletions", "enforce_admins")
                },
            )
        if "protection" not in db:
            fail(404)
        return db["protection"]
    if key.startswith("/rules/branches/"):
        return [[]]
    if key.startswith("/pulls?state=all"):
        from urllib.parse import unquote

        return [[p for p in db.get("prs", []) if p["head"]["ref"] == unquote(key).split(":")[-1]]]
    if key.endswith("/comments"):
        return [[]]
    if key.startswith("/pulls/"):
        return db["prs"][int(key.split("/")[-1]) - 1]
    if key.endswith("/check-runs"):
        return dict(
            check_runs=[
                dict(
                    name="tasks",
                    app=dict(slug="github-actions"),
                    conclusion="success",
                    head_sha=key.split("/")[-2],
                )
            ]
        )
    if key.endswith("/status"):
        return dict(
            statuses=[
                dict(
                    context="CodeRabbit",
                    creator=dict(login="coderabbitai[bot]"),
                    state="success",
                    description="Review completed",
                )
            ]
        )
    if key.startswith("repos/dev/agentworks-actions/contents/runs/"):
        action = db["deliveries"][Path(key).stem]
        import base64

        return dict(content=base64.b64encode(json.dumps(action).encode()).decode())
    if key.startswith("/contents/"):
        original = db.get("record")
        if method == "PUT":
            if body.get("sha") != (original and original["sha"]):
                fail(409)
            db["record"] = dict(content=body["content"], sha=str(len(db["writes"])))
        elif not original:
            fail(404)
        return db["record"]
    raise AssertionError(endpoint)


with path.with_suffix(".lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    db = json.loads(path.read_text())
    if method != "GET":
        db["writes"].append(endpoint)
    output = respond(db)
    path.write_text(json.dumps(db))
    print(json.dumps(output))
