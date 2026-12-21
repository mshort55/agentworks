"""Use synthetic objects and disposable worktrees without hooks or remotes."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import fleet


class Fleet(unittest.TestCase):
    def git(self, root, *args):
        return (
            subprocess.check_output(
                ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
                cwd=root,
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )

    def commit(self):
        self.git(self.source, "add", "skills")
        self.git(self.source, "commit", "-qm", "Synthetic skills")
        return self.git(self.source, "rev-parse", "HEAD")

    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "HOME": str(home),
                    "PATH": os.environ["PATH"],
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "Test",
                    "GIT_AUTHOR_EMAIL": "test@example.invalid",
                    "GIT_COMMITTER_NAME": "Test",
                    "GIT_COMMITTER_EMAIL": "test@example.invalid",
                },
                clear=True,
            )
        )
        self.root = home / "agentworks"
        self.source = home / "agentic-sdlc"
        for path in (self.root, self.source):
            path.mkdir()
            self.git(path, "init", "-q", "--template=")
        (self.root / ".gitignore").write_text("/fleet-dependencies.json\n/.build/\n")
        self.manifest = self.root / fleet.MANIFEST
        for name in fleet.REQUIRED_PATHS:
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic original")
        self.original = self.commit()
        self.name = fleet.REQUIRED_PATHS[0]

    def test_confirm_pin(self):
        example = json.loads((fleet.ROOT / "fleet-dependencies.example.json").read_bytes())
        self.assertEqual(sorted(example["files"]), list(fleet.REQUIRED_PATHS))
        self.manifest.write_text(json.dumps(example))
        with self.assertRaisesRegex(fleet.FleetError, "dummy"):
            fleet.load(root=self.root)

        self.assertTrue(fleet.pin(self.original[:12], root=self.root, confirm=lambda _: True))
        before = self.manifest.read_bytes()
        self.assertEqual(json.loads(before)["revision"], self.original)
        self.assertEqual(self.manifest.stat().st_mode & 0o777, 0o600)
        (self.source / self.name).write_bytes(b"changed input")
        replacement = self.commit()

        def decline(preview):
            self.assertIn(replacement, preview)
            self.assertIn(self.original, preview)
            self.assertIn("changed   " + self.name, preview)
            self.assertNotIn("changed input", preview)
            return False

        self.assertFalse(fleet.pin(replacement, root=self.root, confirm=decline))
        self.assertEqual(self.manifest.read_bytes(), before)
        with patch("tools.fleet.os.replace", side_effect=OSError), self.assertRaises(OSError):
            fleet.pin(replacement, root=self.root, confirm=lambda _: True)
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertTrue(fleet.pin(replacement, root=self.root, confirm=lambda _: True))
        self.assertEqual(fleet.load(root=self.root).revision, replacement)

    def test_rebuild(self):
        with self.assertRaises(fleet.MissingFleet):
            fleet.assemble(root=self.root)
        fleet.pin(self.original, root=self.root, confirm=lambda _: True)
        reviewed = self.manifest.read_bytes()
        (self.source / self.name).write_bytes(b"new branch content")
        latest = self.commit()
        (self.source / self.name).write_bytes(b"uncommitted")
        os.environ["AGENTIC_SDLC_ROOT"] = str(self.root / "absent")
        verified = fleet.assemble(self.source, root=self.root)
        self.assertEqual(len(verified.files), 18)
        self.assertEqual(
            sum(Path(name).parts[1] in fleet.WORKER_SKILLS for name in verified.files), 17
        )
        self.assertEqual(self.git(self.source, "rev-parse", "HEAD"), latest)
        self.assertEqual(verified.revision, self.original)
        self.git(self.root, "add", ".gitignore")
        self.git(self.root, "commit", "-qm", "Synthetic worktree")
        other = self.root.parent / "other"
        self.git(self.root, "worktree", "add", "--detach", str(other), "HEAD")
        with self.assertRaises(fleet.MissingFleet):
            fleet.assemble(self.source, root=other)
        self.assertFalse((other / ".build").exists())
        stage = self.root / ".build/fleet"
        generated = stage / self.name
        generated.write_bytes(b"stale")
        (stage / "unexpected").symlink_to(self.manifest)
        with self.assertRaises(fleet.MissingFleet):
            fleet.assemble(saved=self.source, root=self.root)
        del os.environ["AGENTIC_SDLC_ROOT"]
        fleet.assemble(saved=self.source, root=self.root)
        self.assertEqual(generated.read_bytes(), b"synthetic original")
        self.assertFalse((stage / "unexpected").is_symlink())
        broken = json.loads(reviewed)
        broken["files"][self.name] = "1" * 64
        self.manifest.write_text(json.dumps(broken))
        with self.assertRaisesRegex(fleet.FleetError, "mismatch"):
            fleet.assemble(root=self.root)
        self.manifest.write_bytes(b'{"revision":"x",' + reviewed[1:])
        with self.assertRaisesRegex(fleet.FleetError, "duplicate"):
            fleet.assemble(root=self.root)
        self.manifest.write_bytes(reviewed)

        source_file = self.source / self.name
        source_file.unlink()
        source_file.symlink_to("elsewhere")
        with self.assertRaisesRegex(fleet.FleetError, "regular files"):
            fleet.pin(self.commit(), root=self.root, confirm=lambda _: True)
        fleet.clean(root=self.root)
        self.assertFalse(stage.exists())
        self.assertEqual(self.manifest.read_bytes(), reviewed)
