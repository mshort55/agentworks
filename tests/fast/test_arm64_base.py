"""Exercise the build's inventory check with disposable tool versions."""

import subprocess
from pathlib import Path

import pytest

from tools import ROOT


@pytest.mark.parametrize(
    ("tool", "observed", "status"),
    [
        ("dpkg", "amd64", 0),
        ("git", "git version 2.47.4", 0),
        ("gh", "gh version 2.100.1 (2026-11-12)", 0),
        ("python3", "Python 3.12.17", 0),
        ("node", "v24.21.0", 1),
    ],
)
def test_arm64_base_inventory(tmp_path: Path, tool: str, observed: str, status: int) -> None:
    tools = {
        "dpkg": "arm64",
        "git": "git version 2.47.3",
        "gh": "gh version 2.100.0 (2026-11-12)\nhttps://github.com/cli/cli/releases/tag/v2.100.0",
        "python3": "Python 3.12.16",
        "node": "v24.21.0",
    }
    for name, output in tools.items():
        path = tmp_path / name
        path.write_text(f"#!/bin/sh\necho '{output}'\n")
        path.chmod(0o700)
    check = ["/bin/sh", ROOT / "tools/arm64-base/check.sh"]
    env = {"PATH": str(tmp_path)}
    subprocess.run(check, env=env, check=True, timeout=5)
    (tmp_path / tool).write_text(f"#!/bin/sh\necho '{observed}'\nexit {status}\n")
    result = subprocess.run(check, env=env, capture_output=True, text=True, timeout=5)
    assert result.returncode == 1
    if not status:
        assert observed.split(" (")[0] in result.stderr
