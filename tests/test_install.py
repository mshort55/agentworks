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

from tools import ROOT, organization


class Install(unittest.TestCase):
    def setUp(self) -> None:
        synthetic = self._testMethodName == "test_interrupted_activation"
        if not synthetic and (
            not os.environ.get("AGENTWORKS_ORG_ROOT")
            or not (ROOT / organization.MANIFEST).is_file()
        ):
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
            AGENTWORKS_ORG_ROOT=os.environ.get("AGENTWORKS_ORG_ROOT", ""),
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
        ):
            shutil.copytree(
                ROOT / directory,
                self.repo / directory,
                symlinks=True,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        for name in (".gitignore", "LICENSE"):
            shutil.copyfile(ROOT / name, self.repo / name)
        for item in (".build/", organization.MANIFEST):
            subprocess.run(
                ["git", "check-ignore", "--quiet", item], cwd=self.repo, env=self.env, check=True
            )
        self.manifest = self.repo / organization.MANIFEST
        if not synthetic:
            shutil.copyfile(ROOT / organization.MANIFEST, self.manifest)

    def action(self, code: str, *, failure: str | None = None, interrupted: bool = False) -> str:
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
        if interrupted:
            self.assertEqual(process.returncode, 72, process.stderr)
        elif failure:
            self.assertNotEqual(process.returncode, 0)
            self.assertTrue(failure in process.stderr)
        elif process.returncode:
            self.fail(process.stderr.splitlines()[-1][:150])
        return process.stdout

    def test_guided_cache(self) -> None:
        self.action("install.install()")
        (guided,) = self.codex.glob(
            "plugins/cache/agentworks/agentworks/*/skills/agentworks-guided"
        )
        for name, arg in (("publish.py", "preview"), ("resume.py", "bad-url")):
            # A rejected preview still imports adjacent modules. No network or Git commands.
            result = subprocess.run(
                [sys.executable, guided / name, arg],
                input="{}",
                env=self.env,
                text=True,
                capture_output=True,
                cwd=self.home,
                timeout=10,
            )
            if name == "publish.py":
                self.assertEqual(result.returncode, 1)
                self.assertIn("branch", result.stderr)
            else:
                self.assertEqual(json.loads(result.stdout)["next"], "clarify")
        self.assertFalse((guided / "__pycache__").exists())
        self.assertIn("Already installed", self.action("print(install.install())"))
        self.action("install.uninstall()")
        self.assertFalse(self.command.is_symlink())
        self.assertEqual(self.config.read_bytes(), self.personal)

    def test_interrupted_activation(self) -> None:
        source = self.home / "synthetic"
        source.mkdir()
        self.env["AGENTWORKS_ORG_ROOT"] = str(source)
        example = (ROOT / "organization.example.json").read_bytes()
        for name in json.loads(example)["files"]:
            path = source / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(f"---\nname: {path.parent.name}\ndescription: Synthetic\n---\nFixture")
        for command in (
            ["init", "-q", "--template="],
            ["add", "skills"],
            [
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "Synthetic",
            ],
        ):
            subprocess.run(["git", *command], cwd=source, env=self.env, check=True)
        sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=source, env=self.env, text=True
        ).strip()
        interrupt = (
            "import os; os.umask(0o022); "
            "install.release.switch = lambda *args: os._exit(72); install.install()"
        )
        self.action(interrupt, interrupted=True)
        self.assertIn("24 skills", self.action("print(install.install())"))
        first = self.current.resolve()
        self.manifest.write_bytes(example)
        self.assertTrue(organization.pin(sha, source, root=self.repo, confirm=lambda _: True))
        build = self.repo / ".build"
        build.chmod(0o755)
        self.action(interrupt, interrupted=True)
        self.assertEqual(first, self.current.resolve())
        self.assertTrue(self.command.is_symlink())
        self.assertFalse(self.command.exists())
        for directory in (build, build / "plugin", build / "cli", build / "organization"):
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        for name in json.loads(example)["files"]:
            self.assertEqual((build / "plugin" / name).stat().st_mode & 0o777, 0o600)
        # A user replacement must survive a recovery attempt.
        target = self.command.readlink()
        self.command.unlink()
        self.command.symlink_to(self.settings)
        self.action("install.install()", failure="Unexpected link")
        self.assertTrue(self.command.samefile(self.settings))
        self.command.unlink()
        self.command.symlink_to(target)
        count = 26 + len(json.loads(self.manifest.read_bytes())["skills"])
        self.assertIn(f"{count} skills", self.action("print(install.install())"))
        self.assertTrue(self.command.exists())
        for component in ("plugin", "cli"):
            self.assertEqual(
                (self.current / component / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes()
            )
        self.assertEqual(len(list(self.current.parent.glob("release-*"))), 1)
        self.action("install.uninstall()")
        self.assertFalse(self.command.is_symlink())
        self.assertEqual(self.config.read_bytes(), self.personal)

    def test_lifecycle(self) -> None:
        fixtures = Path(os.environ.get("AGENTWORKS_TEST_FIXTURES", ROOT / "tests/agentworks"))
        self.assertTrue((fixtures / "test_factory.py").is_file())
        doubles = self.home / "doubles"
        doubles.mkdir()
        for helper in fixtures.glob("*.py"):
            shutil.copy2(helper, doubles / helper.name)
        pin = self.manifest.read_bytes()
        selected = organization.selection(json.loads(pin))
        (doubles / "skill-inputs.json").write_text(json.dumps(dict(roles=selected.names)))
        self.manifest.unlink()
        self.assertIn("24 skills", self.action("print(install.install(dev=True))"))
        self.assertFalse(self.command.exists())
        self.assertFalse((self.store / "dev/bin/agentworks").exists())
        self.assertEqual(self.config.read_bytes(), self.personal)
        self.manifest.write_bytes(pin)
        count = 26 + len(json.loads(self.manifest.read_bytes())["skills"])
        self.assertIn(f"{count} skills", self.action("print(install.install())"))
        first = self.current.resolve(strict=True)
        self.assertTrue(self.command.samefile(first / "cli/bin/agentworks"))
        self.assertTrue(self.config.read_bytes().startswith(self.personal))
        self.assertIn("Already installed", self.action("print(install.install())"))
        self.assertEqual(first, self.current.resolve())
        print("Planning-only development, full stable, unchanged repeat verified", flush=True)

        self.manifest.write_bytes(b"{}")
        self.action("install.install()", failure="OrganizationError")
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

    def test_coexistence(self) -> None:
        from contextlib import chdir

        from tests.agentworks.acceptance.loopback import Request, run

        # Install a dedicated synthetic organization plugin first. The duplicate personal
        # skills let the same request prove qualified and standalone resolution.
        other = self.home / "organization"
        for name in (".agents/plugins/marketplace.json", ".codex-plugin/plugin.json"):
            target = other / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text((self.repo / name).read_text().replace("agentworks", "organization"))
        for source, root in [("organization", other), ("personal", self.codex)]:
            for name in ("tdd", "codebase-design", "to-spec", "agentworks-setup"):
                target = root / "skills" / name / "SKILL.md"
                target.parent.mkdir(parents=True)
                target.write_text(
                    f"---\nname: {name}\ndescription: {source} fixture\n---\n\nUnique {source} {name} fixture.\n"
                )
        with chdir(self.home):
            for args in (["marketplace", "add", str(other)], ["add", "organization@organization"]):
                result = subprocess.run(
                    ["codex", "plugin", *args], env=self.env, capture_output=True, timeout=30
                )
                self.assertEqual(result.returncode, 0)
        original = self.config.read_bytes()
        self.action("install.install(); staging.clean()")
        (plugin,) = self.codex.glob("plugins/cache/agentworks/agentworks/*/skills")
        (other_skills,) = self.codex.glob("plugins/cache/organization/organization/*/skills")
        count = 26 + len(json.loads(self.manifest.read_bytes())["skills"])
        self.assertEqual(len(list(plugin.glob("*/SKILL.md"))), count)
        selection = {
            "$agentworks:" + name: plugin / name / "SKILL.md"
            for name in (
                "agentworks-guided",
                "agentworks-automated",
                "ask-agentworks",
                "to-spec",
                "tdd",
            )
        }
        # Read both handoffs from the actual installed callers.
        for caller, callee in [("to-spec", "agentworks-setup"), ("tdd", "codebase-design")]:
            body = selection["$agentworks:" + caller].read_text()
            name = re.search(r"\$agentworks:" + callee + r"\b", body)
            assert name is not None
            selection[name[0]] = plugin / callee / "SKILL.md"
        selection["$organization:tdd"] = other_skills / "tdd/SKILL.md"
        selection["$tdd"] = self.codex / "skills/tdd/SKILL.md"
        prompt = " ".join(selection) + " Inspect only. No delivery or other action."
        observed: set[str] = set()

        def respond(body: Request) -> tuple[str, str]:
            for message in body["input"]:
                if message.get("role") != "user":
                    continue
                text = message["content"][0]["text"]
                if not text.startswith("<skill>"):
                    continue
                for name, path in selection.items():
                    if (
                        any(str(p) in text for p in (path, path.resolve()))
                        and path.read_text().strip() in text
                    ):
                        observed.add(name)
            return "message", "Inspected."

        with chdir(self.home):
            response = run(
                [
                    "codex",
                    "exec",
                    "--ephemeral",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "read-only",
                    prompt,
                ],
                respond,
                env={key: self.env[key] for key in ("PATH", "CODEX_HOME", "HOME")},
            )
        self.assertEqual(response.returncode, 0)
        print("Codex injected instructions and paths verified:", sorted(observed), flush=True)
        self.assertEqual(observed, set(selection))
        self.action("install.uninstall()")
        self.assertEqual(self.config.read_bytes(), original)
        self.assertTrue(selection["$organization:tdd"].is_file())
        self.assertTrue(selection["$tdd"].is_file())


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
