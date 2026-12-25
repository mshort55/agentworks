"""Real Git and worker code, synthetic GitHub and transfer routes. No sandbox proof.

Run on Linux with uv run --locked unshare -Urn python -m pytest tests/infra/worker_offline.py
"""

import json
import secrets
import select
import signal
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import pytest
from agentworks import git_transfer, github_gate, sandbox, transfer
from agentworks.contracts import JsonObject

from tests.agentworks import github_service, pagination, transfer_service
from tests.agentworks.acceptance.loopback import enable_loopback

ENV = dict(
    HOME="/nonexistent",
    PATH="/usr/bin:/bin",
    GIT_CONFIG_NOSYSTEM="1",
    GIT_CONFIG_GLOBAL="/dev/null",
    GIT_ALLOW_PROTOCOL="file",
)
HOST = "coding.services.invalid"
REF = "refs/heads/" + pagination.BRANCH


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["/usr/bin/git", *args], env=ENV, cwd=repo, timeout=5, text=True
    ).strip()


class Transfer:
    def __init__(self, root: Path) -> None:
        enable_loopback()
        self.coding = root / "coding"
        self.publisher = root / "publisher"
        self.fork = root / "fork"
        self.coding.mkdir()
        self.publisher.mkdir()
        self.source = pagination.seed(self.coding)
        base = git(self.source, "rev-parse", "HEAD")
        git(self.source, "switch", "-qc", pagination.BRANCH)
        git(self.source, "remote", "add", "publish", "https://github.com/dev/app.git")
        (self.source / "pages.py").write_text(pagination.FIX)
        git(self.source, "commit", "-qam", "Handle partial pages")
        self.head = git(self.source, "rev-parse", "HEAD")
        self.tree = git(self.source, "rev-parse", "HEAD^{tree}")
        # An unrelated object in the coding checkout must stay there.
        git(self.source, "hash-object", "-w", "../plan.md")
        self.permission: JsonObject = dict(
            kind="publisher",
            operation="draft",
            source="coding",
            branch=pagination.BRANCH,
            push_remote="publish",
            push_target=pagination.FORK,
            start=base,
            expected=None,
            tested=self.head,
            signing_required=False,
            signer=None,
        )
        self.request = transfer.request(self.permission)
        git(root, "init", "-q", "--bare", "--template=", str(self.fork))
        hook = self.fork / "hooks/pre-receive"
        hook.parent.mkdir()
        hook.write_text("#!/bin/sh\ncat >> updates\n")
        hook.chmod(0o700)
        self.updates = self.fork / "updates"
        (root / "mode").write_text("normal")
        (self.publisher / "metadata").write_text('{"phase":"Ready"}')
        (self.publisher / "providers").write_text(json.dumps(sandbox.attachments("publisher")))
        assignment = dict(permission=self.permission, item={}, execution="fixture")
        (self.publisher / "assignment.json").write_text(json.dumps(assignment))
        # Only the route shape needed by the test transport. No gateway evidence.
        paths = ("info/refs", "git-upload-pack", "git-receive-pack")
        publish = dict(
            host="github.com",
            port=443,
            rules=[dict(allow=dict(path="/dev/app.git/" + path)) for path in paths],
        )
        fetch = dict(host=HOST, rules=[dict(allow=dict(method="GET", path="/pack"))])
        routes = dict(transfer=dict(endpoints=[fetch]), publish=dict(endpoints=[publish]))
        (self.publisher / "policy").write_text(json.dumps(dict(network_policies=routes)))

    @contextmanager
    def export(
        self, offered: str | None = None
    ) -> Generator[tuple[subprocess.Popen[bytes], JsonObject]]:
        token = secrets.token_hex(32)
        payload = dict(
            self.request, tested=offered or self.head, verifier=sha256(token.encode()).hexdigest()
        )
        with subprocess.Popen(
            [sys.executable, "-I", git_transfer.__file__, "export"],
            cwd=self.coding,
            env=ENV,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as proc:
            try:
                assert proc.stdin and proc.stdout
                proc.stdin.write(json.dumps(payload).encode())
                proc.stdin.close()
                assert select.select([proc.stdout], [], [], 5)[0]
                meta = json.loads(proc.stdout.readline())
                service = dict(
                    target_port=meta["port"],
                    url=f"https://{HOST}/",
                    authorization_mode="bearer_passthrough",
                )
                (self.coding / "services").write_text(json.dumps([service]))
                yield (
                    proc,
                    dict(
                        self.request,
                        token=token,
                        host=HOST,
                        size=meta["size"],
                        digest=meta["digest"],
                    ),
                )
            finally:
                proc.kill()

    def interrupt(self) -> None:
        with self.export() as (proc, _):
            proc.terminate()
            assert proc.wait(timeout=5) == -signal.SIGTERM
        assert not (self.publisher / "product").exists()
        assert not git(self.fork, "for-each-ref")

    def worker(self, operation: str, request: JsonObject) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-I",
                transfer_service.__file__,
                Path(git_transfer.__file__).read_text(),
                operation,
            ],
            input=json.dumps(request),
            text=True,
            cwd=self.publisher,
            env=dict(ENV, GH_TOKEN="openshell:resolve:env:GH_TOKEN"),
            timeout=10,
            capture_output=True,
        )

    def receive(self) -> None:
        with self.export() as (proc, request):
            received = self.worker("receive", request)
            assert received.returncode == 0, received.stderr
            assert received.stdout.strip() == self.head
            assert proc.wait(timeout=5) == 0
        product = self.publisher / "product"
        assert git(product, "rev-parse", "--is-bare-repository") == "true"
        self.verify(product)

    def receive_and_publish_once(self) -> None:
        self.receive()
        result = self.worker("push", self.request)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == self.head
        self.verify(self.fork)
        assert self.updates.read_text().splitlines() == [f"{'0' * 40} {self.head} {REF}"]

    def assert_no_import_or_push(self) -> None:
        assert not (self.publisher / "product").exists(follow_symlinks=False)
        assert not self.updates.exists()
        assert not git(self.fork, "for-each-ref")

    def verify(self, repo: Path) -> None:
        assert git(repo, "show-ref") == f"{self.head} {REF}"
        assert git(repo, "rev-parse", REF + "^{tree}") == self.tree
        assert not git(repo, "fsck", "--full", "--strict", "--unreachable", REF)


