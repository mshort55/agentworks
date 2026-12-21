# Modified for agentworks distribution. See NOTICE.
"""Pin a self-contained release to the exact files installed by setup."""
import base64
import re
from hashlib import sha1, sha256
import json
from pathlib import Path



WORKFLOW = ".github/workflows/agentworks.yml"
MODULES = ("__init__", "transfer", "git_transfer", "ownership", "permissions", "sandbox", "openshell", "targets", "roles", "github_gate", "jira_gate", "readiness", "actions", "hosted", "worker", "image", "jobs", "providers", "provision", "installation", "controls", "revisions", "dependencies", "integration", "portfolio", "cli", "delivery", "gateway", "github", "intake", "notifications", "release", "results", "review", "checks", "watchers", "followup")


MATT = "1fffdf0c54d934d4cde43044cdf7477ec5284dfd"
DIRECT = ("architecture-spec-sync", "code-review", "diagnosing-bugs", "pr", "tdd",
          "writing-for-agents", "commit-guidelines", "jira-guidelines", "pr-guidelines")
WORKER = (*DIRECT, "codebase-design")
WORKER_SHA256 = ""


def worker(skills):
    """Bundle once, including license files, nested guides and helpers."""
    data = {}
    for name in WORKER:
        folder = skills / name
        front = (folder / "SKILL.md").read_text().split("---")[1]
        requires = re.search(r"(?m)^  fleet-requires: (.+)$", front)
        dependencies = requires[1].strip(' "').split() if requires else []
        if dependencies != (["codebase-design"] if name == "tdd" else []):
            raise ValueError(f"Unexpected worker dependencies for {name}")
        if name in ("code-review", "codebase-design", "diagnosing-bugs", "pr", "tdd",
                    "writing-for-agents") and MATT not in front:
            raise ValueError(f"Unexpected Matt revision for {name}")
        for path in folder.rglob("*"):
            if path.is_symlink():
                raise ValueError("Cannot pin a symlink")
            if path.is_file() and "__pycache__" not in path.parts:
                data[str(path.relative_to(skills))] = base64.b64encode(path.read_bytes()).decode()
    content = json.dumps(data, sort_keys=True).encode()
    if sha256(content).hexdigest() != WORKER_SHA256:
        raise ValueError("Review the Worker selection and refresh the approved file digest")
    return content


def bundle(config, *, installed=False):
    package = Path(__file__).parent
    files = {"factory.json": json.dumps(config, sort_keys=True).encode()}
    files["bootstrap.py"] = (package.parent / "bootstrap.py").read_bytes()
    files["worker.json"] = ((package.parent / "worker.json").read_bytes() if installed
                            else worker(package.parents[1] / "skills"))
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


def manifest(files):
    return {path: sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
            for path, data in files.items()}


def pin(files):
    digests = {name: sha256(data).hexdigest() for name, data in files.items()}
    return sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()


def verify_installation(repo, *, delivery):
    config, _ = repo.read("factory.json")
    if config:
        from . import hosted, installation, jobs, readiness
        config = json.loads(config)
        files = bundle(config)
        try:
            installation.validate_config(config)
            hosted.require(repo.protected("AGENTWORKS_RELEASE_SHA256") == pin(files), "installation")
            jobs.app_review(repo, config, pin(files))
            expected = manifest(files)
            if installation.inventory(repo, expected) == expected:
                from .cli import authorize
                current, _ = readiness.latest(repo)
                info = repo.verify()
                access = installation.audit(repo, authorize, info)
                hosted.require(current and current.get("access") == access and info["has_issues"], "access")
                installation.check_dispatch(repo)
                readiness.verify(repo, config, pin(files), delivery=delivery)
                return config, pin(files)
        except hosted.Blocked as exc:
            raise ValueError("Run setup. " + hosted.REMEDIES[exc.reason]) from None
    raise ValueError("Run setup to verify the installed release")


def restore(repo, record, directory):
    """Materialize only the verified runtime from the original private commit."""
    from . import jobs
    binding = jobs.restoration(repo, record)
    origin = record.get("origin", record["revision"])
    if not re.fullmatch(r"[a-f0-9]{40}", origin) or not isinstance(record["runtime"], list):
        raise ValueError("Unrecognized pinned runtime")
    files = {}
    for name in record["runtime"]:
        if not re.fullmatch(r"agentworks/[a-z_]+\.py|\.github/workflows/[a-z-]+\.yml|(?:factory|worker)\.json|bootstrap\.py", name):
            raise ValueError("Unexpected runtime path")
        files[name] = repo.read(f"{name}?ref={origin}")[0]
        if files[name] is None:
            raise ValueError("Missing pinned runtime. Restore the original release before Retry.")
    if pin(files) != record["release"]:
        raise ValueError("Cannot restore pinned runtime")
    from .installation import validate_config
    original = json.loads(files["factory.json"])
    validate_config(original)
    current = json.loads(Path("factory.json").read_bytes())
    for key in ("installation", "repository_id", "owner_id", "owner", "branch", "gateway_id",
                "workspace_id", "principal", "client_id", "issuer", "audience", "providers", "sandbox"):
        if current[key] != original[key]:
            raise ValueError("Restore the original worker authority before Retry.")
    for name, content in files.items():
        destination = directory / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    return binding
