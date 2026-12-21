"""Private installation checks. Require an isolated Linux network and reviewed inputs."""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools import fleet
from tools.build import ROOT


class Install(unittest.TestCase):
    def setUp(self):
        if not os.environ.get("AGENTIC_SDLC_ROOT") or not (ROOT / fleet.MANIFEST).is_file():
            self.skipTest("Supply an authorized local checkout and the private reviewed manifest.")
        self.assertEqual({name for _, name in socket.if_nameindex()}, {"lo"})
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.home / "source"
        self.codex = self.home / ".codex"
        self.codex.mkdir()
        self.env = dict(
            HOME=str(self.home),
            CODEX_HOME=str(self.codex),
            PATH=os.environ["PATH"],
            AGENTIC_SDLC_ROOT=os.environ["AGENTIC_SDLC_ROOT"],
            GIT_CONFIG_NOSYSTEM="1",
        )
        self.store = self.home / ".local/share/agentworks"
        self.current = self.store / "stable/current"
        self.command = self.home / ".local/bin/agentworks"
        self.settings = self.home / ".config/agentworks/deployment.json"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(
            json.dumps(
                dict(
                    playground="dev/agentworks-playground",
                    project="LAB",
                    jira_source="https://github.com/example/jira-mcp.git#" + "a" * 40,
                )
            )
        )
        self.config = self.codex / "config.toml"
        self.personal = b'# existing settings\nmodel = "gpt-5.4"\n'
        self.config.write_bytes(self.personal)
        subprocess.run(
            ["git", "init", "-q", "--template=", str(self.repo)], check=True, env=self.env
        )
        for directory in (
            "tools",
            "automation",
            "bin",
            "skills",
            ".agents/plugins",
            ".codex-plugin",
            "LICENSES",
        ):
            shutil.copytree(
                ROOT / directory,
                self.repo / directory,
                symlinks=True,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        for name in (".gitignore", "LICENSE", "NOTICE"):
            shutil.copyfile(ROOT / name, self.repo / name)
        for item in (".build/", fleet.MANIFEST):
            subprocess.run(
                ["git", "check-ignore", "--quiet", item], cwd=self.repo, env=self.env, check=True
            )
        self.manifest = self.repo / fleet.MANIFEST
        shutil.copyfile(ROOT / fleet.MANIFEST, self.manifest)

    def action(self, code, *, failure=None):
        process = subprocess.run(
            [
                sys.executable,
                "-IB",
                "-c",
                "import sys; sys.path.insert(0,'.'); from tools import install, staging\n" + code,
            ],
            cwd=self.repo,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=90,
        )
        if failure:
            self.assertNotEqual(process.returncode, 0)
            self.assertTrue(failure in process.stderr)
        elif process.returncode:
            self.fail(process.stderr.splitlines()[-1][:150])
        return process.stdout

    def test_lifecycle(self):
        fixtures = Path(os.environ.get("AGENTWORKS_TEST_FIXTURES", ROOT / "tests/agentworks"))
        self.assertTrue((fixtures / "test_factory.py").is_file())
        doubles = self.home / "doubles"
        doubles.mkdir()
        for helper in fixtures.glob("*.py"):
            shutil.copy2(helper, doubles / helper.name)
        pin = self.manifest.read_bytes()
        self.manifest.unlink()
        self.assertIn("24 skills", self.action("print(install.install(dev=True))"))
        self.assertFalse(self.command.exists())
        self.assertFalse((self.store / "dev/bin/agentworks").exists())
        self.assertEqual(self.config.read_bytes(), self.personal)
        self.manifest.write_bytes(pin)
        self.assertIn("31 skills", self.action("print(install.install())"))
        first = self.current.resolve(strict=True)
        self.assertTrue(self.command.samefile(first / "cli/bin/agentworks"))
        self.assertTrue(self.config.read_bytes().startswith(self.personal))
        self.assertIn("Already installed", self.action("print(install.install())"))
        self.assertEqual(first, self.current.resolve())
        print("Planning-only development, full stable, unchanged repeat verified", flush=True)

        self.manifest.write_bytes(b"{}")
        self.action("install.install()", failure="FleetError")
        self.manifest.write_bytes(pin)
        with (self.repo / "bin/agentworks").open("a") as script:
            script.write("\n# local upgrade\n")
        self.action(
            "from unittest.mock import patch\nwith patch('tools.install.release.switch',side_effect=InterruptedError): install.install()",
            failure="InterruptedError",
        )
        self.assertTrue(self.command.samefile(first / "cli/bin/agentworks"))
        self.assertEqual(self.current.resolve(), first)
        self.action("install.install()")
        self.assertNotEqual(self.current.resolve(), first)
        self.assertIn("local upgrade", self.command.read_text())
        self.action("install.install(dev=True)")
        dev = self.store / "dev/bin/agentworks"
        self.assertTrue(dev.exists() and not dev.samefile(self.command))
        self.action("install.uninstall(dev=True); staging.clean()")
        self.assertFalse(dev.exists())
        self.assertTrue(self.command.exists())
        self.assertTrue(self.manifest.read_bytes() == pin)
        self.assertFalse((self.repo / ".build/cli").exists())
        print(
            "Rejected input, interrupted upgrade, verified replacement, development isolation and cleanup verified",
            flush=True,
        )

        hidden = self.home / "away"
        self.repo.rename(hidden)
        self.assertFalse(self.repo.exists())
        try:
            result = subprocess.run(
                [sys.executable, "-IB", "-c", INSTALLED, str(doubles), str(self.command)],
                cwd=self.home,
                env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"},
                capture_output=True,
                text=True,
                timeout=150,
            )
            if result.returncode:
                frames = re.findall(
                    r'File "(?:[^"]*/)?([^/"]+)", line (\d+), in (\w+)', result.stderr
                )
                state = re.findall(
                    r'"(?:blocker|first_incomplete|state)":\s*"([a-z-]+)"', result.stderr
                )
                self.fail(f"Installed CLI failed in {frames[-7:]} {state[:5]}")
            self.assertIn("validated submitted revised", result.stdout)
        finally:
            hidden.rename(self.repo)
        print(
            "Installed CLI validated, submitted and revised with isolated services after removal of checkout path",
            flush=True,
        )
        self.action("staging.build(); install.uninstall()")
        self.assertFalse(self.command.is_symlink() or self.current.exists())
        self.assertTrue(self.settings.exists())
        self.assertEqual(self.config.read_bytes(), self.personal)
        self.assertTrue(self.manifest.read_bytes() == pin)


INSTALLED = """
import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import test_factory
test_factory.ROOT=Path(sys.argv[2]).resolve().parents[1]
fixture=test_factory.FactoryFixture()
try:
    fixture.setUp()
    args=[*fixture.selection,"--plan","plan.txt"]
    validation=fixture.cli("validate",*args).strip()
    assert "/validations/" in validation
    fixture.plan.write_text("Incomplete plan")
    link=fixture.cli("submit",*args).strip()
    assert "/runs/" in link
    rev=json.loads(fixture.cli("status",link))["revision"]
    fixture.plan.write_text("Revised incomplete plan")
    fixture.cli("revise",link,"--revision",rev,*args)
    assert json.loads(fixture.cli("status",link))["revision"] != rev
    print("validated submitted revised")
finally:
    fixture.doCleanups()
"""