def test_interrupted_export_restarts_and_publishes_only_the_tested_tree(tmp_path: Path) -> None:
    attempt = Transfer(tmp_path)
    attempt.interrupt()
    attempt.receive_and_publish_once()


def test_interrupted_receive_retries_in_same_publisher_and_publishes_once(tmp_path: Path) -> None:
    attempt = Transfer(tmp_path)
    interrupt = tmp_path / "interrupt-receive"
    interrupt.touch()
    with attempt.export() as (proc, request):
        result = attempt.worker("receive", request)
        assert proc.wait(timeout=5) == 0
    assert result.returncode == -signal.SIGKILL and not result.stdout
    attempt.assert_no_import_or_push()

    interrupt.unlink()
    attempt.receive_and_publish_once()


def test_wrong_digest_stops_before_import(tmp_path: Path) -> None:
    attempt = Transfer(tmp_path)
    with attempt.export() as (proc, request):
        request["digest"] = "0" * 64
        result = attempt.worker("receive", request)
        assert proc.wait(timeout=5) == 0  # The exporter actually sent the pack.
        assert result.returncode == 1 and not result.stdout
    attempt.assert_no_import_or_push()


def test_publisher_head_changed_after_import_blocks_push(tmp_path: Path) -> None:
    attempt = Transfer(tmp_path)
    attempt.receive()
    product = attempt.publisher / "product"
    git(product, "update-ref", REF, attempt.request["start"], attempt.head)
    assert git(product, "rev-parse", "HEAD") == attempt.request["start"] != attempt.head
    result = attempt.worker("push", attempt.request)
    assert not attempt.updates.exists()
    assert not git(attempt.fork, "for-each-ref")
    assert result.returncode == 1 and not result.stdout


def test_publisher_cannot_borrow_close_authority(tmp_path: Path) -> None:
    attempt = Transfer(tmp_path)
    attempt.receive_and_publish_once()
    # Select Git-backed matching-refs in the existing gh adapter.
    (tmp_path / "checkout").mkdir()
    draft = tmp_path / "draft.json"
    draft.write_text(
        json.dumps(
            dict(
                pr=pagination.DRAFT,
                branch=pagination.BRANCH,
                base="main",
                destination=pagination.TARGET,
                push_target=pagination.FORK,
                head=attempt.head,
                draft=True,
                state="open",
                title=pagination.TITLE,
                body="Synthetic draft",
            )
        )
    )
    requests = tmp_path / "github-writes"
    requests.touch()

    def tool(role: str, action: str) -> JsonObject:
        permission = dict(
            attempt.permission,
            kind=role,
            owner="dev",
            pr=pagination.DRAFT,
            target=pagination.TARGET,
            base="main",
            key=pagination.ISSUE,
            operation="close-pr" if role == "close" else "draft",
        )
        (attempt.publisher / "assignment.json").write_text(json.dumps(dict(permission=permission)))
        params = dict(name="github", arguments=dict(action=action))
        message = dict(method="tools/call", id=1, jsonrpc="2.0", params=params)
        program = github_service.program(Path(github_gate.__file__).read_text())
        output = subprocess.check_output(
            [sys.executable, "-I", "-c", program],
            cwd=attempt.publisher,
            env=dict(ENV, GH_TOKEN="openshell:resolve:env:GH_TOKEN"),
            input=json.dumps(message) + "\n",
            text=True,
            timeout=10,
        )
        return json.loads(output)

    assert "result" in tool("publisher", "inspect")
    assert tool("publisher", "close")["error"]["code"] == -32602
    assert not requests.read_bytes()
    assert json.loads(draft.read_bytes())["state"] == "open"
    assert "result" in tool("close", "close")
    assert json.loads(draft.read_bytes())["state"] == "closed"
    assert requests.read_text().splitlines() == ["PATCH repos/team/app/pulls/1"]


