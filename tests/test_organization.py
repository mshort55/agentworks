"""Use synthetic objects and disposable worktrees without hooks or remotes."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import organization


class Organization(unittest.TestCase):
    def git(self, root: Path, *args: str) -> str:
        return (
            subprocess.check_output(
                ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
                cwd=root,
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )

    def commit(self) -> str:
        self.git(self.source, "add", "skills")
        self.git(self.source, "commit", "-qm", "Synthetic skills")
        return self.git(self.source, "rev-parse", "HEAD")

    def setUp(self) -> None:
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
        self.source = home / "private"
        for path in (self.root, self.source):
            path.mkdir()
            self.git(path, "init", "-q", "--template=")
        (self.root / ".gitignore").write_text("/organization.json\n/.build/\n")
        self.manifest = self.root / organization.MANIFEST
        self.example = json.loads((organization.ROOT / "organization.example.json").read_bytes())
        self.names = sorted(self.example["files"])
        os.environ["AGENTWORKS_ORG_ROOT"] = str(self.source)
        for name in self.names:
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.name == "SKILL.md":
                path.write_text(f"---\nname: {path.parent.name}\ndescription: Synthetic\n---\n")
            else:
                path.write_bytes(b"synthetic original")
        self.original = self.commit()
        self.name = next(n for n in self.names if not n.endswith("SKILL.md"))

    def test_confirm_pin(self) -> None:
        example = json.loads((organization.ROOT / "organization.example.json").read_bytes())
        for bad in (
            "../escape",
            "/absolute",
            "skills/tdd",
            "skills/also*",
            "skills/example-issues",
        ):
            with self.assertRaises(organization.OrganizationError):
                organization.selection(dict(example, skills=dict(example["skills"], commits=bad)))
        with self.assertRaises(organization.OrganizationError):
            organization.selection(dict(example, worker=["issues"]))
        with self.assertRaises(organization.MissingOrganization):
            organization.pin(self.original, root=self.root, confirm=lambda _: True)
        self.manifest.write_text(json.dumps(example))
        with self.assertRaisesRegex(organization.OrganizationError, "dummy"):
            organization.load(root=self.root)

        self.assertTrue(
            organization.pin(self.original[:12], root=self.root, confirm=lambda _: True)
        )
        before = self.manifest.read_bytes()
        self.assertEqual(json.loads(before)["revision"], self.original)
        self.assertEqual(self.manifest.stat().st_mode & 0o777, 0o600)
        (self.source / self.name).write_bytes(b"changed input")
        replacement = self.commit()

        def decline(preview: str) -> bool:
            self.assertIn(replacement, preview)
            self.assertIn(self.original, preview)
            self.assertIn("changed   " + self.name, preview)
            self.assertNotIn("changed input", preview)
            return False

        self.assertFalse(organization.pin(replacement, root=self.root, confirm=decline))
        self.assertEqual(self.manifest.read_bytes(), before)
        with (
            patch("tools.organization.os.replace", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            organization.pin(replacement, root=self.root, confirm=lambda _: True)
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertTrue(organization.pin(replacement, root=self.root, confirm=lambda _: True))
        self.assertEqual(organization.load(root=self.root).revision, replacement)
        mapping = json.loads(self.manifest.read_bytes())
        mapping["worker"].append("reference")
        self.manifest.write_text(json.dumps(mapping))
        self.assertIn("example-reference", organization.load(root=self.root).selection.worker_names)
        (self.source / mapping["skills"]["issues"] / "SKILL.md").write_text(
            "---\nname: wrong\n---\n"
        )
        with self.assertRaisesRegex(organization.OrganizationError, "declared skill name"):
            organization.pin(self.commit(), root=self.root, confirm=lambda _: True)

    def test_rebuild(self) -> None:
        with self.assertRaises(organization.MissingOrganization):
            organization.assemble(root=self.root)
        self.manifest.write_text(json.dumps(self.example))
        organization.pin(self.original, root=self.root, confirm=lambda _: True)
        reviewed = self.manifest.read_bytes()
        (self.source / self.name).write_bytes(b"new branch content")
        latest = self.commit()
        (self.source / self.name).write_bytes(b"uncommitted")
        os.environ["AGENTWORKS_ORG_ROOT"] = str(self.root / "absent")
        verified = organization.assemble(self.source, root=self.root)
        self.assertEqual(sorted(verified.files), self.names)
        self.assertEqual(
            sum(Path(name).parts[1] in verified.selection.worker_names for name in verified.files),
            len(self.names) - 1,
        )
        self.assertEqual(self.git(self.source, "rev-parse", "HEAD"), latest)
        self.assertEqual(verified.revision, self.original)
        self.git(self.root, "add", ".gitignore")
        self.git(self.root, "commit", "-qm", "Synthetic worktree")
        other = self.root.parent / "other"
        self.git(self.root, "worktree", "add", "--detach", str(other), "HEAD")
        with self.assertRaises(organization.MissingOrganization):
            organization.assemble(self.source, root=other)
        self.assertFalse((other / ".build").exists())
        stage = self.root / ".build/organization"
        generated = stage / self.name
        generated.write_bytes(b"stale")
        (stage / "unexpected").symlink_to(self.manifest)
        with self.assertRaises(organization.MissingOrganization):
            organization.assemble(saved=self.source, root=self.root)
        del os.environ["AGENTWORKS_ORG_ROOT"]
        with self.assertRaises(organization.MissingOrganization):
            organization.assemble(root=self.root)
        os.environ["AGENTWORKS_ORG_ROOT"] = str(self.source)
        organization.assemble(saved=self.source, root=self.root)
        self.assertEqual(generated.read_bytes(), b"synthetic original")
        self.assertFalse((stage / "unexpected").is_symlink())
        broken = json.loads(reviewed)
        broken["files"][self.name] = "1" * 64
        self.manifest.write_text(json.dumps(broken))
        with self.assertRaisesRegex(organization.OrganizationError, "mismatch"):
            organization.assemble(root=self.root)
        self.manifest.write_bytes(b'{"revision":"x",' + reviewed[1:])
        with self.assertRaisesRegex(organization.OrganizationError, "duplicate"):
            organization.assemble(root=self.root)
        self.manifest.write_bytes(reviewed)

        source_file = self.source / self.name
        source_file.unlink()
        source_file.symlink_to("elsewhere")
        with self.assertRaisesRegex(organization.OrganizationError, "regular files"):
            organization.pin(self.commit(), root=self.root, confirm=lambda _: True)
        organization.clean(root=self.root)
        self.assertFalse(stage.exists())
        self.assertEqual(self.manifest.read_bytes(), reviewed)
