"""Validate a local marketplace in isolation and preserve unrelated Codex settings."""

import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

NAME = "agentworks"
SELECTOR = f"{NAME}@{NAME}"
CACHE = Path("plugins/cache") / NAME / NAME


def _metadata(plugin: Path) -> dict[str, object]:
    descriptor = json.loads((plugin / ".codex-plugin/plugin.json").read_bytes())
    marketplace = json.loads((plugin / ".agents/plugins/marketplace.json").read_bytes())
    if (
        descriptor.get("name") != NAME
        or descriptor.get("skills") != "./skills/"
        or marketplace.get("name") != NAME
        or len(marketplace["plugins"]) != 1
        or marketplace["plugins"][0].get("name") != NAME
        or marketplace["plugins"][0].get("source") != {"source": "local", "path": "./"}
    ):
        raise ValueError("Expected one local agentworks plugin.")
    return descriptor


def _skills(root: Path) -> dict[Path, bytes]:
    result: dict[Path, bytes] = {}
    for path in (root / "skills").rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Unexpected plugin skill file type.")
        if path.is_file():
            result[path.relative_to(root)] = path.read_bytes()
    return result


def register(home: Path, plugin: Path) -> None:
    """Install into a disposable Codex home only. Verify what Codex actually cached."""
    descriptor = _metadata(plugin)
    expected = _skills(plugin)
    if not expected or (home / CACHE).exists():
        raise ValueError("Expected staged skills and an unused agentworks cache.")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {"PATH": os.environ["PATH"], "HOME": str(home.parent), "CODEX_HOME": str(home)}
    for operation in (["marketplace", "add", str(plugin)], ["add", SELECTOR]):
        try:
            subprocess.run(
                ["codex", "plugin", *operation],
                env=env,
                cwd=home,
                check=True,
                timeout=60,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise ValueError("Codex could not register the local agentworks plugin.") from None
    versions = list((home / CACHE).iterdir())
    if (
        len(versions) != 1
        or json.loads((versions[0] / ".codex-plugin/plugin.json").read_bytes()) != descriptor
        or _skills(versions[0]) != expected
    ):
        raise ValueError("Codex did not install the verified plugin contents.")


def _config(raw: bytes) -> dict[str, dict[str, dict[str, object]]]:
    return tomllib.loads(raw.decode("utf-8"))


def prepare(release: Path, current: Path) -> str:
    """Build the cache for a release. Only the stable pointer should appear in settings."""
    source = release / "plugin"
    with tempfile.TemporaryDirectory(dir=release) as sandbox:
        home = Path(sandbox) / "codex"
        register(home, source)
        raw = (home / "config.toml").read_bytes()
        parsed = _config(raw)
        if (
            set(parsed) != {"marketplaces", "plugins"}
            or set(parsed["marketplaces"]) != {NAME}
            or set(parsed["plugins"]) != {SELECTOR}
            or parsed["plugins"][SELECTOR].get("enabled") is not True
        ):
            raise ValueError("Unexpected Codex plugin configuration. Check Codex compatibility.")
        shutil.move(home / CACHE, release / "cache")
    block = raw.replace(os.fsencode(source), os.fsencode(current / "plugin"))
    if os.fsencode(current / "plugin") not in block:
        raise ValueError("Could not bind the agentworks marketplace to its installed location.")
    return "\n# Managed by agentworks\n" + block.decode().strip() + "\n# End agentworks\n"


def settings(home: Path, old: str = "", new: str = "") -> tuple[bytes, bytes]:
    """Return a checked before/after pair without modifying user configuration."""
    config = home / "config.toml"
    if config.is_symlink():
        raise ValueError("Refusing to replace a linked Codex configuration.")
    before = config.read_bytes() if config.exists() else b""
    if old and (
        not old.startswith("\n# Managed by agentworks\n")
        or not old.endswith("\n# End agentworks\n")
        or set(_config(old.encode())) != {"marketplaces", "plugins"}
        or before.count(old.encode()) != 1
    ):
        raise ValueError("The managed Codex registration changed. Reconcile it before continuing.")
    rest = before.replace(old.encode(), b"", 1) if old else before
    other = _config(rest)
    if NAME in other.get("marketplaces", {}) or SELECTOR in other.get("plugins", {}):
        raise ValueError("An existing agentworks registration is outside this installation.")
    after = before if old == new else rest + new.encode()
    parsed = _config(after)
    if new and parsed.get("plugins", {}).get(SELECTOR, {}).get("enabled") is not True:
        raise ValueError("Codex configuration does not enable agentworks.")
    return before, after
