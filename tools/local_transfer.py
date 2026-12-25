"""Relay a trusted disposable fixture over two provider-free OpenShell exec sessions.

Use the production pack, import and verification operations. Local fixtures have
no hosted transfer service or GitHub credentials. Only the publisher's verified
pack is materialized for the local Git destination.
"""

import json
import subprocess
from hashlib import sha256
from pathlib import Path

from agentworks import git_transfer
from agentworks import transfer as service
from agentworks.contracts import JsonObject

# -I keeps both workers independent of their checkouts and local Python paths.
# Load the same self-contained program sent by the hosted coordinator.
PROGRAM = """
import sys
from types import ModuleType
worker = ModuleType("git_transfer")
exec(sys.argv[1], worker.__dict__)
request = worker.json.loads(sys.stdin.buffer.readline())
worker.validate(request)
if sys.argv[2] == "export":
    sys.stdout.buffer.write(worker.pack_work(request))
else:
    worker.install(request, sys.stdin.buffer.read(worker.LIMIT + 1), worker.PRODUCT)
    sys.stdout.buffer.write(worker.git(worker.PRODUCT, "pack-objects", "--stdout", "--revs",
                                       data=b"HEAD\\n"))
"""


def worker(
    command: list[str],
    request: JsonObject,
    env: dict[str, str] | None,
    data: bytes | None = None,
) -> bytes:
    operation = "export" if data is None else "receive"
    return subprocess.check_output(
        [
            *command,
            "/usr/bin/python3",
            "-I",
            "-c",
            PROGRAM,
            Path(git_transfer.__file__).read_text(),
            operation,
        ],
        input=json.dumps(request).encode() + b"\n" + (data or b""),
        timeout=120,
        env=env,
    )


def metadata(data: bytes) -> JsonObject:
    if not 0 < len(data) <= git_transfer.LIMIT:
        raise ValueError("Invalid local pack size")
    return dict(size=len(data), digest=sha256(data).hexdigest())


def transfer(
    source: list[str],
    publisher: list[str],
    permission: JsonObject,
    destination: Path,
    *,
    env: dict[str, str] | None = None,
) -> str:
    """Use distinct verified workers and a fresh, private host destination."""
    if source == publisher:
        raise ValueError("Expected a separate publisher")
    request = service.request(permission)
    git_transfer.validate(request)
    data = worker(source, request, env)
    verified = worker(publisher, request | metadata(data), env, data)
    git_transfer.install(request | metadata(verified), verified, destination)
    return git_transfer.git(destination, "rev-parse", "HEAD").decode().strip()
