"""Drive the production checkout confirmation against disposable Git, without OpenShell."""

import json
import subprocess
import time
from pathlib import Path
from typing import cast
from unittest.mock import patch

import agentworks
import pytest
from agentworks import delivery, gateway, openshell, results
from agentworks.contracts import Config, JsonObject


@pytest.mark.parametrize("change", ["empty", "reverted", "changed", "verified"])
def test_completed_work_requires_a_product_change(tmp_path: Path, change: str) -> None:
    tree = tmp_path / "product"
    tree.mkdir()
    env = dict(HOME=str(tmp_path), GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], env=env, cwd=tree, text=True).strip()

    git("init", "-q", "-b", "feature")
    git("config", "user.email", "local@example.invalid")
    git("config", "user.name", "Local")
    git("remote", "add", "origin", "https://github.com/local/product.git")
    git("commit", "--allow-empty", "-m", "Base")
    start = git("rev-parse", "HEAD")
    if change != "empty":
        (tree / "value").write_text("added")
        git("add", "value")
    git("commit", "--allow-empty", "-m", "Claimed implementation")
    record: JsonObject = dict(
        issue=dict(key="TEST-1"), item=dict(type="Task", target="local/product")
    )
    implementation = results.implemented(
        record,
        dict(
            key="TEST-1",
            status="In Progress",
            start=start,
            tested=git("rev-parse", "HEAD"),
            branch="feature",
            base="main",
            destination="local/product",
            push_remote="origin",
            push_target="local/product",
            checks={"check value": "passed"},
        ),
    )
    record["implementation"] = evidence = implementation
    if change in ("verified", "reverted"):
        if change == "reverted":
            git("revert", "--no-edit", "HEAD")
        record["verification"] = evidence = dict(
            start=implementation["tested"], tested=git("rev-parse", "HEAD")
        )

    executable = tmp_path / "openshell"
    executable.write_text(
        """#!/bin/sh
set -eu
[ "$1 $2 $3" = "sandbox exec coding" ]
while [ "$1" != "--" ]; do shift; done
shift
cd "$HOME"
echo "$*" >> commands
exec "$@"
"""
    )
    executable.chmod(0o700)
    token = tmp_path / ".config/openshell/gateways/test/oidc_token.json"
    token.parent.mkdir(parents=True)
    token.write_text(
        json.dumps(
            dict(
                client_credentials=True,
                client_id="test",
                issuer="test",
                expires_at=int(time.time()) + 300,
            )
        )
    )
    config = cast(Config, dict(gateway="test", client_id="test", issuer="test"))
    workspace = gateway.Workspace(
        [str(executable)], openshell.private_env(str(tmp_path), "test"), config
    )
    guided = Path(__file__).parents[2] / "skills/agentworks-guided"
    with patch.object(agentworks, "__path__", [*agentworks.__path__, str(guided)]):
        if change in ("empty", "reverted"):
            with pytest.raises(ValueError, match="product change"):
                delivery.confirm_checkout(workspace, "coding", evidence, record)
        else:
            delivery.confirm_checkout(workspace, "coding", evidence, record)
    assert "git -C product rev-parse HEAD" in (tmp_path / "commands").read_text().splitlines()
