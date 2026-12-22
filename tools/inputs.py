"""Identify the files staged for a local candidate or synthetic installation."""

import os
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path


@dataclass(frozen=True)
class Input:
    path: Path
    data: bytes
    executable: bool

    def identity(self) -> bytes:
        return (
            bytes([self.executable]) + os.fsencode(self.path) + b"\0" + sha256(self.data).digest()
        )


def inputs(root: Path, *directories: str) -> Iterator[Input]:
    for name in directories:
        folder = root / name
        if folder.resolve() != folder:
            raise ValueError("Use regular directories for staged inputs")
        for path in [folder] if folder.is_file() else sorted(folder.rglob("*")):
            relative = path.relative_to(root)
            if "__pycache__" in relative.parts:
                continue
            if path.is_symlink():
                raise ValueError("Use regular files for staged inputs")
            if path.is_file():
                yield Input(relative, path.read_bytes(), bool(path.stat().st_mode & 0o111))
