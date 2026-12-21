"""Read verified private dependencies without fetching or changing a checkout.

Copy organization.example.json to the ignored organization.json
and configure the skill paths and Worker selection. To pin their contents, run
uv run inv pin-org --revision COMMIT --org-root PATH in a private terminal.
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
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict, TypeGuard, cast, overload

from tools import ROOT

MANIFEST = "organization.json"
REQUIRED = ("architecture", "commits", "issues", "pull-requests")


class Config(TypedDict):
    skills: dict[str, str]
    worker: list[str]


class Manifest(Config):
    revision: str
    files: dict[str, str]


class OrganizationError(ValueError):
    """The supplied inputs cannot be trusted."""


class MissingOrganization(OrganizationError):
    """Independent planning can proceed without delivery dependencies."""


@dataclass(frozen=True)
class Selection:
    skills: dict[str, str]
    worker: tuple[str, ...]

    @property
    def names(self) -> dict[str, str]:
        return {role: Path(path).name for role, path in self.skills.items()}

    @property
    def worker_names(self) -> tuple[str, ...]:
        return tuple(self.names[role] for role in self.worker)

    def installed(self, path: str) -> str:
        for folder in self.skills.values():
            if path.startswith(folder + "/"):
                return "skills/" + Path(folder).name + path[len(folder) :]
        raise OrganizationError("File outside the selected skill directories.")

    @property
    def config(self) -> Config:
        return {"skills": self.skills, "worker": list(self.worker)}


def is_mapping(value: object) -> TypeGuard[dict[str, object]]:
    # JSON object keys are always strings.
    return isinstance(value, dict)


def is_worker(value: object) -> TypeGuard[list[str]]:
    return isinstance(value, list) and all(isinstance(k, str) for k in cast(list[object], value))


def selection(config: Mapping[str, object]) -> Selection:
    """Only allow distinct, non-overlapping skill directories and safe invocation names."""
    from tools.imports import SKILLS

    roles = config.get("skills")
    worker = config.get("worker")
    if (
        not is_mapping(roles)
        or not is_worker(worker)
        or not all(k in roles for k in worker)
        or len(set(worker)) != len(worker)
        or not set(REQUIRED) <= set(worker)
    ):
        raise OrganizationError("Map each required capability and include it once in worker.")
    reserved = set(SKILLS) | {
        "agentworks-guided",
        "agentworks-automated",
        "agentworks-setup",
        "ask-agentworks",
    }
    for role, folder in roles.items():
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]*", role)
            or not isinstance(folder, str)
            or not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[a-z][a-z0-9-]{0,63}", folder)
            or Path(folder).name in reserved
            or any(
                other.startswith(folder + "/") for other in roles.values() if isinstance(other, str)
            )
        ):
            raise OrganizationError(
                "Use separate relative skill directories with unique non-public names."
            )
        reserved.add(Path(folder).name)
    return Selection(cast(dict[str, str], roles), tuple(worker))


@dataclass(frozen=True, repr=False)
class Verified:
    checkout: Path
    revision: str
    files: dict[str, bytes]
    selection: Selection

    @property
    def manifest(self) -> Manifest:
        return {
            **self.selection.config,
            "revision": self.revision,
            "files": {k: hashlib.sha256(v).hexdigest() for k, v in self.files.items()},
        }

    @property
    def installed(self) -> dict[str, bytes]:
        return {self.selection.installed(k): v for k, v in self.files.items()}


def _git(checkout: Path, *args: str) -> bytes:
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
        raise OrganizationError(
            "Check the local Git checkout, ignore rules and reviewed commit availability."
        ) from None


def _checkout(org_root: str | Path, saved: str | Path | None) -> Path:
    path = org_root or os.environ.get("AGENTWORKS_ORG_ROOT") or saved
    if not path:
        raise MissingOrganization("Supply --org-root PATH or set AGENTWORKS_ORG_ROOT for delivery.")
    checkout = Path(path).expanduser().resolve()
    if not checkout.is_dir():
        raise MissingOrganization(
            "Organization checkout unavailable. Supply --org-root PATH for delivery."
        )
    if Path(os.fsdecode(_git(checkout, "rev-parse", "--show-toplevel").rstrip(b"\n"))) != checkout:
        raise OrganizationError("Supply the root of the organization checkout.")
    return checkout


def _read_commit(checkout: Path, revision: object, selected: Selection) -> Verified:
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{7,40}", revision):
        raise OrganizationError(
            "Supply a local commit ID, using 7 to 40 lowercase hexadecimal digits."
        )
    full = _git(checkout, "rev-parse", "--verify", "--end-of-options", revision).strip().decode()
    if (
        not re.fullmatch("[a-f0-9]{40}", full)
        or not full.startswith(revision)
        or _git(checkout, "cat-file", "-t", full) != b"commit\n"
    ):
        raise OrganizationError("The requested revision must identify a local commit.")
    entries = _git(checkout, "ls-tree", "-rz", full, "--", *selected.skills.values())
    blobs: dict[str, str] = {}
    for line in entries.split(b"\0"):
        if not line:
            continue
        header, name = line.split(b"\t", 1)
        mode, kind, oid = header.split()
        path = os.fsdecode(name)
        if mode not in (b"100644", b"100755") or kind != b"blob" or path in blobs:
            raise OrganizationError("Private skills must contain unique, regular files only.")
        blobs[path] = oid.decode()
    if any(folder + "/SKILL.md" not in blobs for folder in selected.skills.values()):
        raise OrganizationError("Each selected directory must contain SKILL.md.")
    for path in blobs:
        selected.installed(path)
        if (
            not re.fullmatch(r"[a-zA-Z0-9_./-]+", path)
            or any(part in (".", "..", ".git", "__pycache__") for part in path.split("/"))
            or path.endswith((".pyc", ".pyo"))
            or (
                path.endswith("/SKILL.md")
                and path.removesuffix("/SKILL.md") not in selected.skills.values()
            )
        ):
            raise OrganizationError("Unsafe supporting file or nested skill in the selection.")
    files = {k: _git(checkout, "cat-file", "blob", blobs[k]) for k in sorted(blobs)}
    for folder in selected.skills.values():
        lines = files[folder + "/SKILL.md"].splitlines()
        if lines[:1] != [b"---"] or b"---" not in lines[1:]:
            raise OrganizationError("Provide a skill header with the directory name.")
        header = lines[1 : lines.index(b"---", 1)]
        names = [line[5:].strip().strip(b"\"'") for line in header if line.startswith(b"name:")]
        if names != [Path(folder).name.encode()]:
            raise OrganizationError("The declared skill name must match its directory.")
    return Verified(checkout, full, files, selected)


def _private_path(root: Path, name: str) -> Path:
    path = root / name
    if path.is_symlink() or _git(root, "ls-files", "-z", "--", name):
        raise OrganizationError(f"Keep {name} local, untracked and free of symlinks.")
    _git(root, "check-ignore", "--quiet", "--", name + ("/" if name == ".build" else ""))
    return path


def _manifest_bytes(root: Path) -> bytes | None:
    path = _private_path(root, MANIFEST)
    if not path.exists():
        return None
    if not path.is_file():
        raise OrganizationError(f"Expected a regular {MANIFEST} file.")
    return path.read_bytes()


def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    d = dict(pairs)
    if len(pairs) != len(d):
        raise OrganizationError(f"Remove duplicate keys from {MANIFEST}.")
    return d


@overload
def _parse(raw: bytes, *, for_pin: Literal[False] = False) -> Manifest: ...
@overload
def _parse(raw: bytes, *, for_pin: Literal[True]) -> Config | Manifest: ...
def _parse(raw: bytes, *, for_pin: bool = False) -> Config | Manifest:
    try:
        manifest: object = json.loads(raw, object_pairs_hook=unique)
    except (json.JSONDecodeError, UnicodeError):
        raise OrganizationError(f"Invalid JSON in {MANIFEST}.") from None
    if not is_mapping(manifest) or set(manifest) - {"skills", "worker", "revision", "files"}:
        raise OrganizationError(f"Check the organization settings in {MANIFEST}.")
    selected = selection(manifest)
    if for_pin and not ({"files", "revision"} & manifest.keys()):
        return cast(Config, manifest)
    if not isinstance(manifest.get("files"), dict) or "revision" not in manifest:
        raise OrganizationError(f"Provide a revision and file digests together in {MANIFEST}.")
    parsed = cast(Manifest, manifest)
    if for_pin:
        if not re.fullmatch("[0-9a-f]{40}", str(manifest["revision"])):
            raise OrganizationError("Use a complete previous revision or omit both pin fields.")
        return parsed
    for path in parsed["files"]:
        selected.installed(path)

    def valid(value: object, size: int) -> bool:
        return (
            isinstance(value, str)
            and len(value) == size
            and value != "0" * size
            and bool(re.fullmatch("[0-9a-f]+", value))
        )

    if not valid(manifest["revision"], 40) or not all(
        valid(v, 64) for v in parsed["files"].values()
    ):
        raise OrganizationError(
            "Replace dummy values with a reviewed full commit ID and SHA-256 digests."
        )
    return parsed


def load(
    org_root: str | Path = "", *, saved: str | Path | None = None, root: Path = ROOT
) -> Verified:
    """Read only the locally reviewed manifest and the objects it identifies."""
    raw = _manifest_bytes(root)
    if raw is None:
        raise MissingOrganization(
            f"Supply reviewed {MANIFEST} or use pin-org --revision COMMIT for delivery."
        )
    manifest = _parse(raw)
    verified = _read_commit(_checkout(org_root, saved), manifest["revision"], selection(manifest))
    if verified.manifest != manifest:
        raise OrganizationError(
            "Organization file inventory or digest mismatch. Check the reviewed manifest and local objects."
        )
    return verified


def _confirm(preview: str) -> bool:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise OrganizationError(
            "Use an interactive terminal for private pin preview and confirmation."
        )
    print(preview)
    return input(f"Replace {MANIFEST}? [y/N] ").strip().lower() in ("y", "yes")


def pin(
    revision: str,
    org_root: str | Path = "",
    *,
    saved: str | Path | None = None,
    root: Path = ROOT,
    confirm: Callable[[str], bool] = _confirm,
) -> bool:
    """Preview a candidate and replace the local manifest only after approval."""
    if not revision:
        raise OrganizationError("Specify --revision COMMIT.")
    old = _manifest_bytes(root)
    if old is None:
        raise MissingOrganization(
            "Configure organization.json from organization.example.json before pinning."
        )
    previous = _parse(old, for_pin=True)
    selected = selection(previous)
    candidate = _read_commit(_checkout(org_root, saved), revision, selected).manifest
    lines = [f"Proposed organization revision {candidate['revision']}"]
    if "revision" in previous:
        lines.append("Replacing " + str(previous["revision"]))
    for role, folder in selected.skills.items():
        scope = "local and Worker" if role in selected.worker else "local only"
        lines.append(f"{role} ({scope}) → {folder}")
    prior: dict[str, str] = {}
    if "files" in previous:
        prior = previous["files"]
    for name in sorted(prior.keys() - candidate["files"].keys()):
        lines.append(f"removed   {name!r}")
    for name, digest in candidate["files"].items():
        before = prior.get(name)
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
            raise OrganizationError("The manifest changed during review. Preview it again.")
        os.replace(tmp, root / MANIFEST)
    return True


def _stage(root: Path) -> Path:
    build = _private_path(root, ".build")
    stage = build / "organization"
    if (
        (build.exists() and not build.is_dir())
        or stage.is_symlink()
        or (stage.exists() and not stage.is_dir())
    ):
        raise OrganizationError("Expected local directories for .build and .build/organization.")
    return stage


def assemble(
    org_root: str | Path = "", *, saved: str | Path | None = None, root: Path = ROOT
) -> Verified:
    """Replace disposable staging using only the verified objects from this call.

    Callers must use the returned inputs. Never consume an older stage after an error.
    """
    verified = load(org_root, saved=saved, root=root)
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
                raise OrganizationError("Could not verify staged organization skills.")
        if stage.exists():
            stage.rename(previous)
        try:
            incoming.rename(stage)
        except OSError:
            if previous.exists():
                previous.rename(stage)
            raise
    return verified


def clean(*, root: Path = ROOT) -> None:
    """Remove only generated organization skills. Keep the pin and installed copies."""
    stage = _stage(root)
    if stage.exists():
        shutil.rmtree(stage)
