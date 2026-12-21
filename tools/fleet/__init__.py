"""Read verified private dependencies without fetching or changing a checkout.

Copy fleet-dependencies.example.json to the ignored fleet-dependencies.json
and fill in a reviewed full commit ID plus each file's SHA-256, or run
uv run inv pin-fleet --revision COMMIT --fleet-root PATH in a private terminal.
Review the proposed commit and changes before confirming. Never commit the result.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tools.build import ROOT

MANIFEST = "fleet-dependencies.json"
WORKER_SKILLS = ("architecture-spec-sync", "commit-guidelines", "jira-guidelines", "pr-guidelines")
SKILLS = ("architecture-doc", *WORKER_SKILLS)
REQUIRED_PATHS = tuple(
    sorted(
        [
            *(f"skills/{name}/SKILL.md" for name in SKILLS),
            "skills/jira-guidelines/activity-types.md",
            "skills/jira-guidelines/grading.md",
            *(
                f"skills/jira-guidelines/templates/{name}.md"
                for name in [
                    "bug",
                    "epic",
                    "feature",
                    "initiative",
                    "outcome",
                    "risk",
                    "spike",
                    "story",
                    "subtask",
                    "task",
                    "ticket",
                ]
            ),
        ]
    )
)


class FleetError(ValueError):
    """The supplied inputs cannot be trusted."""


class MissingFleet(FleetError):
    """Independent planning can proceed without delivery dependencies."""


@dataclass(frozen=True, repr=False)
class Verified:
    checkout: Path
    revision: str
    files: dict[str, bytes]

    @property
    def manifest(self):
        return {
            "revision": self.revision,
            "files": {k: hashlib.sha256(v).hexdigest() for k, v in self.files.items()},
        }


def _git(checkout, *args):
    # Ignore inherited worktree, index, object store and credential overrides.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_ALLOW_PROTOCOL="",
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )
    try:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", *args],
            cwd=checkout,
            env=env,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        raise FleetError(
            "Check the local Git checkout, ignore rules and reviewed commit availability."
        ) from None


def _checkout(fleet_root, saved, root):
    path = fleet_root or os.environ.get("AGENTIC_SDLC_ROOT") or saved
    if not path:
        sibling = root.parent / "agentic-sdlc"
        if sibling.is_dir():
            path = sibling
        elif sys.stdin.isatty():
            path = input("Local Agentic SDLC checkout (leave blank for planning only): ").strip()
    if not path:
        raise MissingFleet("Supply --fleet-root PATH or set AGENTIC_SDLC_ROOT for delivery.")
    checkout = Path(path).expanduser().resolve()
    if not checkout.is_dir():
        raise MissingFleet("Fleet checkout unavailable. Supply --fleet-root PATH for delivery.")
    if Path(os.fsdecode(_git(checkout, "rev-parse", "--show-toplevel").rstrip(b"\n"))) != checkout:
        raise FleetError("Supply the root of the Fleet checkout.")
    return checkout


def _read_commit(checkout, revision):
    if not re.fullmatch(r"[a-f0-9]{7,40}", revision):
        raise FleetError("Supply a local commit ID, using 7 to 40 lowercase hexadecimal digits.")
    full = _git(checkout, "rev-parse", "--verify", "--end-of-options", revision).strip().decode()
    if (
        not re.fullmatch("[a-f0-9]{40}", full)
        or not full.startswith(revision)
        or _git(checkout, "cat-file", "-t", full) != b"commit\n"
    ):
        raise FleetError("The requested revision must identify a local commit.")
    entries = _git(checkout, "ls-tree", "-rz", full, "--", *(f"skills/{s}" for s in SKILLS))
    blobs = {}
    for line in entries.split(b"\0"):
        if not line:
            continue
        header, name = line.split(b"\t", 1)
        mode, kind, oid = header.split()
        path = os.fsdecode(name)
        if mode not in (b"100644", b"100755") or kind != b"blob" or path in blobs:
            raise FleetError("Private skills must contain unique, regular files only.")
        blobs[path] = oid.decode()
    if sorted(blobs) != list(REQUIRED_PATHS):
        raise FleetError("Unexpected or missing files in the five required Fleet skills.")
    return Verified(
        checkout, full, {k: _git(checkout, "cat-file", "blob", blobs[k]) for k in REQUIRED_PATHS}
    )


def _private_path(root, name):
    path = root / name
    if path.is_symlink() or _git(root, "ls-files", "-z", "--", name):
        raise FleetError(f"Keep {name} local, untracked and free of symlinks.")
    _git(root, "check-ignore", "--quiet", "--", name + ("/" if name == ".build" else ""))
    return path


def _manifest_bytes(root):
    path = _private_path(root, MANIFEST)
    if not path.exists():
        return None
    if not path.is_file():
        raise FleetError(f"Expected a regular {MANIFEST} file.")
    return path.read_bytes()


def _unique(pairs):
    d = dict(pairs)
    if len(pairs) != len(d):
        raise FleetError(f"Remove duplicate keys from {MANIFEST}.")
    return d


def _parse(raw):
    try:
        manifest = json.loads(raw, object_pairs_hook=_unique)
    except (json.JSONDecodeError, UnicodeError):
        raise FleetError(f"Invalid JSON in {MANIFEST}.") from None
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"revision", "files"}
        or not isinstance(manifest["files"], dict)
        or sorted(manifest["files"]) != list(REQUIRED_PATHS)
    ):
        raise FleetError(
            f"Provide a revision and all 18 required files in {MANIFEST}, with no extras."
        )

    def valid(value, size):
        return (
            isinstance(value, str)
            and len(value) == size
            and value != "0" * size
            and re.fullmatch("[0-9a-f]+", value)
        )

    if not valid(manifest["revision"], 40) or not all(
        valid(v, 64) for v in manifest["files"].values()
    ):
        raise FleetError("Replace dummy values with a reviewed full commit ID and SHA-256 digests.")
    return manifest


def load(fleet_root="", *, saved=None, root=ROOT):
    """Read only the locally reviewed manifest and the objects it identifies."""
    raw = _manifest_bytes(root)
    if raw is None:
        raise MissingFleet(
            f"Supply reviewed {MANIFEST} or use pin-fleet --revision COMMIT for delivery."
        )
    manifest = _parse(raw)
    verified = _read_commit(_checkout(fleet_root, saved, root), manifest["revision"])
    if verified.manifest != manifest:
        raise FleetError(
            "Fleet file digest mismatch. Check the reviewed manifest and local objects."
        )
    return verified


def _confirm(preview):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise FleetError("Use an interactive terminal for private pin preview and confirmation.")
    print(preview)
    return input(f"Replace {MANIFEST}? [y/N] ").strip().lower() in ("y", "yes")


def pin(revision, fleet_root="", *, saved=None, root=ROOT, confirm=_confirm):
    """Preview a candidate and replace the local manifest only after approval."""
    if not revision:
        raise FleetError("Specify --revision COMMIT.")
    old = _manifest_bytes(root)
    candidate = _read_commit(_checkout(fleet_root, saved, root), revision).manifest
    try:
        previous = _parse(old) if old is not None else {}
    except FleetError:
        previous = {}
    lines = [f"Proposed Fleet revision {candidate['revision']}"]
    if old is not None:
        lines.append("Replacing " + previous.get("revision", "an invalid manifest"))
    for name, digest in candidate["files"].items():
        before = previous.get("files", {}).get(name)
        action = "unchanged" if before == digest else "changed" if before else "new"
        lines.append(f"{action:9} {name} {digest}")
    if not confirm("\n".join(lines)):
        return False
    build = _private_path(root, ".build")
    build.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as staging:
        tmp = Path(staging) / MANIFEST
        tmp.write_text(json.dumps(candidate, indent=2) + "\n", encoding="utf-8")
        tmp.chmod(0o600)
        if _manifest_bytes(root) != old:
            raise FleetError("The manifest changed during review. Preview it again.")
        os.replace(tmp, root / MANIFEST)
    return True


def _stage(root):
    build = _private_path(root, ".build")
    stage = build / "fleet"
    if (
        (build.exists() and not build.is_dir())
        or stage.is_symlink()
        or (stage.exists() and not stage.is_dir())
    ):
        raise FleetError("Expected local directories for .build and .build/fleet.")
    return stage


def assemble(fleet_root="", *, saved=None, root=ROOT):
    """Replace disposable staging using only the verified objects from this call.

    Callers must use the returned inputs. Never consume an older stage after an error.
    """
    verified = load(fleet_root, saved=saved, root=root)
    stage = _stage(root)
    stage.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage.parent) as sandbox:
        incoming, previous = Path(sandbox) / "incoming", Path(sandbox) / "previous"
        incoming.mkdir(mode=0o700)
        for name, content in verified.files.items():
            path = incoming / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            path.chmod(0o600)
            if path.read_bytes() != content:
                raise FleetError("Could not verify staged Fleet skills.")
        if stage.exists():
            stage.rename(previous)
        try:
            incoming.rename(stage)
        except OSError:
            if previous.exists():
                previous.rename(stage)
            raise
    return verified


def clean(*, root=ROOT):
    """Remove only generated Fleet skills. Keep the pin and installed copies."""
    stage = _stage(root)
    if stage.exists():
        shutil.rmtree(stage)