def test_pack_with_unapproved_commit_cannot_set_a_ref(tmp_path: Path) -> None:
    attempt = Transfer(tmp_path)
    before = set(attempt.publisher.iterdir())
    git(attempt.source, "commit", "--allow-empty", "-qm", "Extra commit with the same tree")
    extra = git(attempt.source, "rev-parse", "HEAD")
    assert extra != attempt.head and git(attempt.source, "rev-parse", "HEAD^{tree}") == attempt.tree
    with attempt.export(extra) as (proc, request):
        assert request["tested"] == attempt.head
        result = attempt.worker("receive", request)
        assert proc.wait(timeout=5) == 0
    assert result.returncode == 1 and not result.stdout
    assert not attempt.updates.exists()
    assert not git(attempt.fork, "for-each-ref")
    assert set(attempt.publisher.iterdir()) == before

    git(attempt.source, "update-ref", REF, attempt.head, extra)
    attempt.receive_and_publish_once()


@pytest.mark.parametrize("populated", [False, True], ids=["empty", "prior-import"])
def test_receive_preserves_existing_product(tmp_path: Path, populated: bool) -> None:
    attempt = Transfer(tmp_path)
    product = attempt.publisher / "product"
    if populated:
        attempt.receive()
        (product / "notes").write_text("Keep for review")
    else:
        product.mkdir()

    with attempt.export() as (proc, request):
        result = attempt.worker("receive", request)
        assert proc.wait(timeout=5) == 0
    assert result.returncode == 1 and not result.stdout
    assert not attempt.updates.exists()
    if populated:
        attempt.verify(product)
        assert (product / "notes").read_text() == "Keep for review"
    else:
        assert not list(product.iterdir())


def relay_paths(attempt: Transfer, root: Path) -> tuple[list[str], list[str], Path]:
    source = ["env", "--chdir=" + str(attempt.coding)]
    publisher = ["env", "--chdir=" + str(attempt.publisher)]
    return source, publisher, root / "published"


def test_local_relay_returns_only_verified_publisher_work(tmp_path: Path) -> None:
    from tools.local_transfer import transfer as relay

    attempt = Transfer(tmp_path)
    source, publisher, destination = relay_paths(attempt, tmp_path)
    with pytest.raises(ValueError, match="separate publisher"):
        relay(source, source, attempt.permission, destination)
    assert not destination.exists()
    assert relay(source, publisher, attempt.permission, destination) == attempt.head
    for repo in (attempt.publisher / "product", destination):
        assert git(repo, "rev-parse", "HEAD^{tree}") == attempt.tree
        assert git(repo, "show-ref") == f"{attempt.head} {REF}"
        assert not git(repo, "fsck", "--strict", "--full", "--unreachable")


def test_local_relay_rejects_altered_checkout_before_import(tmp_path: Path) -> None:
    from tools.local_transfer import transfer as relay

    attempt = Transfer(tmp_path)
    source, publisher, destination = relay_paths(attempt, tmp_path)
    (attempt.source / "pages.py").write_text("untested\n")
    with pytest.raises(subprocess.CalledProcessError):
        relay(source, publisher, attempt.permission, destination)
    assert not destination.exists()
    attempt.assert_no_import_or_push()


@pytest.mark.parametrize("field", ["owner", "id"])
def test_local_sandbox_preserves_uncertain_owner(tmp_path: Path, field: str) -> None:
    from tools.local_sandbox import Gateway, Sandbox

    image = "fixture@sha256:" + "a" * 64
    cli = tmp_path / "service"
    cli.write_text(
        """#!/bin/sh
set -eu
cd "$HOME"
echo "$*" >> requests
if [ "$1 $2" = "sandbox get" ]; then cat state.json; fi
"""
    )
    cli.chmod(0o700)
    gateway = Gateway(
        [str(cli)],
        image,
        tmp_path / "policy",
        "test",
        tmp_path,
        dict(ENV, HOME=str(tmp_path)),
        docker=str(cli),
    )
    sandbox = Sandbox(gateway, "publisher", "saved", "marker", tmp_path, {})
    state = dict(
        name=sandbox.name,
        workspace="default",
        id="other" if field == "id" else sandbox.id,
        annotations=dict(agentworks="other" if field == "owner" else sandbox.owner, image=image),
    )
    (tmp_path / "state.json").write_text(json.dumps(state))
    with pytest.raises(ValueError, match="Uncertain sandbox ownership"):
        sandbox.delete()
    requests = (tmp_path / "requests").read_text().splitlines()
    assert "sandbox get publisher -o json" in requests
    assert "ps -aq --no-trunc --filter label=openshell.ai/sandbox-id=saved" in requests
    assert "volume ls -q --filter label=openshell.ai/sandbox-id=saved" in requests
    assert not any("delete" in request.split() for request in requests)
