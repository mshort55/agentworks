"""Drive the production checkout confirmation against disposable Git, without OpenShell."""

import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import agentworks
import pytest
from agentworks import delivery, gateway, results
from agentworks.contracts import JsonObject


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

    def confirm() -> None:
        delivery.confirm_checkout(Mock(spec=gateway.Workspace), "coding", evidence, record)

    guided = Path(__file__).parents[2] / "skills/agentworks-guided"
    with (
        patch.object(agentworks, "__path__", [*agentworks.__path__, str(guided)]),
        patch.object(
            gateway,
            "inside",
            return_value=[
                "env",
                "-i",
                "-C",
                str(tmp_path),
                *(f"{name}={value}" for name, value in env.items()),
            ],
        ),
    ):
        if change in ("empty", "reverted"):
            with pytest.raises(ValueError, match="product change"):
                confirm()
        else:
            confirm()
