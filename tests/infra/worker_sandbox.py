"""Explicit local OpenShell exercise. Requires a dedicated, preflighted Gateway."""

import json
import secrets
import subprocess
from pathlib import Path

from agentworks import git_transfer
from agentworks.contracts import JsonObject

from tools import local_transfer
from tools.local_sandbox import Gateway, Sandbox

# These scripts execute inside the intended worker image with isolated Python.
# Neither the coding worker nor the publisher needs the host checkout.
SEED = """
import json, subprocess
from pathlib import Path
path = Path("product")
path.mkdir()
def git(*args):
    return subprocess.check_output(["git", *args], cwd=path, text=True).strip()
git("init", "-q", "-b", "feature", "--template=")
git("config", "user.name", "Local fixture")
git("config", "user.email", "fixture@example.invalid")
git("remote", "add", "publish", "https://github.com/local/source.git")
file = path / "value"
file.write_text("base")
git("add", "value")
git("commit", "-qm", "Base")
start = git("rev-parse", "HEAD")
file.write_text("approved")
git("commit", "-qam", "Approved")
head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
git("commit", "--allow-empty", "-qm", "Unapproved commit with the same tree")
extra = git("rev-parse", "HEAD")
print(json.dumps([start, head, tree, extra]))
"""

# The actual Git child must succeed before the parent dies. Inspect the private
# pack independently, in a separate exec session, before deleting this sandbox.
INTERRUPT = """
import os, signal, subprocess
run = subprocess.run
def interrupt(command, **kwargs):
    result = run(command, **kwargs)
    if "index-pack" in command and result.returncode == 0:
        os.kill(os.getpid(), signal.SIGKILL)
    return result
subprocess.run = interrupt
"""

INSPECT = """
import json, os, stat
from pathlib import Path
assert not os.path.lexists("product")
assert not os.path.lexists("fork")
pack, = Path.cwd().glob("*/verify/objects/pack/*.pack")
private = pack.parents[3]
assert stat.S_IMODE(private.stat().st_mode) == 0o700 and pack.stat().st_size > 0
assert not any(p.is_file() for p in (private / "verify/refs").rglob("*"))
print(json.dumps([str(pack), pack.stat().st_size]))
"""

PUBLISH = """
import json, subprocess, sys
from pathlib import Path
head, tree, extra = sys.argv[1:]
def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
ref = "refs/heads/feature"
fork = Path("fork").resolve()
fork.mkdir()
git(fork, "init", "-q", "--bare", "--template=")
git(fork, "config", "core.logAllRefUpdates", "true")
assert not git(fork, "for-each-ref")
assert git("product", "show-ref") == head + " " + ref
assert git("product", "rev-parse", "HEAD^{tree}") == tree
git("product", "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
    "push", "--force-with-lease=" + ref + ":", str(fork), head + ":" + ref)
assert git(fork, "show-ref") == head + " " + ref
assert git(fork, "rev-parse", ref + "^{tree}") == tree
updates = git(fork, "reflog", "show", "--format=%H", ref).splitlines()
assert updates == [head]
for repo in ("product", fork):
    assert not git(repo, "fsck", "--strict", "--full", "--unreachable")
    assert extra not in git(repo, "cat-file", "--batch-all-objects", "--batch-check")
print(json.dumps(dict(head=head, tree=tree, updates=updates, excluded=extra)))
"""


