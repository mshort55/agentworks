# agentworks Git transfer
"""Pinned worker program. Run with isolated Python outside either checkout."""

from __future__ import annotations

import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import suppress
from hashlib import sha256
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import BinaryIO

    from .contracts import JsonObject


LIMIT = 128 * 1024 * 1024
PRODUCT = Path.cwd() / "product"


def check(condition: object) -> None:
    if not condition:
        raise ValueError("Unverified commit transfer")


def git(
    repo: Path,
    *args: str,
    data: bytes = b"",
    env: dict[str, str] | None = None,
    output: int | BinaryIO = subprocess.PIPE,
) -> bytes:
    clean = dict(
        PATH="/usr/bin:/bin",
        HOME="/nonexistent",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_NO_LAZY_FETCH="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_TERMINAL_PROMPT="0",
    )
    cmd = [
        "/usr/bin/git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "http.followRedirects=false",
        "-c",
        "credential.helper=",
        *args,
    ]
    return subprocess.run(
        cmd,
        env=clean | (env or {}),
        cwd=repo,
        check=True,
        input=data,
        stdout=output,
        stderr=subprocess.DEVNULL,
        timeout=90,
    ).stdout


def init(path: Path) -> None:
    path.mkdir(mode=0o700)
    git(path, "init", "-q", "--bare", "--template=")


