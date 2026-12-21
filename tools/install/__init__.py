"""Manage independent local installations. Never run hosted setup."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TypedDict

from tools import staging
from tools.install import plugin, release
from tools.organization import Manifest


class Receipt(TypedDict):
    files: dict[str, release.Inventory]
    organization: Manifest | bool | None
    checkout: str | None
    version: int
    inputs: release.Inputs
    pins: dict[str, str] | None
    block: str
    codex: str
    created: bool


class Installation:
    def __init__(self, dev: bool) -> None:
        home = Path.home()
        self.root = home / ".local/share/agentworks" / ("dev" if dev else "stable")
        self.current = self.root / "current"
        self.pending = self.root / "activating.json"
        self.command = (self.root if dev else home / ".local") / "bin/agentworks"
        self.codex = (
            self.root / "codex"
            if dev
            else Path(os.environ.get("CODEX_HOME") or home / ".codex").absolute()
        )
        self.config = self.codex / "config.toml"
        self.cache = self.codex / plugin.CACHE
        if self.root.is_symlink() or self.root.parent.is_symlink():
            raise ValueError("Expected an independent agentworks installation directory.")

    @contextmanager
    def lock(self) -> Generator[None]:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if os.fstat(fd).st_uid != os.getuid() or os.fstat(fd).st_mode & 0o022:
                raise ValueError("Use a private installation directory owned by this user.")
            os.fchmod(fd, 0o700)
            self.recover()
            yield
        finally:
            os.close(fd)

    def links(self, delivery: bool) -> dict[Path, Path]:
        links = {self.cache: self.current / "cache"}
        if delivery:
            links[self.command] = self.current / release.COMMAND
        return links

    def receipt(self, path: Path) -> Receipt:
        if (
            path.parent != self.root
            or not re.fullmatch(r"release-[a-z0-9_]+", path.name)
            or path.is_symlink()
            or (path / "receipt.json").is_symlink()
        ):
            raise ValueError("Unexpected installation target.")
        record = json.loads((path / "receipt.json").read_bytes())
        if record.get("codex") != str(self.codex) or record.get("version") != 1:
            raise ValueError("Use the original Codex home and installation receipt.")
        roots = {"plugin", "cache", "receipt.json"}
        # Existing v1 receipts identify delivery by the recorded CLI inventory.
        if "organization" not in record:
            record["organization"] = "cli" in record["files"]
        if record["organization"]:
            roots.add("cli")
        if {p.name for p in path.iterdir()} != roots:
            raise ValueError("Unexpected installation contents. Preserve local changes first.")
        for name in roots - {"receipt.json"}:
            if release.inventory(path / name) != record["files"][name]:
                raise ValueError(
                    "Managed installation files changed. Preserve local changes first."
                )
        return record

    def active(self) -> tuple[Path, Receipt] | tuple[None, None]:
        if not self.current.is_symlink():
            if self.current.exists():
                raise ValueError("Refusing to replace an unmanaged installation.")
            return None, None
        path = self.current.readlink()
        record = self.receipt(path)
        for link, target in self.links(bool(record["organization"])).items():
            if not link.is_symlink() or link.readlink() != target:
                raise ValueError(
                    "Managed installation links changed. Check them before continuing."
                )
        plugin.settings(self.codex, record["block"])
        return path, record

    def begin(self, old: Path | None, new: Path, before: bytes, after: bytes) -> None:
        # Only retain digests of user settings. The release receipt owns the block.
        transaction = dict(
            old=str(old) if old else None,
            new=str(new),
            before=hashlib.sha256(before).hexdigest(),
            after=hashlib.sha256(after).hexdigest(),
        )
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            path = Path(tmp) / "activation"
            path.write_text(json.dumps(transaction))
            os.replace(path, self.pending)

    def recover(self) -> None:
        """Resolve an interrupted activation while holding the installation lock."""
        if self.pending.is_symlink():
            raise ValueError("Unexpected activation record.")
        if not self.pending.exists():
            return
        tx = json.loads(self.pending.read_bytes())
        old = Path(tx["old"]) if tx["old"] else None
        new = Path(tx["new"])
        current, prior = self.active()
        if current == new and old != new:
            # The atomic switch committed. Retire only the verified prior copy.
            if old and old.exists():
                self.receipt(old)
                shutil.rmtree(old)
        elif current == old and old != new:
            # Before the switch the previous installation is still authoritative.
            if new.exists():
                record = self.receipt(new)
                existing = self.links(bool(prior["organization"])) if prior else {}
                owned = self.links(bool(record["organization"]))
                additions = {p: t for p, t in owned.items() if p not in existing}
                for path, target in additions.items():
                    if (path.is_symlink() or path.exists()) and (
                        not path.is_symlink() or path.readlink() != target
                    ):
                        raise ValueError("Unexpected link during interrupted installation.")
                if not prior:
                    if self.config.is_symlink():
                        raise ValueError("Unexpected Codex settings link.")
                    raw = self.config.read_bytes() if self.config.exists() else b""
                    if hashlib.sha256(raw).hexdigest() != tx["before"]:
                        before, rest = plugin.settings(self.codex, record["block"])
                        if (
                            hashlib.sha256(before).hexdigest() != tx["after"]
                            or hashlib.sha256(rest).hexdigest() != tx["before"]
                        ):
                            raise ValueError("Settings changed during interrupted installation.")
                        _write(self.config, before, None if record["created"] else rest)
                for path in additions:
                    path.unlink(missing_ok=True)
                shutil.rmtree(new)
        else:
            raise ValueError("Unexpected active release during recovery.")
        self.pending.unlink()


def saved(dev: bool = False) -> Path | None:
    _, record = Installation(dev).active()
    return Path(record["checkout"]) if record and record["checkout"] else None


def _write(path: Path, expected: bytes, content: bytes | None) -> None:
    if path.is_symlink() or (path.read_bytes() if path.exists() else b"") != expected:
        raise ValueError("Codex settings changed while installing. Retry after checking the file.")
    if expected == content:
        return
    if content is None:
        path.unlink()
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        config = Path(tmp) / "config.toml"
        config.write_bytes(content)
        config.chmod(0o600)
        os.replace(config, path)


def install(org_root: str = "", dev: bool = False) -> str:
    """Verify first, then commit a matched plugin and CLI with one pointer change."""
    if not shutil.which("codex"):
        raise ValueError("Install Codex with local plugin support before continuing.")
    site = Installation(dev)
    with site.lock():
        old, record = site.active()
        verified = staging.build(org_root, saved=record["checkout"] if record else None)
        if not verified and record and record["organization"]:
            raise ValueError(
                "Restore verified organization inputs. The existing installation is unchanged."
            )
        inputs = release.inputs(verified)
        expected: set[str] = set(staging.PLANNING)
        if verified:
            expected.update((*verified.selection.names.values(), *staging.DELIVERY))
        capability = (
            f"{len(expected)} skills and CLI for Guided and Automated"
            if verified
            else f"{len(expected)} skills for independent planning only"
        )
        if dev:
            capability += f". For development set CODEX_HOME to {site.codex} and prepend {site.command.parent} to PATH"
        if record and record["inputs"] == inputs:
            return f"Already installed and verified. {capability}."
        with ExitStack() as rollback:
            new = Path(tempfile.mkdtemp(prefix="release-", dir=site.root))
            rollback.callback(shutil.rmtree, new)
            pins = release.copy(new, inputs)
            block = plugin.prepare(new, site.current)
            if {p.parent.name for p in (new / "plugin/skills").glob("*/SKILL.md")} != expected:
                raise ValueError("Unexpected installed skill selection.")
            if record:
                # Both versions have the same stable marketplace path.
                block = record["block"]
            before, after = plugin.settings(site.codex, record["block"] if record else "", block)
            created = record["created"] if record else not site.config.exists()
            receipt = Receipt(
                version=1,
                inputs=inputs,
                files={**inputs["files"], "cache": release.inventory(new / "cache")},
                checkout=inputs["checkout"],
                organization=inputs["organization"],
                pins=pins,
                block=block,
                codex=str(site.codex),
                created=created,
            )
            (new / "receipt.json").write_text(json.dumps(receipt, sort_keys=True) + "\n")
            prior = site.links(bool(record["organization"])) if record else {}
            additions = {p: t for p, t in site.links(bool(verified)).items() if p not in prior}
            for path in additions:
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists() or path.is_symlink():
                    raise ValueError("Refusing to overwrite an unmanaged command or plugin.")
            site.begin(old, new, before, after)
            rollback.callback(site.pending.unlink)
            for path, target in additions.items():
                path.symlink_to(target)
                rollback.callback(path.unlink)
            if before != after:
                _write(site.config, before, after)
                rollback.callback(_write, site.config, after, before if not created else None)
            release.switch(site.current, new)
            if old:
                rollback.callback(release.switch, site.current, old)
            else:
                rollback.callback(site.current.unlink)
            site.active()
            rollback.pop_all()
        site.recover()
        return f"Installed and verified. {capability}."


def uninstall(dev: bool = False) -> str:
    """Remove owned registration and copies only. Preserve local and hosted records."""
    site = Installation(dev)
    if not site.root.exists():
        return "No managed installation."
    with site.lock(), ExitStack() as rollback:
        old, record = site.active()
        if not old or record is None:
            return "No managed installation."
        before, after = plugin.settings(site.codex, record["block"])
        _write(site.config, before, None if record["created"] and not after else after)
        rollback.callback(_write, site.config, after, before)
        for link, target in site.links(bool(record["organization"])).items():
            link.unlink()
            rollback.callback(link.symlink_to, target)
        site.current.unlink()
        rollback.pop_all()
        shutil.rmtree(old)
    return "Removed the managed agentworks installation."
