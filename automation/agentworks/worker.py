"""Worker pins and Codex registration shared by setup and delivery."""

from __future__ import annotations

import base64
import json
import re
import subprocess
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from . import image, release
from .contracts import Inventory
from .hosted import Blocked, require
from .openshell import unique

if TYPE_CHECKING:
    from .contracts import Config, JsonObject


# OpenShell supplies a placeholder. The MCP launcher maps it only in the
# isolated Python process. Never put a value for either token in config.
GITHUB = ["/usr/bin/python3", "-I", "/sandbox/github_gate.py"]
MCP = dict(command="/opt/jira/bin/python", args=["-I", "/opt/jira/mcp.py"], cwd="/opt/jira")
BINDING = dict(
    **MCP,
    credential={"JIRA_API_TOKEN": "JIRA_ACCESS_TOKEN"},
    settings=["JIRA_SERVER_URL", "JIRA_EMAIL"],
    env={"PYTHON_DOTENV_DISABLED": "1", "JIRA_VERIFY_SSL": "true"},
)


def validate_jira(config: Config | JsonObject) -> None:
    require(
        re.fullmatch(r"https://[a-zA-Z0-9.-]+", config.get("jira_site", ""))
        and re.fullmatch(r"[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+", config.get("jira_email", "")),
        "registration",
    )


def identity(config: Config, name: str, role: str = "read-only") -> JsonObject:
    from .sandbox import attachments

    bindings: JsonObject = dict(openai="codex")
    permissions = dict(
        github="none",
        jira="none",
        protected="read",
        network="allowlist",
        checkout="write" if role == "coding" else "read",
    )
    for provider in attachments(role):
        if provider != "openai":
            service, access = provider.split("-")
            bindings[service] = BINDING if service == "jira" else "gh"
            permissions[service] = "scoped" if access == "write" else "read"
    return dict(
        name=name,
        image=config["image"],
        codex=config["codex"],
        tools=config["tools"],
        policy=config["policy"],
        role=role,
        sandbox=config["sandbox"],
        bindings=bindings,
        permissions=permissions,
    )


def inventory(data: dict[str, str]) -> Inventory:
    return Inventory(
        skills=sorted(release.WORKER),
        matt=release.MATT,
        files={
            name: sha256(base64.b64decode(value, validate=True)).hexdigest()
            for name, value in data.items()
        },
    )


CHECK = """# verify agentworks Worker
import json, os, pathlib, platform, subprocess

if pathlib.Path.cwd() != pathlib.Path("/sandbox"):
    raise SystemExit(1)


def version(*command, cwd="/sandbox"):
    return subprocess.check_output(command, text=True, cwd=cwd, timeout=10).strip()


jira = version("/opt/jira/bin/python", "-I", "-c",
               "import importlib.metadata, jira_mcp_server.main; print(importlib.metadata.version('jira-mcp-server'))",
               cwd="/opt/jira")
version("flock", "--version")
tools = dict(git=version("git", "--version").removeprefix("git version "),
             gh=version("gh", "--version").splitlines()[0].split()[2],
             python=platform.python_version(), node=version("node", "--version").removeprefix("v"),
             jira=jira)
print(json.dumps(dict(tools=tools, codex=version("codex", "--version"),
                      build=pathlib.Path("/etc/agentworks-build").read_text().strip())))
"""


