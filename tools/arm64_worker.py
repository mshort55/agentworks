"""Stage a private Linux ARM64 development worker context without invoking Docker."""

import argparse
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from automation.agentworks import hosted, image, worker
from tools import ROOT
from tools.staging import substitute

JIRA = (
    "pyproject.toml",
    "README.md",
    "LICENSE",
    "jira_mcp_server/__init__.py",
    "jira_mcp_server/client.py",
    "jira_mcp_server/config.py",
    "jira_mcp_server/main.py",
    "jira_mcp_server/server.py",
)
BASE = "tools/arm64-base/"
WORKER = "automation/worker/"


def committed(repo: Path, revision: str, paths: tuple[str, ...]) -> dict[str, bytes]:
    def git(*args: str) -> bytes:
        return subprocess.check_output(
            ["git", "--no-replace-objects", *args],
            cwd=repo,
            env=dict(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_CONFIG_NOSYSTEM="1"),
            timeout=10,
        )

    if Path(git("rev-parse", "--show-toplevel").decode().strip()) != repo.resolve():
        raise ValueError("Supply the root of a local checkout")
    if git("cat-file", "-t", revision) != b"commit\n":
        raise ValueError("Expected a local commit")
    blobs: dict[str, bytes] = {}
    for line in git("ls-tree", "-z", revision, "--", *paths).split(b"\0"):
        if not line:
            continue
        header, path = line.split(b"\t", 1)
        mode, kind, oid = header.split()
        name = path.decode()
        if mode not in (b"100644", b"100755") or kind != b"blob" or name not in paths:
            raise ValueError("Worker inputs must be regular files")
        blobs[name] = git("cat-file", "blob", oid.decode())
    if blobs.keys() != set(paths):
        raise ValueError("Missing worker input")
    return blobs


def stage(jira: Path, commit: str, output: Path) -> str:
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Provide the full Jira MCP commit ID")
    inputs = committed(
        ROOT,
        "HEAD",
        (BASE + "Dockerfile", BASE + "check.sh", WORKER + "Dockerfile", WORKER + "jira.lock"),
    )
    files = {"jira/" + path: data for path, data in committed(jira, commit, JIRA).items()}
    files["check.sh"] = inputs[BASE + "check.sh"]
    files["jira.lock"] = inputs[WORKER + "jira.lock"]
    version, checksum = image.codex_release("aarch64")
    print(f"Codex {version} sha256:{checksum}", file=sys.stderr)
    output.mkdir(mode=0o700)
    for name, data in files.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    recipe = output / "Dockerfile"
    recipe.write_bytes(inputs[WORKER + "Dockerfile"])
    substitute(
        recipe,
        "ARG AGENTWORKS_BASE\nFROM ${AGENTWORKS_BASE} AS base",
        inputs[BASE + "Dockerfile"].decode(),
    )
    substitute(recipe, "\nARG TARGETARCH", " AS base\nARG TARGETARCH")
    substitute(
        recipe,
        "ARG JIRA_SOURCE\nADD ${JIRA_SOURCE} /src\nRUN ",
        "COPY jira /src\nRUN --network=none ",
    )
    substitute(
        recipe,
        "--no-cache-dir --require-hashes",
        "--disable-pip-version-check --no-cache-dir --require-hashes",
    )
    substitute(recipe, "ARG CODEX_VERSION\nARG CODEX_SHA256\n", "")
    substitute(
        recipe,
        "rust-v${CODEX_VERSION}/codex-package-x86_64",
        f"rust-v{version}/codex-package-aarch64",
    )
    substitute(recipe, "$CODEX_SHA256", checksum)
    substitute(recipe, "codex-cli $CODEX_VERSION", f"codex-cli {version}")
    substitute(recipe, "USER sandbox\nRUN ", "USER sandbox\nRUN --network=none ")
    with recipe.open("a") as stream:
        stream.write("\nRUN --network=none python3 -I - <<'PYTHON'\n" + worker.CHECK)
        stream.write('if jira != "0.3.0": raise SystemExit(1)\nPYTHON\n')

    files["Dockerfile"] = recipe.read_bytes()
    hashes = {name: sha256(data).hexdigest() for name, data in files.items()}
    build = image.tag({"development/linux/arm64": commit, **hashes})
    substitute(recipe, "ARG AGENTWORKS_BUILD\nRUN ", f"RUN AGENTWORKS_BUILD={build} && ")
    return build


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jira", type=Path)
    parser.add_argument("commit")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        print(stage(args.jira, args.commit, args.output))
    except hosted.Blocked as exc:
        parser.exit(1, hosted.REMEDIES[exc.reason] + "\n")