# Hold both verified imports at the final directory rename. Each writer has
# already observed that product was absent. Only one may install a complete repo.
RACE = """
import errno, json, pathlib, sys, threading, types
from concurrent.futures import ThreadPoolExecutor
worker = types.ModuleType("git_transfer")
exec(sys.argv[1], worker.__dict__)
request = json.loads(sys.stdin.buffer.readline())
worker.validate(request)
data = sys.stdin.buffer.read()
barrier = threading.Barrier(2, timeout=10)
rename = pathlib.Path.rename
def simultaneous(repo, target):
    barrier.wait()
    return rename(repo, target)
pathlib.Path.rename = simultaneous
def install(_):
    try:
        worker.install(request, data, worker.PRODUCT)
        return "installed"
    except OSError as exc:
        if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
            raise
        return "occupied"
with ThreadPoolExecutor(2) as pool:
    outcomes = sorted(pool.map(install, range(2)))
assert outcomes == ["installed", "occupied"]
assert worker.git(worker.PRODUCT, "rev-parse", "HEAD").decode().strip() == request["tested"]
print(json.dumps(outcomes))
"""


def exercise(gateway: Gateway) -> None:
    """Reconcile each publisher before replacement, even after interruption."""
    prefix = "ti19-transfer-" + secrets.token_hex(2)
    with gateway.create(prefix + "s") as source:
        start, head, tree, extra = json.loads(source.run("/usr/bin/python3", "-I", "-c", SEED))
        request = dict(
            branch="feature",
            push_remote="publish",
            push_target="local/source",
            start=start,
            expected=None,
            tested=head,
            signing_required=False,
            signer=None,
        )
        unapproved = local_transfer.worker(source.command, request | {"tested": extra}, gateway.env)
        source.run("git", "-C", "product", "update-ref", "refs/heads/feature", head, extra)
        data = local_transfer.worker(source.command, request, gateway.env)
        source.record(
            "export",
            start=start,
            head=head,
            tree=tree,
            extra=extra,
            **local_transfer.metadata(data),
        )

        with gateway.create(prefix + "r") as race:
            result = race.run(
                "/usr/bin/python3",
                "-I",
                "-c",
                RACE,
                Path(git_transfer.__file__).read_text(),
                data=json.dumps(request | local_transfer.metadata(data)).encode() + b"\n" + data,
            )
            race.record("race", outcomes=json.loads(result))

        with gateway.create(prefix + "a") as first:
            initial = first.run("ls", "-A")
            for reason, pack, digest, fault in [
                ("wrong-digest", data, data, ""),
                ("unapproved", unapproved, unapproved, ""),
                ("killed", data, data, INTERRUPT),
            ]:
                payload = request | local_transfer.metadata(digest)
                if reason == "wrong-digest":
                    payload["digest"] = "0" * 64
                try:
                    first.run(
                        "/usr/bin/python3",
                        "-I",
                        "-c",
                        fault + local_transfer.PROGRAM,
                        Path(git_transfer.__file__).read_text(),
                        "receive",
                        data=json.dumps(payload).encode() + b"\n" + pack,
                    )
                except subprocess.CalledProcessError as error:
                    first.record(reason, code=error.returncode)
                else:
                    raise AssertionError(f"Accepted {reason}")
                if not fault:
                    assert first.run("ls", "-A") == initial
            pack_path, size = json.loads(first.run("/usr/bin/python3", "-I", "-c", INSPECT))
            first.record("private", pack=pack_path, size=size)

        with gateway.create(prefix + "b") as second:
            assert second.id != first.id
            assert second.run("ls", "-A") == initial
            source.verify()
            destination = second.path / "verified"
            assert (
                local_transfer.transfer(
                    source.command, second.command, request, destination, env=gateway.env
                )
                == head
            )
            assert (
                git_transfer.git(destination, "rev-parse", "HEAD^{tree}").decode().strip() == tree
            )
            reject_repeat(second, request, data)
            publication = second.run("/usr/bin/python3", "-I", "-c", PUBLISH, head, tree, extra)
            second.record("published", **json.loads(publication))


def reject_repeat(publisher: Sandbox, request: JsonObject, data: bytes) -> None:
    try:
        local_transfer.worker(
            publisher.command, request | local_transfer.metadata(data), publisher.gateway.env, data
        )
    except subprocess.CalledProcessError as error:
        publisher.record("second-writer-rejected", code=error.returncode)
    else:
        raise AssertionError("Replaced an existing publisher product")
