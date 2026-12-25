"""Observe publication via the installed Actions workflow and disposable Git remotes."""

import json
import subprocess
import unittest
from collections.abc import Callable
from typing import TypedDict

from test_delivery import DeliveryFixture
from test_factory import ROOT
from transfer_service import git


class Transfer(DeliveryFixture):
    def test_publisher_receives_only_the_verified_commit_after_restart(self) -> None:
        run = self.submit()
        self.assertEqual("checks", run["stage"], run.get("error"))
        (transfer,) = self.events("transfer")
        self.assertTrue(transfer["bare"])
        self.assertEqual(run["verification"]["tested"], transfer["tested"])
        self.assertEqual(
            [run["sandbox"], run["sandbox"]], [e["source"] for e in self.events("stop-source")]
        )
        self.assertEqual(1, len(self.events("start-source")))
        self.assertEqual(1, len(self.events("delete-service")))
        self.assertEqual(1, len(self.events("push")))

    def test_racing_creation_cannot_advance_even_an_ancestor_of_the_tested_commit(self) -> None:
        run = self.submit("race")
        self.assertEqual("failed", run["status"])
        self.assertEqual("draft", run["stage"])
        self.assertFalse(self.events("push"))
        self.assertFalse(self.events("draft-open"))
        tip = subprocess.check_output(
            ["git", "rev-parse", run["implementation"]["branch"]],
            cwd=self.home / "fork",
            text=True,
            env=self.env,
        ).strip()
        self.assertEqual(run["implementation"]["start"], tip)

    def test_uncertain_service_cleanup_stops_source_and_blocks_push_until_reconciled(self) -> None:
        (self.home / "fail-unexpose").touch()
        run = self.submit()
        self.assertEqual("failed", run["status"])
        source = self.home / run["sandbox"]
        self.assertEqual("Stopped", json.loads((source / "metadata").read_bytes())["phase"])
        self.assertTrue((source / "services").exists())
        self.assertFalse(self.events("push"))
        (self.home / "fail-unexpose").unlink()
        self.cli("retry", run["link"])
        self.assertEqual(1, len(self.events("implement")))
        self.assertEqual(1, len(self.events("push")))
        self.assertEqual(2, len(self.events("delete-service")))
        self.assertFalse(source.exists())

    def test_retry_waits_for_the_review_reply_even_without_a_publisher(self) -> None:
        refuse = self.home / "fail-reply-cleanup"
        refuse.touch()
        run = self.submit()
        self.assertEqual(("review-post", "failed"), (run["stage"], run["status"]), run.get("error"))
        (old,) = [p.parent for p in self.home.glob("aw-*/role") if p.read_text() == "reply"]
        self.assertEqual("Ready", json.loads((old / "metadata").read_bytes())["phase"])
        before = len(self.requests())
        self.cli("retry", run["link"], success=False)
        calls = [r[6:] for r in self.requests()[before:] if r[5:6] == ["sandbox"]]
        self.assertEqual([], [c for c in calls if c[0] in ("create", "exec")])
        self.assertEqual([old.name], [c[1] for c in calls if c[0] == "delete"])
        self.assertEqual(run, json.loads(self.cli("status", run["link"])))
        refuse.unlink()

        claim = json.loads((self.checkout / "sandboxes" / f"{old.name}.json").read_bytes())
        key = f"sandboxes/executions/{claim['execution']}.json"
        index = self.checkout / key
        saved = index.read_bytes()
        self.assertIn(old.name, json.loads(saved))
        index.unlink()
        before = len(self.requests())
        self.cli("retry", run["link"], success=False)
        attempts = self.requests()[before:]
        self.assertTrue(any("GET" in r and r[2].endswith("/contents/" + key) for r in attempts))
        self.assertEqual([], [r for r in attempts if r[5:6] == ["sandbox"]])
        self.assertEqual("Ready", json.loads((old / "metadata").read_bytes())["phase"])
        self.assertEqual(run, json.loads(self.cli("status", run["link"])))

        index.write_bytes(saved)
        self.cli("retry", run["link"])
        self.assertFalse(old.exists())
        self.assertEqual("checks", json.loads(self.cli("status", run["link"]))["stage"])

    def test_retry_waits_for_failed_publisher_cleanup(self) -> None:
        interrupt = self.home / "interrupt-receive"
        refuse = self.home / "fail-publisher-cleanup"
        interrupt.touch()
        refuse.touch()
        run = self.submit()
        self.assertEqual(("draft", "failed"), (run["stage"], run["status"]), run.get("error"))
        source = self.home / run["sandbox"]
        self.assertEqual("Stopped", json.loads((source / "metadata").read_bytes())["phase"])
        self.assertFalse((source / "services").exists())
        tested = run["verification"]["tested"]
        tree = git(source / "product", "rev-parse", tested + "^{tree}")
        (old,) = [p.parent for p in self.home.glob("aw-*/role") if p.read_text() == "publisher"]
        metadata = old / "metadata"
        original = json.loads(metadata.read_bytes())
        self.assertEqual("Ready", original["phase"])
        self.assertTrue(any(old.rglob("*.pack")))
        self.assertFalse((old / "product").exists())
        self.assertFalse(self.events("push"))
        self.assertFalse(self.events("draft-open"))
        interrupt.unlink()

        def sandboxes(since: int) -> list[list[str]]:
            return [
                row[6:]
                for row in self.requests()[since:]
                if row[0] == "openshell" and row[5:6] == ["sandbox"]
            ]

        def blocked(expected_deletes: list[str]) -> bytes:
            before = len(self.requests())
            result = subprocess.run(
                [ROOT / "bin/agentworks", "retry", run["link"]],
                env=self.env,
                cwd=self.home,
                capture_output=True,
            )
            calls = sandboxes(before)
            self.assertEqual([], [c[c.index("--name") + 1] for c in calls if c[0] == "create"])
            self.assertFalse(any(c[0] == "exec" for c in calls))
            self.assertEqual(expected_deletes, [c[1] for c in calls if c[0] == "delete"])
            self.assertNotEqual(0, result.returncode)
            self.assertEqual(run, json.loads(self.cli("status", run["link"])))
            self.assertFalse(self.events("push"))
            self.assertFalse(self.events("draft-open"))
            return result.stderr

        blocked([old.name])
        self.assertEqual(original, json.loads(metadata.read_bytes()))
        refuse.unlink()
        metadata.write_text(json.dumps(dict(original, id="different-owner")))
        blocked([])
        self.assertEqual("different-owner", json.loads(metadata.read_bytes())["id"])
        metadata.write_text(json.dumps(original))

        claim = json.loads((self.checkout / "sandboxes" / f"{old.name}.json").read_bytes())
        key = f"sandboxes/executions/{claim['execution']}.json"
        index = self.checkout / key
        saved = index.read_bytes()
        earlier = json.loads(saved)
        earlier.remove(old.name)
        self.assertTrue(earlier)
        for damaged in (b"", b"[]", b"{}", json.dumps(earlier).encode(), None):
            if damaged is None:
                index.unlink()
            else:
                index.write_bytes(damaged)
            before = len(self.requests())
            blocked([])
            self.assertEqual(original, json.loads(metadata.read_bytes()))
            self.assertTrue(
                any(
                    "GET" in row and row[2].endswith("/contents/" + key)
                    for row in self.requests()[before:]
                ),
                damaged,
            )
        publisher = self.checkout / f"sandboxes/publishers/{claim['execution']}.json"
        recorded = publisher.read_bytes()
        publisher.unlink()
        # No history, then an older index missing the publisher. Neither proves no launch.
        blocked([])
        index.write_text(json.dumps(earlier))
        blocked([])
        index.write_bytes(saved)
        publisher.write_bytes(b"")
        self.assertIn(b"Restore the publisher reservation", blocked([]))
        self.assertEqual(original, json.loads(metadata.read_bytes()))
        publisher.write_bytes(recorded)

        before = len(self.requests())
        self.cli("retry", run["link"])
        calls = sandboxes(before)
        replacement = next(i for i, c in enumerate(calls) if "role=publisher" in c)
        deleted = calls.index(["delete", old.name])
        checked = next(i for i, c in enumerate(calls) if i > deleted and c[:2] == ["get", old.name])
        self.assertTrue(any(c[0] == "list" for c in calls[checked + 1 : replacement]))
        self.assertFalse(old.exists())
        (push,) = self.events("push")
        self.assertNotEqual(old.name, push["sandbox"])
        self.assertEqual(1, len(self.events("implement")))
        self.assertEqual(1, len(self.events("draft-open")))
        branch = run["implementation"]["branch"]
        self.assertEqual(tested, git(self.home / "fork", "rev-parse", branch))
        self.assertEqual(tree, git(self.home / "fork", "rev-parse", branch + "^{tree}"))
        self.assertEqual(tested, json.loads((self.home / "draft.json").read_bytes())["head"])
        self.assertEqual("checks", json.loads(self.cli("status", run["link"]))["stage"])


