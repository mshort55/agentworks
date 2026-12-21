# Modified for agentworks distribution. See NOTICE.
ARG AGENTWORKS_BASE
FROM ${AGENTWORKS_BASE} AS base

# The base digest fixes Git, gh 2.100.0, Python 3.12 and Node 24.21.0.
FROM base AS jira
USER root
COPY jira.lock /tmp/jira.lock
RUN python3.12 -m venv /opt/jira && /opt/jira/bin/python -I -m pip install \
    --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/jira.lock
ARG JIRA_SOURCE
ADD ${JIRA_SOURCE} /src
RUN /opt/jira/bin/python -I -m pip install --no-index --no-build-isolation --no-deps /src && \
    /opt/jira/bin/python -I -m pip check && /opt/jira/bin/python -I -c "import jira_mcp_server.main"

FROM base
USER root
COPY --from=jira /opt/jira /opt/jira
COPY <<'PYTHON' /opt/jira/mcp.py
import os
from pathlib import Path
import runpy

if Path.cwd() != Path("/opt/jira") or "JIRA_ACCESS_TOKEN" in os.environ:
    raise SystemExit(1)
os.environ.update(JIRA_ACCESS_TOKEN=os.environ.pop("JIRA_API_TOKEN"),
                  PYTHON_DOTENV_DISABLED="1", JIRA_VERIFY_SSL="true")
runpy.run_module("jira_mcp_server.main", run_name="__main__")
PYTHON
ARG CODEX_VERSION=0.175.0
ARG CODEX_SHA256=b9ee41b79c26c8317001828fc6dd4ea30b38c8b191ec53ae8d56bf3148672281
RUN set -eu; \
    archive=/tmp/codex-release.tar.gz; \
    curl -fsSL --retry 3 -o "$archive" "https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-package-x86_64-unknown-linux-musl.tar.gz"; \
    echo "$CODEX_SHA256  $archive" | sha256sum -c -; \
    mkdir -p /usr/local/lib/codex; \
    tar -xzf "$archive" -C /usr/local/lib/codex; \
    rm "$archive"; \
    ln -sfn /usr/local/lib/codex/bin/codex /usr/bin/codex; \
    test -x /usr/local/bin/gh && test -x /usr/bin/curl

COPY <<'TOML' /etc/codex/config.toml
model_provider = "gateway"
[model_providers.gateway]
name = "OpenAI"
base_url = "https://api.openai.com/v1"
env_key = "OPENAI_API_KEY"
wire_api = "responses"
supports_websockets = false
TOML

ARG AGENTWORKS_BUILD
RUN test "${#AGENTWORKS_BUILD}" = 64 && echo "$AGENTWORKS_BUILD" > /etc/agentworks-build

USER sandbox
RUN set -eu; \
    verify_home=$(mktemp -d "$HOME/.codex-check.XXXXXXXX"); \
    test "$(HOME="$verify_home" codex --version)" = "codex-cli $CODEX_VERSION"; \
    rm -rf "$verify_home"
