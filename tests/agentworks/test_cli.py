"""Preview and authorized setup through the same command used by the Automated skill."""

import json
import subprocess
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from typing import TypedDict

from test_factory import ROOT


class SetupResult(TypedDict):
    state: str
    steps: dict[str, str]
    responsible: str
    action: str
    cli_version: str
    next_action: str
    blocker: str


class SetupCLI(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = dict(
            HOME=tmp.name,
            PATH=tmp.name,
            AGENTWORKS_CLI_SHA256="a" * 64,
            AGENTWORKS_CLI_IMAGE_DIGEST="sha256:" + "b" * 64,
        )
        (self.home / "python3").symlink_to("/usr/bin/python3")
        self.binary = self.home / "artifact"
        self.binary.write_text('#!/bin/sh\n[ "$*" = --version ] && echo openshell 0.1.12-rhaiv.3\n')
        self.env["AGENTWORKS_CLI_SHA256"] = sha256(self.binary.read_bytes()).hexdigest()
        self.installed = self.home / ".local/share/agentworks/bin/openshell"
        self.engine = self.home / "docker"
        self.engine.write_text("""#!/bin/sh
set -eu
case "$1" in
  info) exit 0 ;;
  create)
    [ "$2" = quay.io/opendatahub/odh-openshell-cli@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb ]
    echo created >> "$HOME/created"
    echo 0123456789abcdef ;;
  cp)
    [ "$2" = 0123456789abcdef:/usr/local/bin/openshell ]
    /bin/cp "$HOME/artifact" "$3" ;;
  rm)
    [ "$2" = 0123456789abcdef ]
    echo removed >> "$HOME/removed" ;;
  *) exit 1 ;;
esac
""")
        self.engine.chmod(0o700)

    def run_setup(self, *args: str, success: bool = False) -> SetupResult:
        p = subprocess.run(
            [ROOT / "bin/agentworks", "setup", *args],
            cwd=self.home,
            env=self.env,
            text=True,
            input="unread",
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(success, p.returncode == 0, p.stdout + p.stderr)
        self.assertEqual("", p.stderr)
        self.assertNotIn("sensitive", p.stdout)
        self.assertIn("--json", args)
        return json.loads(p.stdout)

    def test_fresh_preview_reports_prerequisites_without_installing(self) -> None:
        before = set(self.home.iterdir())
        data = self.run_setup("--plan", "--json", success=True)
        self.assertEqual(
            ("planned", "install", "developer", "command"),
            (data["state"], data["steps"]["cli"], data["responsible"], data["action"]),
        )
        self.assertEqual("v0.1.12-rhaiv.3", data["cli_version"])
        self.assertEqual("agentworks setup --json", data["next_action"])
        self.assertEqual(before, set(self.home.iterdir()))
        self.engine.write_text("#!/bin/sh\nexit 1\n")
        blocked = self.run_setup("--plan", "--json")
        self.assertEqual("cli-engine", blocked["blocker"])
        self.assertIn("Docker", blocked["next_action"])
        self.assertEqual(before, set(self.home.iterdir()))

    def test_install_reuse_upgrade_and_integrity(self) -> None:
        self.assertEqual("installed", self.run_setup("--json")["steps"]["cli"])
        self.assertEqual(self.binary.read_bytes(), self.installed.read_bytes())
        self.assertEqual("reuse", self.run_setup("--plan", "--json")["steps"]["cli"])
        self.assertEqual("created\n", (self.home / "created").read_text())
        self.installed.write_bytes(b"earlier build")
        self.assertEqual(
            "upgrade", self.run_setup("--plan", "--json", success=True)["steps"]["cli"]
        )
        self.assertEqual(b"earlier build", self.installed.read_bytes())
        self.assertEqual("upgraded", self.run_setup("--json")["steps"]["cli"])
        self.assertEqual(self.binary.read_bytes(), self.installed.read_bytes())
        old = self.installed.read_bytes()
        self.env["AGENTWORKS_CLI_SHA256"] = "0" * 64
        self.binary.write_text(
            '#!/bin/sh\necho sensitive > "$HOME/executed"\necho openshell 1.0.0\n'
        )
        self.assertEqual("cli-build", self.run_setup("--json")["blocker"])
        self.assertFalse((self.home / "executed").exists())
        self.env["AGENTWORKS_CLI_SHA256"] = sha256(self.binary.read_bytes()).hexdigest()
        self.assertEqual("cli-build", self.run_setup("--json")["blocker"])
        self.assertEqual(old, self.installed.read_bytes())
        self.assertEqual(4, len((self.home / "removed").read_text().splitlines()))
