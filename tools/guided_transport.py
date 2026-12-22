"""Local transports for the staged Guided helpers inside an isolated session."""

import os
import subprocess
from pathlib import Path

from tools import ROOT
from tools.local import Environment
from tools.local_github import REPO, Store, github_client

DESTINATION = f"https://github.com/{REPO}.git"


class GuidedEnvironment(Environment):
    @property
    def env(self) -> dict[str, str]:
        # Git observes invocations independently, even if a helper skips the shim.
        trace = self.root / "guided-git.jsonl"
        if trace.is_symlink():
            raise ValueError("Refusing redirected Git trace")
        return super().env | {"GIT_TRACE2_EVENT": str(trace)}


def install(directory: Path) -> None:
    for name in ("git", "gh"):
        path = directory / name
        path.write_text(
            "#!/usr/bin/python3 -ISB\n"
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from tools.guided_transport import transport\n"
            f"transport({name!r}, sys.argv[1:])\n"
        )
        path.chmod(0o700)


def transport(tool: str, args: list[str]) -> None:
    local = GuidedEnvironment(ROOT)
    match tool, args:
        case "gh", ["api", endpoint, "--hostname", "github.com", *options]:
            drop = "--input" in options and os.environ.get("DROP_DRAFT") == "1"
            with github_client(Store(local), "author", drop) as env:
                status = subprocess.run(
                    ["gh", "api", endpoint, *options], cwd=env["HOME"], env=env, timeout=10
                ).returncode
                raise SystemExit(status)
        case "git", ["ls-remote", "--refs", url, ref] if url == DESTINATION:
            os.execvpe("git", ["git", "ls-remote", "--refs", str(local.remote), ref], local.env)
        case "git", ["push", "--no-follow-tags", url, refspec] if url == DESTINATION:
            sha, _, branch = refspec.partition(":refs/heads/")
            Store(local).push("author", branch, sha, None, worktree=Path.cwd())
        case "git", [
            (
                "check-ref-format"
                | "remote"
                | "rev-parse"
                | "branch"
                | "status"
                | "merge-base"
                | "config"
                | "rev-list"
                | "show"
                | "verify-commit"
            ),
            *_,
        ]:
            os.execvpe("git", ["git", *args], local.env)
        case _:
            raise SystemExit("Unexpected Guided transport operation")
