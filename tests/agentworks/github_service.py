"""Local gh API transport for publication worker tool calls and independent readback."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


def program(source: str) -> str:
    command = repr([sys.executable, "-I", str(Path(__file__).resolve())])[1:-1]
    return source.replace('"/usr/local/bin/gh"', command)


def gh() -> JsonObject | list[list[JsonObject]] | None:
    home = Path.cwd().parent
    p = json.loads(Path("assignment.json").read_bytes())["permission"]
    assert "github-write" in json.loads(Path("providers").read_bytes())
    path = sys.argv[2]
    writes = home / "github-writes"
    if writes.is_file() and "-X" in sys.argv:
        method = sys.argv[sys.argv.index("-X") + 1]
        if method != "GET":
            with writes.open("a") as log:
                print(method, path, file=log)
    data = json.load(sys.stdin) if "--input" in sys.argv else None
    if path == "user":
        return dict(login="dev")
    if "/git/matching-refs/heads/" in path:
        branch = unquote(path.split("/heads/")[1])
        if (home / "checkout").exists():
            sys.path.insert(0, str(Path(__file__).parent))
            from role_service import history

            return history(home, path)
        return [[dict(ref="refs/heads/" + branch, object=dict(sha="a" * 40))]]
    matches: list[tuple[Path, JsonObject]] = []
    for file in home.glob("draft*.json"):
        row = json.loads(file.read_bytes())
        if row["branch"] == p["branch"] and row["destination"] == p["target"]:
            matches.append((file, row))
    if "/pulls?state=all" in path:
        return [
            [],
            [
                dict(
                    html_url=d["pr"],
                    user=dict(login="dev"),
                    merged_at=None,
                    auto_merge=None,
                    state=d.get("state", "open"),
                    draft=d["draft"],
                    number=int(d["pr"].split("/")[-1]),
                    body=d["body"],
                    title=d["title"],
                    base=dict(ref=d["base"], repo=dict(full_name=d["destination"])),
                    head=dict(
                        sha=d["head"], ref=d["branch"], repo=dict(full_name=d["push_target"])
                    ),
                )
                for _, d in matches
            ],
        ]
    if path.endswith("/pulls"):
        assert data is not None
        assert data["head"] == "dev:fix/pages" and data["draft"] and not matches
        with (home / "draft.json").open("x") as out:
            json.dump(
                dict(
                    pr="https://github.com/team/app/pull/1",
                    branch="fix/pages",
                    base=data["base"],
                    destination="team/app",
                    push_target="dev/app",
                    head="a" * 40,
                    draft=True,
                    body=data["body"],
                    title=data["title"],
                ),
                out,
            )
        return {}
    ((file, saved),) = matches
    if path.endswith(("/comments", "/replies")):
        if data:
            if "/issues/" in path:
                saved.setdefault("comments", []).append(data["body"])
            else:
                saved.setdefault("replies", {})["thread" + path.split("/")[-2]] = data["body"]
            file.write_text(json.dumps(saved))
            return {}
        if "/issues/" in path:
            return [
                [],
                [
                    dict(
                        id=i,
                        user=dict(login="dev"),
                        body=body,
                        html_url=saved["pr"] + f"#issuecomment-{i}",
                    )
                    for i, body in enumerate(
                        saved.get("comments", []), 2 if file.name != "draft.json" else 1
                    )
                ],
            ]
        return [
            [],
            [
                dict(
                    in_reply_to_id=int(k[6:]),
                    user=dict(login="dev"),
                    body=body,
                    html_url=saved["pr"] + "#discussion_r" + k[6:],
                )
                for k, body in saved.get("replies", {}).items()
            ],
        ]
    if "/pulls/" in path and data:
        assert set(data) in ({"state"}, {"body"})
        file.write_text(json.dumps(dict(saved, **data)))
        return {}
    raise AssertionError(path)


if __name__ == "__main__":
    print(json.dumps(gh()))
