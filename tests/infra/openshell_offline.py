"""Explicit, offline prerequisites for docs/local-openshell.md. No sandbox execution."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from automation.agentworks import image, openshell, release, sandbox
from automation.agentworks.contracts import JsonObject
from tools import ROOT, staging


def trial_policy() -> JsonObject:
    """Extend the coding base with one read from a disposable local listener."""
    endpoint = dict(
        host="worker.test",
        port=443,
        protocol="rest",
        enforcement="enforce",
        rules=[dict(allow=dict(method="GET", path="/permitted"))],
    )
    listener = dict(
        name="listener", endpoints=[endpoint], binaries=[dict(path="/usr/bin/python3.12")]
    )
    return dict(sandbox.BASE, network_policies=dict(listener=listener))


class OpenShell(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        binary = shutil.which("openshell")
        if not binary:
            self.fail("OpenShell CLI unavailable on PATH")
        self.command = ["unshare", "-Urn", str(Path(binary).resolve())]

    def offline(self, *args: str | Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*self.command, *args],
            env=dict(
                HOME=str(self.home),
                XDG_CONFIG_HOME=str(self.home / ".config"),
                TMPDIR=str(self.home),
                OPENSHELL_NO_BROWSER="1",
                PATH="/usr/bin:/bin",
            ),
            cwd=self.home,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )

    def test_listener_policy_parses_offline(self) -> None:
        path = self.home / "policy.yaml"
        path.write_text(json.dumps(trial_policy()))
        valid = self.offline("policy", "lint", path)
        self.assertEqual(valid.returncode, 0, valid.stderr)
        path.write_text(json.dumps(dict(trial_policy(), version="invalid")))
        invalid = self.offline("policy", "lint", path)
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("version", invalid.stderr)

    def test_cli_version_matches_gateway_requirement(self) -> None:
        cli = self.offline("--version")
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertIn(
            cli.stdout.strip(),
            ("openshell " + openshell.VERSION, "openshell " + openshell.VERSION.removeprefix("v")),
        )


class WorkerInputs(unittest.TestCase):
    def test_worker_build_identifies_staged_jira_revision(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for name in (*release.WORKER, "agentworks-guided"):
                skill = root / "skills" / name
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text("Synthetic fixture\n")
            tags: set[str] = set()
            for revision in ("a" * 40, "b" * 40):
                stage = root / revision
                source = "https://github.com/example/jira-mcp.git#" + revision
                staging.stage_runtime(ROOT, stage, root / "skills", jira_source=source)
                worker = stage / "automation/worker"
                context = {name: (worker / name).read_bytes() for name in image.context()}
                self.assertIn(f"ADD {source} /src".encode(), context["Dockerfile"])
                tags.add(
                    image.tag(image.inputs(context, {"AGENTWORKS_WORKER_BASE": "worker.test/base"}))
                )
            self.assertEqual(len(tags), 2)