def verify(
    run: list[str],
    env: dict[str, str] | None,
    config: Config,
    data: dict[str, str],
    permission: JsonObject | None = None,
    *,
    delivery: bool = False,
) -> None:
    def read(reason: str, *args: str) -> JsonObject:
        try:
            p = subprocess.run(
                run + list(args),
                stdin=subprocess.DEVNULL,
                text=True,
                capture_output=True,
                env=env,
                timeout=60,
            )
            require(p.returncode == 0, reason)
            value = json.loads(p.stdout, object_pairs_hook=unique)
            require(isinstance(value, dict), reason)
            return value
        except (ValueError, OSError, subprocess.SubprocessError):
            raise Blocked(reason) from None

    require(
        sha256(json.dumps(data, sort_keys=True).encode()).hexdigest() == release.WORKER_SHA256,
        "worker",
    )
    observed = read("worker", "python3", "-I", "-c", CHECK)
    require(
        observed
        == dict(tools=config["tools"], codex=config["codex"], build=image.tag(config["inputs"])),
        "worker",
    )
    value = read("registration", "codex", "mcp", "get", "jira", "--json")
    enabled, tools, transport = server(config, permission, delivery)
    require(
        value.get("enabled") is enabled
        and value.get("enabled_tools") == tools
        and not value.get("disabled_tools")
        and value.get("name") == "jira"
        and value.get("transport") == transport,
        "registration",
    )
    if permission and not enabled:
        value = read("registration", "codex", "mcp", "get", "github", "--json")
        require(
            value["name"] == "github"
            and value["enabled"] is True
            and value["enabled_tools"] == ["github"]
            and not value.get("disabled_tools")
            and value["transport"]
            == dict(
                command=GITHUB[0],
                args=GITHUB[1:],
                cwd="/sandbox",
                type="stdio",
                env=None,
                env_vars=["GH_TOKEN"],
            ),
            "registration",
        )


def payload() -> dict[str, str]:
    raw = Path("worker.json").read_bytes()
    if sha256(raw).hexdigest() != release.WORKER_SHA256:
        raise ValueError("Restore the original Worker file manifest")
    return json.loads(raw)


def isolation(config: Config) -> None:
    # No independent OpenShell-only equivalence proof is available.
    require(config["sandbox"] == "both", "isolation")


READ = ["get_projects", "get_issue", "search_issues"]


def server(
    config: Config, permission: JsonObject | None, delivery: bool
) -> tuple[bool, list[str], JsonObject]:
    validate_jira(config)
    enabled = permission is None or permission["kind"] == "jira"
    if not enabled:
        return False, [], dict(MCP, type="stdio", env=None, env_vars=[])
    tools = READ.copy() if delivery else ["get_projects"]
    if permission:
        require(permission["site"] == config["jira_site"], "registration")
        tools.extend(
            [
                "search_users",
                "get_project_versions",
                "get_project_components",
                "get_link_types",
                "debug_issue_fields",
                *permission["tools"],
            ]
        )
    settings = dict(JIRA_SERVER_URL=config["jira_site"], JIRA_EMAIL=config["jira_email"])
    launcher = (
        MCP
        if not permission
        else dict(command="python3", args=["-I", "/sandbox/jira_gate.py", "serve"], cwd="/sandbox")
    )
    return enabled, tools, dict(launcher, type="stdio", env=settings, env_vars=["JIRA_API_TOKEN"])


def registration(permission: JsonObject | None, config: Config, *, delivery: bool = True) -> str:
    enabled, tools, transport = server(config, permission, delivery)
    flag = json.dumps(enabled)
    entry = f"""[mcp_servers.jira]
command = "{transport["command"]}"
args = {json.dumps(transport["args"])}
cwd = "{transport["cwd"]}"
env_vars = {json.dumps(transport["env_vars"])}
enabled = {flag}
required = {flag}
enabled_tools = {json.dumps(tools)}
startup_timeout_sec = 60
"""
    if enabled:
        entry += "[mcp_servers.jira.env]\n"
        entry += "".join(
            f"{key} = {json.dumps(value)}\n" for key, value in transport["env"].items()
        )
        entry += "".join(
            f'[mcp_servers.jira.tools.{tool}]\napproval_mode = "approve"\n' for tool in tools
        )
    if permission and not enabled:
        entry += f"""
[mcp_servers.github]
command = "{GITHUB[0]}"
args = {json.dumps(GITHUB[1:])}
cwd = "/sandbox"
env_vars = ["GH_TOKEN"]
enabled = true
required = true
enabled_tools = ["github"]
[mcp_servers.github.tools.github]
approval_mode = "approve"
"""
    return entry
