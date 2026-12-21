"""Manage independent local installations. Never run hosted setup."""

import fcntl
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager, ExitStack
from pathlib import Path

from tools import staging
from tools.install import plugin, release


class Installation:
    def __init__(self, dev):
        home = Path.home()
        self.root = home / ".local/share/agentworks" / ("dev" if dev else "stable")
        self.current = self.root / "current"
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
    def lock(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def links(self, delivery):
        links = {self.cache: self.current / "cache"}
        if delivery:
            links[self.command] = self.current / release.COMMAND
        return links

    def active(self):
        if not self.current.is_symlink():
            if self.current.exists():
                raise ValueError("Refusing to replace an unmanaged installation.")
            return None, None
        path = self.current.readlink()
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
        if record["fleet"]:
            roots.add("cli")
        if {p.name for p in path.iterdir()} != roots:
            raise ValueError("Unexpected installation contents. Preserve local changes first.")
        for name in roots - {"receipt.json"}:
            if release.inventory(path / name) != record["files"][name]:
                raise ValueError(
                    "Managed installation files changed. Preserve local changes first."
                )
        for link, target in self.links(record["fleet"]).items():
            if not link.is_symlink() or link.readlink() != target:
                raise ValueError(
                    "Managed installation links changed. Check them before continuing."
                )
        plugin.settings(self.codex, record["block"])
        return path, record


def saved(dev=False):
    _, record = Installation(dev).active()
    return Path(record["checkout"]) if record and record["checkout"] else None


def _write(path, expected, content):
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


def install(fleet_root="", dev=False):
    """Verify first, then commit a matched plugin and CLI with one pointer change."""
    if not shutil.which("codex"):
        raise ValueError("Install Codex with local plugin support before continuing.")
    site = Installation(dev)
    with site.lock():
        old, record = site.active()
        verified = staging.build(fleet_root, saved=record["checkout"] if record else None)
        if not verified and record and record["fleet"]:
            raise ValueError(
                "Restore verified Fleet inputs. The existing installation is unchanged."
            )
        inputs = release.inputs(verified)
        capability = (
            "31 skills and CLI for Guided and Automated"
            if verified
            else "24 skills for independent planning only"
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
            expected = set(staging.PLANNING)
            if verified:
                from tools.fleet import SKILLS

                expected.update((*SKILLS, *staging.DELIVERY))
            if {p.parent.name for p in (new / "plugin/skills").glob("*/SKILL.md")} != expected:
                raise ValueError("Unexpected installed skill selection.")
            if record:
                # Both versions have the same stable marketplace path.
                block = record["block"]
            before, after = plugin.settings(site.codex, record["block"] if record else "", block)
            created = record["created"] if record else not site.config.exists()
            receipt = dict(
                version=1,
                inputs=inputs,
                files={**inputs["files"], "cache": release.inventory(new / "cache")},
                checkout=inputs["checkout"],
                fleet=inputs["fleet"],
                pins=pins,
                block=block,
                codex=str(site.codex),
                created=created,
            )
            (new / "receipt.json").write_text(json.dumps(receipt, sort_keys=True) + "\n")
            prior = site.links(record["fleet"]) if record else {}
            for path, target in site.links(verified).items():
                if path in prior:
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists() or path.is_symlink():
                    raise ValueError("Refusing to overwrite an unmanaged command or plugin.")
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
        if old:
            shutil.rmtree(old)
        return f"Installed and verified. {capability}."


def uninstall(dev=False):
    """Remove owned registration and copies only. Preserve local and hosted records."""
    site = Installation(dev)
    if not site.root.exists():
        return "No managed installation."
    with site.lock(), ExitStack() as rollback:
        old, record = site.active()
        if not old:
            return "No managed installation."
        before, after = plugin.settings(site.codex, record["block"])
        _write(site.config, before, None if record["created"] and not after else after)
        rollback.callback(_write, site.config, after, before)
        for link, target in site.links(record["fleet"]).items():
            link.unlink()
            rollback.callback(link.symlink_to, target)
        site.current.unlink()
        rollback.pop_all()
        shutil.rmtree(old)
    return "Removed the managed agentworks installation."
