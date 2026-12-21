# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Synthetic local registration. Only the referenced registration should be used."""

from hashlib import sha256
import json


def register(home, env, alias):
    env.update(
        AGENTWORKS_CLI_SHA256=sha256((home / "openshell").read_bytes()).hexdigest(),
        AGENTWORKS_CLI_IMAGE_DIGEST="sha256:" + "b" * 64,
        AGENTWORKS_GATEWAY_ENDPOINT="https://gateway.example.test",
        AGENTWORKS_GATEWAY_ISSUER="https://identity.example.test",
        AGENTWORKS_GATEWAY_AUDIENCE="test-audience",
        AGENTWORKS_ADMIN_SUBJECT="local-admin",
        AGENTWORKS_ADMIN_CLIENT_ID="cli",
        OPENSHELL_OIDC_CLIENT_SECRET="sensitive-secret",
        AGENTWORKS_WORKER_CLIENT_ID="worker",
        AGENTWORKS_WORKER_SUBJECT="ci-dev",
        AGENTWORKS_WORKER_CLIENT_SECRET="sensitive-worker",
        AGENTWORKS_DENIED_WORKSPACE="other",
        XDG_CONFIG_HOME=str(home / "config"),
    )
    directory = home / "config/openshell/gateways" / alias
    directory.mkdir(parents=True)
    (home / "config/openshell/active_gateway").write_text("personal")
    (directory / "metadata.json").write_text(
        json.dumps(
            dict(
                name=alias,
                auth_mode="oidc",
                gateway_endpoint=env["AGENTWORKS_GATEWAY_ENDPOINT"],
                oidc_client_id="cli",
                oidc_issuer=env["AGENTWORKS_GATEWAY_ISSUER"],
                oidc_audience=env["AGENTWORKS_GATEWAY_AUDIENCE"],
            )
        )
    )


if __name__ == "__main__":
    # Supply the synthetic credential outside the recorded Codex command.
    import os
    import sys

    os.environ["OPENSHELL_OIDC_CLIENT_SECRET"] = "sensitive-secret"
    from provider_fixture import TOKENS

    os.environ["AGENTWORKS_WORKER_CLIENT_SECRET"] = "sensitive-worker"
    for name in TOKENS:
        os.environ["AGENTWORKS_" + name.upper().replace("-", "_") + "_TOKEN"] = "sensitive-" + name
    os.execvp("agentworks", sys.argv[1:])
