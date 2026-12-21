"""Produce the public source archive from reviewed Git blobs only."""

import os
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".build"
ARCHIVE = BUILD / "agentworks-source.zip"
PUBLIC_FILES = tuple(Path(__file__).with_name("public-files.txt").read_text().splitlines())


def git(*args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=ROOT)


def check_build_directory():
    if BUILD.is_symlink() or (BUILD.exists() and not BUILD.is_dir()):
        raise ValueError("Expected a local .build directory")


def package():
    check_build_directory()
    BUILD.mkdir(mode=0o700, exist_ok=True)
    revision = git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    committed = git("cat-file", "blob", f"{revision}:tools/public-files.txt").decode().splitlines()
    if list(PUBLIC_FILES) != sorted(set(committed)) or list(PUBLIC_FILES) != committed:
        raise ValueError("Review and commit the public file list before packaging")
    with tempfile.TemporaryDirectory(dir=BUILD) as staging:
        output = Path(staging) / ARCHIVE.name
        with ZipFile(output, "w") as archive:
            for name in PUBLIC_FILES:
                if (
                    not name
                    or name.startswith(("/", ".build/", ".scratch/", ".git/"))
                    or name == "organization.json"
                    or name.endswith("-dependencies.json")
                    or ".." in Path(name).parts
                    or "\\" in name
                    or ":" in name
                ):
                    raise ValueError("Unsafe public input")
                entry = git("ls-tree", revision, "--", name)
                if not entry.startswith((b"100644 blob ", b"100755 blob ")):
                    raise ValueError(f"Missing or unsafe public input {name}")
                info = ZipInfo(name)
                info.external_attr = int(entry[:6], 8) << 16
                archive.writestr(info, git("cat-file", "blob", f"{revision}:{name}"), ZIP_DEFLATED)
        os.replace(output, ARCHIVE)
    return ARCHIVE


def clean():
    check_build_directory()
    ARCHIVE.unlink(missing_ok=True)
