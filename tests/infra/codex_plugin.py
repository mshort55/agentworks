"""File-backed Codex plugin client for synthetic installer checks."""

from pathlib import Path

# Implement the two plugin operations the installer uses. Any other invocation fails.
PLUGIN = """#!/bin/sh
set -eu
cd "$CODEX_HOME"
case "$*" in
    "plugin marketplace add "*)
        printf '%s' "$4" > marketplace
        printf '[marketplaces.agentworks]\\nsource = "%s"\\n' "$4" > config.toml
        ;;
    "plugin add agentworks@agentworks")
        mkdir -p plugins/cache/agentworks/agentworks
        cp -R "$(cat marketplace)" plugins/cache/agentworks/agentworks/fixture
        printf '[plugins."agentworks@agentworks"]\\nenabled = true\\n' >> config.toml
        ;;
    *) exit 1 ;;
esac
"""


def plugin_bin(home: Path) -> Path:
    tools = home / "bin"
    tools.mkdir()
    codex = tools / "codex"
    codex.write_text(PLUGIN)
    codex.chmod(0o700)
    return tools
