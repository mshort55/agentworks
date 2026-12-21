"""Public packaging must not read local inputs, logs or ignored working files."""

import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from tests.fixtures import plant_markers
from tools import build


def inspect_package(content, logs, markers):
    with ZipFile(io.BytesIO(content)) as archive:
        if sorted(archive.namelist()) != sorted(build.PUBLIC_FILES):
            raise ValueError("Unexpected public files")
        if any(marker in logs or marker in content for marker in markers):
            raise ValueError("Private value exposed")
        for entry in archive.namelist():
            data = archive.read(entry)
            if any(marker in data for marker in markers):
                raise ValueError("Private value exposed")


class Privacy(unittest.TestCase):
    def test_public_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            index = checkout / ".index"
            env = {
                "GIT_INDEX_FILE": str(index),
                "PATH": "/usr/bin:/bin",
                "HOME": tmp,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_ALLOW_PROTOCOL": "file",
            }
            for command in (["read-tree", "HEAD"], ["checkout-index", "--all", f"--prefix={tmp}/"]):
                subprocess.run(
                    ["git", *command], cwd=build.ROOT, env=env, check=True, capture_output=True
                )
            # A local disposable commit gives the package task its only source.
            for command in (
                ["init", "-q", "--template="],
                ["add", "--", *build.PUBLIC_FILES],
                [
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=test@example.invalid",
                    "commit",
                    "-qm",
                    "Public fixture",
                ],
            ):
                subprocess.run(
                    ["git", *command],
                    cwd=checkout,
                    check=True,
                    capture_output=True,
                    env={k: v for k, v in env.items() if k != "GIT_INDEX_FILE"},
                )
            values = tuple(plant_markers(checkout).values())
            run = subprocess.run(
                [sys.executable, "-B", "-c", "from tools.build import package; print(package())"],
                cwd=checkout,
                capture_output=True,
                check=True,
                env={k: v for k, v in env.items() if k != "GIT_INDEX_FILE"},
            )
            content = (checkout / build.ARCHIVE.relative_to(build.ROOT)).read_bytes()
            inspect_package(content, run.stdout + run.stderr, values)
            with self.assertRaises(ValueError):
                inspect_package(content, values[0], values)
            leaked = io.BytesIO(content)
            with ZipFile(leaked, "a") as archive:
                archive.writestr("private", values[1])
            with self.assertRaises(ValueError):
                inspect_package(leaked.getvalue(), b"", values)
