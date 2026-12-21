"""All private repository access goes through the authenticated gh CLI."""

from __future__ import annotations

import base64
import json
import os
import subprocess
from typing import TYPE_CHECKING, Literal, cast, overload

from .contracts import is_rows

if TYPE_CHECKING:
    from .contracts import JsonObject
    from .portfolio import IssueRepository

    type Store = Repository | IssueRepository


# Only gh and a separately verified restored coordinator receive these credentials.
TOKENS = {
    k: os.environ.pop(k)
    for k in ("GH_TOKEN", "AGENTWORKS_AUDIT_TOKEN")
    if os.getenv("GITHUB_EVENT_NAME") and k in os.environ
}


@overload
def api(
    path: str,
    method: str = "GET",
    body: object = None,
    *,
    pages: Literal[True],
    optional: Literal[False] = False,
    audit: bool = False,
) -> list[JsonObject]: ...
@overload
def api(
    path: str,
    method: str = "GET",
    body: object = None,
    *,
    pages: Literal[False] = False,
    optional: Literal[True],
    audit: bool = False,
) -> JsonObject | None: ...
@overload
def api(
    path: str,
    method: str = "GET",
    body: object = None,
    *,
    pages: Literal[False] = False,
    optional: Literal[False] = False,
    audit: bool = False,
) -> JsonObject: ...
def api(
    path: str,
    method: str = "GET",
    body: object = None,
    *,
    pages: bool = False,
    optional: bool = False,
    audit: bool = False,
) -> JsonObject | list[JsonObject] | None:
    env = os.environ.copy()
    if os.getenv("GITHUB_EVENT_NAME"):
        token = TOKENS.get("AGENTWORKS_AUDIT_TOKEN" if audit else "GH_TOKEN")
        if not token or (audit and method != "GET"):
            raise ValueError("Missing private workflow access")
        env["GH_TOKEN"] = token
    command = ["gh", "api", path, "-X", method]
    if body is not None:
        command += ["--input", "-"]
    if pages:
        command += ["--paginate", "--slurp"]
    p = subprocess.run(
        command,
        text=True,
        capture_output=True,
        env=env,
        input=json.dumps(body) if body is not None else "",
    )
    if p.returncode:
        if optional and "(HTTP 404)" in p.stderr:
            return None
        raise RuntimeError(f"{method} {path} failed: {p.stderr.strip()}")
    result = json.loads(p.stdout) if p.stdout else None
    if not pages:
        return result
    if not isinstance(result, list) or not result:
        raise ValueError("Incomplete GitHub result")
    rows: list[JsonObject] = []
    for page in cast(list[object], result):
        if not is_rows(page):
            raise ValueError("Incomplete GitHub page")
        rows.extend(page)
    return rows


class Repository:
    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.name = owner + "/agentworks-actions"
        self.root = "repos/" + self.name

    def verify(self) -> JsonObject:
        info = api(self.root)
        if (
            info["owner"]["login"] != self.owner
            or info["owner"]["type"] != "User"
            or info["private"] is not True
            or info["fork"]
        ):
            raise ValueError("Expected a standalone private repository owned by the developer")
        self.branch = info["default_branch"]
        for user in api(self.root + "/collaborators", pages=True, audit=True):
            if user["login"] != self.owner and user["permissions"]["push"]:
                raise ValueError("Remove the additional writer and dispatch authority")
        return info

    def protected(self, name: str) -> str:
        try:
            item = api(self.root + "/environments/agentworks-worker/variables/" + name, audit=True)
            if item["name"] == name and isinstance(item["value"], str):
                return item["value"]
        except (RuntimeError, KeyError, TypeError):
            pass
        raise ValueError(f"Run setup to verify the protected {name} variable.")

    def read(self, path: str) -> tuple[bytes | None, str | None]:
        file = api(self.root + "/contents/" + path, optional=True)
        if file is None:
            return None, None
        return base64.b64decode(file["content"]), file["sha"]

    def put(self, path: str, data: bytes, sha: str | bytes | None = None) -> str:
        body = dict(message="agentworks " + path, content=base64.b64encode(data).decode())
        if isinstance(sha, bytes):
            raise ValueError("Expected a Git blob SHA, not an issue revision")
        if sha:
            body["sha"] = sha
        return api(self.root + "/contents/" + path, "PUT", body)["commit"]["sha"]

    def create_once(self, path: str, content: bytes) -> None:
        try:
            self.put(path, content)
        except RuntimeError as exc:
            # A simultaneous submit can win the same immutable path.
            if not any(code in str(exc) for code in ("HTTP 409", "HTTP 422")):
                raise
            if self.read(path)[0] != content:
                raise

    def link(self, run: str | None, *, collection: str = "runs") -> str:
        prefix = f"https://github.com/{self.name}/blob/{self.branch}/{collection}/"
        return prefix + (run + ".json" if run else "")
