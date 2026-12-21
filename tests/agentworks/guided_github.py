#!/usr/bin/env python3
"""File-backed gh api double that reads the actual head from a local bare repo."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pagination as bug

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


home = Path.home()
store = home / "pulls.json"
pulls: list[JsonObject] = json.loads(store.read_text()) if store.exists() else []
api, path, *flags = sys.argv[1:]
if (home / "signals").exists():
    draft = pulls[0]
    if api == "pr" and path == "ready":
        assert flags == [bug.DRAFT] and draft["draft"]
        draft["draft"] = False
        store.write_text(json.dumps(pulls))
        sys.exit()
    if path == "graphql" or path.endswith("/reviews"):
        from source_service import respond

        (home / "draft.json").write_text(
            json.dumps(dict(head=draft["head"]["sha"], draft=draft["draft"]))
        )
        print(json.dumps(respond(path, json.load(sys.stdin) if path == "graphql" else None)))
        sys.exit()
    draft.update(node_id="pr1", auto_merge=None)
assert api == "api"
if path == "user":
    print(json.dumps(dict(login="dev")))
    sys.exit()
if path == f"repos/{bug.TARGET}/issues/1/comments":
    store = home / "comments.json"
    comments: list[JsonObject] = json.loads(store.read_bytes()) if store.exists() else []
    if "--input" in flags:
        body = json.load(sys.stdin)["body"]
        comments.append(
            dict(body=body, user=dict(login="dev"), html_url=bug.DRAFT + "#issuecomment-1")
        )
        store.write_text(json.dumps(comments))
        print(json.dumps(comments[-1]))
    else:
        print(json.dumps([comments]))
    sys.exit()
if path == f"repos/{bug.TARGET}/pulls/1/comments":
    store = home / "replies.json"
    print(json.dumps([[], json.loads(store.read_bytes()) if store.exists() else []]))
    sys.exit()
assert path.startswith(f"repos/{bug.TARGET}/pulls")
if "--input" in flags:
    data = json.load(sys.stdin)
    ref = data.pop("head")
    source = bug.FORK if ref == "dev:" + bug.BRANCH else bug.TARGET
    assert ref in (bug.BRANCH, "dev:" + bug.BRANCH)
    sha = subprocess.check_output(
        ["git", "rev-parse", bug.BRANCH], cwd=home / "fork.git", text=True
    ).strip()
    base = dict(ref=data.pop("base"), repo=dict(full_name=bug.TARGET))
    head = dict(
        ref=bug.BRANCH,
        repo=dict(full_name=source),
        sha="0" * 40 if (home / "wrong").exists() else sha,
    )
    pulls.append(dict(**data, number=1, state="open", html_url=bug.DRAFT, base=base, head=head))
    store.write_text(json.dumps(pulls))
    if (home / "lose").exists():
        sys.exit(1)
    print(json.dumps(pulls[-1]))
elif path.endswith("/1/commits"):
    assert "--paginate" in flags and "--slurp" in flags
    commits = subprocess.check_output(
        ["git", "rev-list", "--reverse", "main.." + bug.BRANCH], cwd=home / "fork.git", text=True
    )
    print(json.dumps([[dict(sha=sha) for sha in commits.splitlines()]]))
elif path.endswith("/1"):
    print(json.dumps(pulls[0]))
else:
    print(json.dumps([pulls]))