def verify(repo: Path, request: JsonObject, env: dict[str, str] | None = None) -> None:
    tested = request["tested"]
    check(git(repo, "cat-file", "-t", tested, env=env) == b"commit\n")
    for base in (request["start"], request["expected"]):
        if base is not None:
            git(repo, "merge-base", "--is-ancestor", base, tested, env=env)
    if request["signing_required"]:
        signer = request["signer"]
        check(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", signer))
        allowed = repo / "allowed-signers"
        allowed.write_text("publisher " + signer + "\n")
        commits = (
            git(repo, "rev-list", tested, "^" + request["start"], env=env).decode().splitlines()
        )
        for commit in set(commits + [tested]):
            git(
                repo,
                "-c",
                "gpg.format=ssh",
                "-c",
                "gpg.ssh.allowedSignersFile=" + str(allowed),
                "verify-commit",
                commit,
                env=env,
            )


def check_remote(repo: Path, original: Path, request: JsonObject) -> None:
    # Read local settings as inert data. Includes and URL rewrites would let
    # the coding environment report a different destination after restart.
    entries = git(
        repo, "config", "--no-includes", "--file", str(original / "config"), "--null", "--list"
    )
    values: dict[str, list[str]] = {}
    for row in entries.rstrip(b"\0").split(b"\0"):
        key, _, value = row.decode().partition("\n")
        check(not key.startswith(("include.", "includeif.", "url.")))
        values.setdefault(key, []).append(value)
    name = "remote." + request["push_remote"]
    (address,) = values.get(name + ".pushurl", values.get(name + ".url", []))
    check(
        re.fullmatch(
            r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
            + re.escape(request["push_target"])
            + r"(?:\.git)?",
            address,
        )
    )
    if not request["signing_required"]:
        check(
            all(v.lower() in ("false", "no", "off", "0") for v in values.get("commit.gpgsign", []))
        )


def source(repo: Path, request: JsonObject, pack: BinaryIO) -> bytes:
    """Use pristine metadata. Never run Git against the coding worker's config."""
    original = PRODUCT / ".git"
    check(original.is_dir() and original.resolve() == original)
    for path in original.rglob("*"):
        check(not path.is_symlink() and (path.is_dir() or path.is_file()))
    check(
        not any(
            (original / name).exists()
            for name in (
                "objects/info/alternates",
                "objects/info/http-alternates",
                "info/grafts",
                "shallow",
                "refs/replace",
                "commondir",
            )
        )
    )
    check_remote(repo, original, request)
    ref = request["ref"]
    check((original / "HEAD").read_bytes() == f"ref: {ref}\n".encode())
    tested = request["tested"]
    check((original / ref).read_bytes() == (tested + "\n").encode())
    env = dict(GIT_ALTERNATE_OBJECT_DIRECTORIES=str(original / "objects"))
    verify(repo, request, env)
    tree = git(repo, "rev-parse", tested + "^{tree}", env=env)
    # Compare the actual stage and independently rebuild the index without
    # trusting cached stats, assume-unchanged, ignore settings or skip-worktree.
    staged = dict(env, GIT_INDEX_FILE=str(original / "index"))
    git(repo, "read-tree", tested, env=env)
    check(
        git(repo, "ls-files", "--stage", "-z", env=staged)
        == git(repo, "ls-files", "--stage", "-z", env=env)
    )
    git(repo, "--work-tree=" + str(PRODUCT), "add", "-A", "--", ".", env=env)
    check(git(repo, "write-tree", env=env) == tree)
    git(
        repo,
        "pack-objects",
        "--revs",
        "--stdout",
        data=(tested + "\n").encode(),
        env=env,
        output=pack,
    )
    check(0 < pack.tell() <= LIMIT)
    pack.seek(0)
    return pack.read()


def pack_work(request: JsonObject) -> bytes:
    with tempfile.TemporaryDirectory(dir=".") as tmp, tempfile.TemporaryFile(dir=".") as pack:
        repo = Path(tmp).resolve() / "verify"
        init(repo)
        return source(repo, request, pack)


def export(request: JsonObject) -> None:
    data = pack_work(request)
    sent = False

    class Once(BaseHTTPRequestHandler):
        def setup(self) -> None:
            self.request.settimeout(10)
            super().setup()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - match the HTTP handler API
            pass

        def do_GET(self) -> None:
            tokens = self.headers.get_all("Authorization", [])
            if (
                self.path != "/pack"
                or len(tokens) != 1
                or not tokens[0].startswith("Bearer ")
                or not hmac.compare_digest(
                    sha256(tokens[0][7:].encode()).hexdigest(), request["verifier"]
                )
            ):
                self.send_error(403)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            nonlocal sent
            sent = True

    with HTTPServer(("127.0.0.1", 0), Once) as server:
        server.timeout = 60
        print(
            json.dumps(
                dict(port=server.server_port, digest=sha256(data).hexdigest(), size=len(data))
            ),
            flush=True,
        )
        server.handle_request()
        check(sent)


def receive(request: JsonObject) -> None:
    connection = HTTPSConnection(request["host"], timeout=30)
    try:
        connection.request("GET", "/pack", headers={"Authorization": "Bearer " + request["token"]})
        response = connection.getresponse()
        check(
            response.status == 200
            and not response.getheader("Transfer-Encoding")
            and response.getheader("Content-Length") == str(request["size"])
            and 0 < request["size"] <= LIMIT
        )
        data = response.read(LIMIT + 1)
    finally:
        connection.close()
    install(request, data, PRODUCT)
    print(request["tested"])


def install(request: JsonObject, data: bytes, product: Path) -> None:
    check(
        0 < len(data) == request["size"] <= LIMIT and sha256(data).hexdigest() == request["digest"]
    )
    # Keep the publisher's product absent until the whole import has passed.
    with tempfile.TemporaryDirectory(dir=product.parent) as tmp:
        repo = Path(tmp) / "verify"
        init(repo)
        git(repo, "index-pack", "--stdin", "--strict", f"--max-input-size={LIMIT}", data=data)
        check(
            not git(
                repo,
                "fsck",
                "--strict",
                "--full",
                "--no-reflogs",
                "--unreachable",
                request["tested"],
            )
        )
        verify(repo, request)
        git(repo, "update-ref", request["ref"], request["tested"])
        git(repo, "symbolic-ref", "HEAD", request["ref"])
        # A directory rename alone would replace an existing empty directory.
        check(not product.exists(follow_symlinks=False))
        repo.rename(product)


def push(request: JsonObject) -> None:
    tested, ref = request["tested"], request["ref"]
    check(git(PRODUCT, "rev-parse", "HEAD") == (tested + "\n").encode())
    verify(PRODUCT, request)
    target = request["push_target"]
    check(
        re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", target)
        and all(part not in (".", "..") for part in target.split("/"))
    )
    url = "https://github.com/" + target + ".git"
    # Only the publisher's Git HTTPS helper has the permitted route. The
    # provider must resolve its placeholder at the proxy, never in Git.
    token = os.environ["GH_TOKEN"]
    check(re.fullmatch(r"openshell:resolve:env:(?:v[0-9]+_)?GH_TOKEN", token))
    auth = ("-c", "http.extraHeader=Authorization: Bearer " + token)
    env = dict(GIT_ALLOW_PROTOCOL="https")
    # An explicit lease compares the advertised old ref, including absence.
    # verify() independently rejects non-fast-forwards before any network I/O.
    expected = request["expected"] or ""
    # An uncertain receipt can mean the server already accepted the write.
    with suppress(subprocess.CalledProcessError):
        git(
            PRODUCT,
            *auth,
            "push",
            "--force-with-lease=" + ref + ":" + expected,
            url,
            tested + ":" + ref,
            env=env,
        )
    actual = git(PRODUCT, *auth, "ls-remote", "--refs", url, ref, env=env)
    if not actual or actual == f"{expected}\t{ref}\n".encode():
        raise SystemExit(77)
    head, name = actual.decode().rstrip("\n").split("\t")
    check(name == ref and re.fullmatch("[0-9a-f]{40}", head))
    print(head)


def validate(request: JsonObject) -> None:
    check(type(request["signing_required"]) is bool and request["start"] is not None)
    for oid in (request["start"], request["tested"], request["expected"]):
        check(oid is None or (re.fullmatch(r"[0-9a-f]{40}", oid) and oid != "0" * 40))
    request["ref"] = "refs/heads/" + request["branch"]
    git(Path.cwd(), "check-ref-format", request["ref"])


def main() -> None:
    request = json.load(sys.stdin)
    validate(request)
    {"export": export, "receive": receive, "push": push}[sys.argv[1]](request)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(1) from None
