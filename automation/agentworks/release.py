"""Pin a self-contained release to the exact files installed by setup."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from hashlib import sha1, sha256
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .contracts import Config, JsonObject
    from .github import Repository


WORKFLOW = ".github/workflows/agentworks.yml"
MODULES = (
    "__init__",
    "contracts",
    "transfer",
    "git_transfer",
    "ownership",
    "permissions",
    "sandbox",
    "openshell",
    "targets",
    "roles",
    "github_gate",
    "jira_gate",
    "readiness",
    "actions",
    "hosted",
    "worker",
    "image",
    "jobs",
    "providers",
    "provision",
    "installation",
    "controls",
    "recovery",
    "revisions",
    "dependencies",
    "integration",
    "portfolio",
    "cli",
    "delivery",
    "gateway",
    "github",
    "intake",
    "notifications",
    "release",
    "results",
    "review",
    "checks",
    "watchers",
    "followup",
)


MATT = "1fffdf0c54d934d4cde43044cdf7477ec5284dfd"
DIRECT = (
    "org-architecture",
    "code-review",
    "diagnosing-bugs",
    "pr",
    "tdd",
    "writing-for-agents",
    "org-commits",
    "org-issues",
    "org-pull-requests",
)
WORKER = (*DIRECT, "codebase-design")
WORKER_SHA256 = ""


def encode_worker(skills: Path, names: tuple[str, ...] = WORKER) -> bytes:
    """Bundle once, including license files, nested guides and helpers."""
    if skills.is_symlink():
        raise ValueError("Cannot pin a symlink")
    data: dict[str, str] = {}
    for name in names:
        folder = skills / name
        if folder.is_symlink() or not (folder / "SKILL.md").is_file():
            raise ValueError(f"Missing or unsafe Worker skill {name}")
        for path in folder.rglob("*"):
            if path.is_symlink():
                raise ValueError("Cannot pin a symlink")
            if path.is_file() and "__pycache__" not in path.parts:
                data[str(path.relative_to(skills))] = base64.b64encode(path.read_bytes()).decode()
    return json.dumps(data, sort_keys=True).encode()


def worker(skills: Path) -> bytes:
    content = encode_worker(skills)
    if sha256(content).hexdigest() != WORKER_SHA256:
        raise ValueError("Review the Worker selection and refresh the approved file digest")
    return content


def bundle(config: Mapping[str, object], *, installed: bool = False) -> dict[str, bytes]:
    package = Path(__file__).parent
    files = {"factory.json": json.dumps(config, sort_keys=True).encode()}
    files["bootstrap.py"] = (package.parent / "bootstrap.py").read_bytes()
    files["worker.json"] = (
        (package.parent / "worker.json").read_bytes()
        if installed
        else worker(package.parents[1] / "skills")
    )
    if sha256(files["worker.json"]).hexdigest() != WORKER_SHA256:
        raise ValueError("Restore the verified Worker bundle")
    for module in MODULES:
        files[f"agentworks/{module}.py"] = (package / f"{module}.py").read_bytes()
    shared = package if installed else package.parents[1] / "skills/agentworks-guided"
    for helper in ("observe.py", "destination.py"):
        files[f"agentworks/{helper}"] = (shared / helper).read_bytes()
    files[WORKFLOW] = (package.parent / (WORKFLOW if installed else "agentworks.yml")).read_bytes()
    for workflow in ("agentworks-watch.yml", "agentworks-recover.yml"):
        path = ".github/workflows/" + workflow
        files[path] = (package.parent / (path if installed else workflow)).read_bytes()
    if not installed:
        digest = sha256(files["bootstrap.py"]).hexdigest().encode()
        for name in files:
            if name.startswith(".github/workflows/"):
                files[name] = files[name].replace(b"BOOTSTRAP_SHA256", digest)
    return files


def manifest(files: Mapping[str, bytes]) -> dict[str, str]:
    return {
        path: sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        for path, data in files.items()
    }


def pin(files: Mapping[str, bytes]) -> str:
    digests = {name: sha256(data).hexdigest() for name, data in files.items()}
    return sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()


def verify_installation(repo: Repository, *, delivery: bool) -> tuple[Config, str]:
    raw, _ = repo.read("factory.json")
    if raw:
        from . import hosted, installation, jobs, readiness

        config: Config = json.loads(raw)
        files = bundle(config)
        try:
            installation.validate_config(config)
            hosted.require(
                repo.protected("AGENTWORKS_RELEASE_SHA256") == pin(files), "installation"
            )
            jobs.app_review(repo, config, pin(files))
            expected = manifest(files)
            if installation.inventory(repo, expected) == expected:
                from .cli import authorize

                current, _ = readiness.latest(repo)
                info = repo.verify()
                access = installation.audit(repo, authorize, info)
                hosted.require(
                    current and current.get("access") == access and info["has_issues"], "access"
                )
                installation.check_dispatch(repo)
                readiness.verify(repo, config, pin(files), delivery=delivery)
                return config, pin(files)
        except hosted.Blocked as exc:
            raise ValueError("Run setup. " + hosted.REMEDIES[exc.reason]) from None
    raise ValueError("Run setup to verify the installed release")


class UnsupportedRecovery(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(
            f"Recovery unsupported. {reason}. Keep the private run history. "
            "Reconcile previous pushes and drafts under current permissions before restarting."
        )


def restore(repo: Repository, record: JsonObject, directory: Path) -> JsonObject:
    """Materialize only the verified runtime from the original private commit."""
    from . import jobs
    from .intake import strings

    binding = jobs.restoration(repo, record)
    origin = record.get("origin", record.get("revision"))
    if (
        not isinstance(origin, str)
        or not re.fullmatch(r"[a-f0-9]{40}", origin)
        or not strings(record.get("runtime"))
        or "factory.json" not in record["runtime"]
    ):
        raise UnsupportedRecovery("Unrecognized pinned runtime")
    files: dict[str, bytes] = {}
    for name in record["runtime"]:
        if not re.fullmatch(
            r"agentworks/[a-z_]+\.py|\.github/workflows/[a-z-]+\.yml|(?:factory|worker)\.json|bootstrap\.py",
            name,
        ):
            raise UnsupportedRecovery("Unexpected pinned runtime path")
        content = repo.read(f"{name}?ref={origin}")[0]
        if content is None:
            raise UnsupportedRecovery("Missing pinned runtime files")
        files[name] = content
    if pin(files) != record["release"]:
        raise UnsupportedRecovery("The pinned runtime failed integrity verification")
    from .installation import validate_config

    original = json.loads(files["factory.json"])
    validate_config(original)
    current = json.loads(Path("factory.json").read_bytes())
    for key in (
        "installation",
        "repository_id",
        "owner_id",
        "owner",
        "branch",
        "gateway_id",
        "workspace_id",
        "principal",
        "client_id",
        "issuer",
        "audience",
        "providers",
        "sandbox",
    ):
        if current[key] != original[key]:
            raise UnsupportedRecovery("The original worker authority has changed")
    for name, content in files.items():
        destination = directory / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    return binding
