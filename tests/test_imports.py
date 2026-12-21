"""A controlled import fixture. No upstream checkout or service access required."""

import hashlib
import io
import re
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools import typecheck
from tools.imports import CALLS, IMPORTED_PATHS, SETUP_REFERENCES, SKILLS, WORKER
from tools.imports.generate import NOTICE, ROOT, generate, validate


class Imports(unittest.TestCase):
    def test_lint_scope(self) -> None:
        typecheck.check_scope()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
            owned = {
                "automation/agentworks/cli.py",
                "new_package/module.py",
                "new_package/gui.pyw",
                "bin/agentworks",
                "bin/verify-agentworks",
                "skills/agentworks-setup/interview.py",
                "skills/agentworks-guided/publish.py",
                "tasks.py",
                "tests/agentworks/test_cli.py",
                "tools/imports/generate.py",
            }
            for name in owned:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("value = 1\n")
            imported = [f"{folder}/nested/helper.py" for folder in IMPORTED_PATHS]
            for name in imported:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("invalid upstream Python!\n")
            files = subprocess.check_output(
                ["ruff", "check", "--show-files", ".", *imported], cwd=root, text=True
            )
            self.assertEqual({str(Path(f).relative_to(root)) for f in files.splitlines()}, owned)
            subprocess.run(["ruff", "format", "--check", ".", *imported], cwd=root, check=True)

            # Both tools must see new files and launchers, even without a .py suffix.
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertTrue(typecheck.check(root, strict=True), output.getvalue())
                for name in owned:
                    (root / name).write_text(
                        "def value():\n    count: int = 'wrong'\n    return count\n"
                        "\ndef identity(item) -> object:\n    return item\n"
                    )
                self.assertFalse(typecheck.check(root, strict=True))
            for name in owned:
                self.assertIn(f"{name}:2:", output.getvalue())
                self.assertIn(f"{name}:1: ANN201", output.getvalue())
                self.assertIn(f"{name}:5: Type annotation is missing", output.getvalue())

            with redirect_stdout(io.StringIO()):
                self.assertTrue(typecheck.compare("pyright", {"old.py": ["error"]}, {"old.py": 1}))
                self.assertFalse(
                    typecheck.compare("pyright", {"old.py": ["error", "new"]}, {"old.py": 1})
                )
                self.assertFalse(typecheck.compare("pyright", {"new.py": ["error"]}, {"old.py": 1}))
                self.assertFalse(typecheck.compare("returns", {}, {"old.py": 1}))

    def test_distribution(self) -> None:
        from tools.staging import copy_skill, verify_imports

        with tempfile.TemporaryDirectory() as directory:
            skills = Path(directory)
            for name in (*SKILLS, "agentworks-setup"):
                copy_skill(ROOT / "skills", name, skills)
            verify_imports(skills)
            extra = skills / "tdd/extra"
            extra.write_text("unexpected")
            with self.assertRaisesRegex(ValueError, "distribution"):
                verify_imports(skills)
            extra.unlink()
            (skills / "pr/LICENSE").write_text("missing credit")
            with self.assertRaisesRegex(ValueError, "distribution"):
                verify_imports(skills)

    def test_regeneration(self) -> None:
        # Use the installed public layout as a fixture, with a synthetic PR notice.
        roots = [ROOT / "skills" / name for name in SKILLS] + [ROOT / "tools/imports/templates"]
        files = {
            str(path.relative_to(ROOT)): path.read_bytes()
            for root in roots
            for path in root.rglob("*")
            if path.is_file()
        }
        self.assertEqual((22, 6), (len(set(SKILLS)), len(set(WORKER))))
        self.assertTrue(set(WORKER) <= set(SKILLS))
        self.assertIn(b"Dex Horthy", files["skills/pr/CREDITS.md"])
        self.assertIn(b"Dex Horthy", files["skills/pr/SKILL.md"])
        self.assertEqual(
            files["skills/pr/LICENSE"], files["skills/tdd/LICENSE"] + b"\n" + NOTICE.read_bytes()
        )
        fixture = files | {"skills/pr/LICENSE": b"Example license\n"}
        for caller in SETUP_REFERENCES:
            path = f"skills/{caller}/SKILL.md"
            fixture[path] = (
                b"---\nname: " + caller.encode() + b"\n---\nUse `/setup-matt-pocock-skills`."
            )
        fixture["skills/tdd/SKILL.md"] = (
            b'---\nname: tdd\n---\nCall the Skill tool with "codebase-design".'
        )
        with patch("tools.imports.generate.read_upstream", return_value=fixture):
            first = generate(ROOT)
            self.assertEqual(first, generate(ROOT))
            for caller in SETUP_REFERENCES:
                path = f"skills/{caller}/SKILL.md"
                self.assertIn(b"`$agentworks:agentworks-setup`", first[path])
                self.assertNotIn(b"/setup-matt-pocock-skills", files[path])
                self.assertIn(b"/setup-matt-pocock-skills", fixture[path])
            self.assertIn(b"`$agentworks:codebase-design`", first["skills/tdd/SKILL.md"])
            self.assertIn(b"pinned `codebase-design`", first["skills/tdd/SKILL.md"])
            for caller, targets in CALLS.items():
                text = files[f"skills/{caller}/SKILL.md"].decode()
                qualified = set(re.findall(r"\$agentworks:([a-z-]+)", text))
                self.assertTrue(set(targets) <= qualified, caller)
            self.assertEqual(
                generate(ROOT, pristine=True)["skills/pr/LICENSE"], b"Example license\n"
            )
            self.assertEqual(
                first["skills/pr/LICENSE"], b"Example license\n\n" + NOTICE.read_bytes()
            )
            del fixture["skills/codebase-design/SKILL.md"]
            with self.assertRaisesRegex(ValueError, "codebase-design"):
                generate(ROOT)
        with (
            patch("tools.imports.generate.WORKER", ("tdd",)),
            self.assertRaisesRegex(ValueError, "dependency"),
        ):
            validate(files)

        helper = files["skills/diagnosing-bugs/scripts/hitl-loop.template.sh"]
        self.assertEqual(
            hashlib.sha256(helper).hexdigest(),
            "35103539fc36873eea36074769ad454f9379d6fc8b2dc0e26ce987fd3bfe5503",
        )
        with tempfile.TemporaryDirectory() as home:
            with self.assertRaisesRegex(ValueError, "upstream objects"):
                generate(Path(home) / "absent")
            run = subprocess.run(
                ["bash", "--noprofile", "--norc", "-c", helper.decode()],
                cwd=home,
                env={"HOME": home},
                input="\ny\nsynthetic error\n",
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
            self.assertIn("ERRORED=y\nERROR_MSG=synthetic error", run.stdout)
