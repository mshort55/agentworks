"""Exercise both builders' public release lookup with an offline curl substitute."""

import json
from pathlib import Path

import pytest
from agentworks import image
from agentworks.hosted import Blocked

ARM = {
    "name": "codex-package-aarch64-unknown-linux-musl.tar.gz",
    "state": "uploaded",
    "digest": "sha256:" + "a" * 64,
}
AMD = {
    "name": "codex-package-x86_64-unknown-linux-musl.tar.gz",
    "state": "uploaded",
    "digest": "sha256:" + "b" * 64,
}
RELEASE = {"tag_name": "rust-v1.2.3", "draft": False, "prerelease": False, "assets": [ARM, AMD]}


@pytest.fixture
def response(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("GH_TOKEN", "synthetic")
    curl = tmp_path / "curl"
    curl.write_text(
        """#!/bin/sh
set -eu
test "$1" = -q
test -z "${HOME-}${GH_TOKEN-}"
test "$#" -eq 6
test "$4" = --header
test "$5" = "Cache-Control: no-cache"
test "$6" = https://api.github.com/repos/openai/codex/releases/latest
exec /bin/cat "$PATH/response"
"""
    )
    curl.chmod(0o700)
    return tmp_path / "response"


def test_current_codex_for_each_architecture(response: Path) -> None:
    response.write_text(json.dumps(RELEASE))
    assert image.codex_release("aarch64") == ("1.2.3", "a" * 64)
    assert image.codex_release("x86_64") == ("1.2.3", "b" * 64)
    response.write_text(json.dumps(RELEASE | {"tag_name": "rust-v2.0.0"}))
    assert image.codex_release("aarch64") == ("2.0.0", "a" * 64)


@pytest.mark.parametrize(
    "data",
    [
        None,
        "{",
        '{"draft": true, ' + json.dumps(RELEASE)[1:],
        json.dumps(RELEASE | {"assets": [AMD]}),
        json.dumps(RELEASE | {"assets": [ARM, ARM]}),
        json.dumps(RELEASE | {"assets": None}),
    ],
    ids=["unavailable", "invalid-json", "duplicate-key", "missing", "duplicate", "invalid-list"],
)
def test_missing_or_ambiguous_release_blocks_build(response: Path, data: str | None) -> None:
    if data is not None:
        response.write_text(data)
    with pytest.raises(Blocked, match=r"^codex-release$"):
        image.codex_release("aarch64")


@pytest.mark.parametrize(
    "changes",
    [
        {"draft": True},
        {"prerelease": True},
        {"draft": 0},
        {"tag_name": "rust-v1.2.3-alpha.1"},
        {"tag_name": "rust-v01.2.3"},
        {"tag_name": "v1.2.3"},
        {"tag_name": None},
        {"assets": [ARM | {"state": "new"}]},
        {"assets": [ARM | {"digest": None}]},
        {"assets": [ARM | {"digest": "sha256:" + "A" * 64}]},
        {"assets": [ARM | {"digest": "sha256:" + "a" * 63}]},
        {"assets": [ARM | {"digest": "sha512:" + "a" * 64}]},
    ],
)
def test_unverified_package_blocks_build(response: Path, changes: dict[str, object]) -> None:
    response.write_text(json.dumps(RELEASE | changes))
    with pytest.raises(Blocked, match=r"^codex-release$"):
        image.codex_release("aarch64")


def test_unsupported_architecture_blocks_build(response: Path) -> None:
    asset = ARM | {"name": "codex-package-riscv64-unknown-linux-musl.tar.gz"}
    response.write_text(json.dumps(RELEASE | {"assets": [asset]}))
    with pytest.raises(Blocked, match=r"^build$"):
        image.codex_release("riscv64")


def test_legacy_recipe_pin_is_distinct_from_incomplete_release_inputs() -> None:
    legacy = {"Dockerfile": "a" * 64, "jira.lock": "b" * 64, "base": "c" * 64}
    codex = "codex-cli 1.2.3"
    assert image.valid_inputs(legacy, codex)
    assert not image.valid_inputs(legacy | {"codex_version": "1.2.3"}, codex)
    assert not image.valid_inputs(legacy | {"codex_sha256": "d" * 64}, codex)