class Metadata(TypedDict):
    port: int
    size: int
    digest: str


class ServiceWorker(unittest.TestCase):
    """Exercise the worker subprocess with Git repositories and a loopback client."""

    def setUp(self) -> None:
        import tempfile
        from pathlib import Path

        import pagination

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.product = pagination.seed(self.root)
        self.worker = Path(__file__).resolve().parents[2] / "automation/agentworks/git_transfer.py"
        self.env = dict(
            HOME=temp.name,
            PATH="/usr/bin:/bin",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL="/dev/null",
        )
        self.start = self.git("rev-parse", "HEAD")
        self.git("remote", "add", "publish", "https://github.com/dev/app.git")
        (self.product / "pages.py").write_text(pagination.FIX)
        self.git("commit", "-asm", "Exercise tested transfer")

    def git(self, *args: str) -> str:
        return subprocess.check_output(
            ["git", *args], env=self.env, cwd=self.product, text=True
        ).strip()

    def export(
        self, *, request: Callable[[Metadata], None] | None = None, **changes: object
    ) -> bytes:
        import sys
        from hashlib import sha256

        value = dict(
            tested=self.git("rev-parse", "HEAD"),
            expected=None,
            start=self.start,
            branch="main",
            push_target="dev/app",
            push_remote="publish",
            signing_required=False,
            signer=None,
            verifier=sha256(b"single-use").hexdigest(),
        )
        with subprocess.Popen(
            [sys.executable, "-I", self.worker, "export"],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as process:
            try:
                assert process.stdin is not None and process.stdout is not None
                process.stdin.write(json.dumps(dict(value, **changes)).encode())
                process.stdin.close()
                metadata = process.stdout.readline()
                if request is not None:
                    request(json.loads(metadata))
                    process.wait(timeout=5)
                return metadata
            finally:
                process.kill()

    def test_source_refuses_changed_remote_after_verification(self) -> None:
        self.git("remote", "set-url", "--push", "publish", "https://github.com/dev/unrelated.git")
        self.assertFalse(self.export())

    def test_verify_signer_and_all_new_commits_using_only_the_approved_public_key(self) -> None:
        key = self.root / "fixture"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True, env=self.env
        )
        signer = " ".join(key.with_suffix(".pub").read_text().split()[:2])
        self.git("config", "gpg.format", "ssh")
        self.git("config", "user.signingkey", str(key))
        unsigned = self.git("rev-parse", "HEAD")
        self.git("commit", "--allow-empty", "-S", "-m", "Sign only the tip")
        self.assertFalse(self.export(signing_required=True, signer=signer))
        self.assertTrue(self.export(signing_required=True, signer=signer, start=unsigned))
        self.assertFalse(
            self.export(signing_required=True, signer="ssh-ed25519 " + "B" * 68, start=unsigned)
        )

    def test_ignore_hostile_config_and_reject_dirty_or_unsupported_sources(self) -> None:
        trap = self.root / "executed"
        hook = self.product / ".git/hooks/pre-push"
        hook.write_text("#!/bin/sh\ntouch " + str(trap) + "\n")
        hook.chmod(0o700)
        self.git("config", "core.fsmonitor", str(hook))
        self.git("config", "filter.trap.clean", str(hook))
        (self.product / ".git/info/attributes").write_text("pages.py filter=trap\n")
        self.assertTrue(self.export())
        self.assertFalse(self.export(tested=self.start))
        self.assertFalse(self.export(branch="other"))
        self.assertFalse(self.export(expected="a" * 40))
        content = self.product / "pages.py"
        before = content.read_bytes()
        content.write_text("dirty")
        self.assertFalse(self.export())
        content.write_bytes(before)
        (self.product / ".git/objects/info/alternates").write_text("/tmp\n")
        self.assertFalse(self.export())
        self.assertFalse(trap.exists())

    def test_service_rejects_another_bearer_and_releases_the_pack_only_once(self) -> None:
        from hashlib import sha256
        from http.client import HTTPConnection

        def fetch(metadata: Metadata, bearer: str) -> tuple[int, bytes]:
            connection = HTTPConnection("127.0.0.1", metadata["port"], timeout=2)
            try:
                connection.request("GET", "/pack", headers={"Authorization": "Bearer " + bearer})
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()

        def deny(metadata: Metadata) -> None:
            status, data = fetch(metadata, "unrelated")
            self.assertEqual(403, status)
            self.assertNotIn(b"PACK", data)

        def receive(metadata: Metadata) -> None:
            status, data = fetch(metadata, "single-use")
            self.assertEqual(200, status)
            self.assertEqual(b"PACK", data[:4])
            self.assertEqual(metadata["digest"], sha256(data).hexdigest())

        self.export(request=deny)
        receipt = json.loads(self.export(request=receive))
        with self.assertRaises(ConnectionRefusedError):
            fetch(receipt, "single-use")
