"""Run the pinned unmodified server from a disposable copy with loopback Jira."""

import base64
import json
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import TestCase


def start(test: TestCase, root: Path) -> list[str]:
    history: list[str] = []

    class Jira(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - match the HTTP handler API
            pass

        def do_GET(self) -> None:
            expected = base64.b64encode(b"test@example.test:controlled").decode()
            assert self.headers.get("Authorization") == "Basic " + expected
            key = self.path.split("?")[0].split("/")[-1]
            history.append(key)
            result: object = dict(
                serverInfo=dict(versionNumbers=[9, 1, 0], deploymentType="Server"),
                myself=dict(displayName="Other"),
                field=[],
                project=[dict(key="LAB", name="Test")],
            )[key]
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())

    server = HTTPServer(("127.0.0.1", 0), Jira)
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    jira = root / "jira"
    (jira / "bin").mkdir(parents=True)
    shutil.copyfile(__file__, jira / "controlled.py")
    run = "exec /usr/bin/python3 -I controlled.py"
    # Emulate OpenShell process-scoped provider injection. No ambient credentials.
    launcher = jira / "bin/python"
    launcher.write_text(f"""#!/bin/sh
set -eu
test "$PWD" = "{jira}"
export JIRA_SERVER_URL=http://127.0.0.1:{server.server_port}
export JIRA_EMAIL=test@example.test JIRA_ACCESS_TOKEN=controlled
export PYTHON_DOTENV_DISABLED=1 JIRA_VERIFY_SSL=true
{run}
""")
    launcher.chmod(0o700)
    return history


def scripted() -> None:
    """Minimal stdio service for machines without the local Jira Python toolchain."""
    import sys
    import urllib.request

    def get(endpoint: str) -> object:
        req = urllib.request.Request(os.environ["JIRA_SERVER_URL"] + "/" + endpoint)
        credentials = os.environ["JIRA_EMAIL"] + ":" + os.environ["JIRA_ACCESS_TOKEN"]
        req.add_header("Authorization", "Basic " + base64.b64encode(credentials.encode()).decode())
        with urllib.request.urlopen(req, timeout=5) as response:
            return json.load(response)

    get("myself")
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        result: dict[str, object]
        if message["method"] == "initialize":
            result = dict(
                protocolVersion=message["params"]["protocolVersion"],
                capabilities={"tools": {}},
                serverInfo=dict(name="controlled", version="1"),
            )
        elif message["method"] == "tools/list":
            result = dict(
                tools=[
                    dict(
                        name="get_projects",
                        description="Read Jira projects",
                        inputSchema=dict(type="object", properties={}),
                    )
                ]
            )
        elif message["method"] == "tools/call":
            assert message["params"]["name"] == "get_projects"
            result = dict(content=[dict(type="text", text=json.dumps(get("project")))])
        else:
            result = {}
        print(json.dumps(dict(jsonrpc="2.0", id=message["id"], result=result)), flush=True)


if __name__ == "__main__":
    scripted()
