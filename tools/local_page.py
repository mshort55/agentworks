"""One message-only Codex patch for the isolated, disposable page count fixture."""

import json
import socket
import subprocess
import sys
import tempfile
from hashlib import file_digest, sha256
from pathlib import Path
from types import ModuleType
from uuid import UUID

# This isolated script receives the checkout's loopback fixture over stdin.
LOOPBACK = "ca9b610aed2133223f1852604e50e9c3c6ab08b446561c3f713db3942fb5e9c4"
PROMPT = "Add page.txt containing Page 1 of 2. Reply only with a unified diff."
PATCH = """diff --git a/page.txt b/page.txt
new file mode 100644
--- /dev/null
+++ b/page.txt
@@ -0,0 +1 @@
+Page 1 of 2"""
CONTENTS = b"Page 1 of 2\n"
METADATA_WARNING = (
    "Model metadata for `gpt-5.4` not found. Defaulting to fallback metadata; "
    "this can degrade performance and cause issues."
)
type Snapshot = dict[Path, tuple[int, bytes]]


def snapshot() -> Snapshot:
    """Include untracked files, directories and .git. Reject links and special files."""
    entries: Snapshot = {}
    for path in Path.cwd().rglob("*"):
        if path.is_symlink():
            raise ValueError("Unexpected fixture symlink")
        if path.is_file():
            with path.open("rb") as stream:
                digest = file_digest(stream, "sha256").digest()
        elif path.is_dir():
            digest = b""
        else:
            raise ValueError("Unexpected fixture entry")
        entries[path] = path.stat().st_mode, digest
    return entries


def response(output: str) -> tuple[str, str]:
    """Accept one completed message. A completed turn can still contain failed tools."""
    events = [json.loads(line) for line in output.splitlines()]
    if len(events) == 5:
        warning = events.pop(1)
        item = warning.get("item", {})
        if (
            warning["type"] != "item.completed"
            or item.get("type") != "error"
            or item.get("severity") != "warning"
            or item.get("message") != METADATA_WARNING
        ):
            raise ValueError("Unexpected Codex event")
    if [event["type"] for event in events] != [
        "thread.started",
        "turn.started",
        "item.completed",
        "turn.completed",
    ]:
        raise ValueError("Expected a single message-only Codex turn")
    message = events[2]["item"]
    if message.get("type") != "agent_message" or message.get("text") != PATCH:
        raise ValueError("Unexpected page patch")
    return str(UUID(events[0]["thread_id"])), message["text"]


def apply(before: Snapshot, patch: str, env: dict[str, str]) -> None:
    target = Path.cwd() / "page.txt"
    if target in before or patch != PATCH or snapshot() != before:
        raise ValueError("Unexpected changes before applying the page patch")
    subprocess.run(
        ["git", "apply", "--whitespace=error", "-"],
        input=(patch + "\n").encode(),
        env=env,
        check=True,
        timeout=5,
    )
    after = snapshot()
    added = after.pop(target, None)
    if added is None or added[0] & 0o111 or target.read_bytes() != CONTENTS or after != before:
        raise ValueError("Expected only the page count change")


def main() -> None:
    source = sys.stdin.buffer.read()
    if sha256(source).hexdigest() != LOOPBACK:
        raise ValueError("Unexpected loopback fixture")
    loopback = ModuleType("loopback")
    exec(source, loopback.__dict__)
    before = snapshot()
    if Path(".git/HEAD").read_text() != "ref: refs/heads/fix/pages\n":
        raise ValueError("Unexpected page fixture branch")
    requests: list[str] = []

    def respond(body: dict[str, object]) -> tuple[str, str]:
        requests.append(json.dumps(body["input"]))
        if len(requests) != 1 or PROMPT not in requests[0]:
            raise ValueError("Unexpected scripted session")
        return "message", PATCH

    with tempfile.TemporaryDirectory(dir=Path.cwd().parent) as home:
        codex = Path(home) / ".codex"
        codex.mkdir()
        env = dict(
            HOME=home,
            CODEX_HOME=str(codex),
            PATH="/usr/local/bin:/usr/bin:/bin",
            LANG="C.UTF-8",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_ALLOW_PROTOCOL="file",
        )
        version = subprocess.check_output(
            ["codex", "--version"], env=env, timeout=5, text=True
        ).strip()
        if version != "codex-cli 0.180.0":
            raise ValueError("Unexpected worker Codex client")
        argv = [
            "codex",
            "exec",
            "-c",
            "analytics.enabled=false",
            "-c",
            "feedback.enabled=false",
            "--json",
            "--ephemeral",
            "--sandbox",
            "workspace-write",
            "-c",
            "sandbox_workspace_write.network_access=true",
            PROMPT,
        ]
        with (
            loopback.provider(argv, respond) as command,
            subprocess.Popen(
                command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True
            ) as process,
        ):
            try:
                output, _ = process.communicate(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
            if process.returncode or len(requests) != 1:
                raise ValueError("Incomplete scripted Codex session")
        session, patch = response(output)
        apply(before, patch, env)
    print(
        json.dumps(
            dict(
                client=version,
                session=session,
                pid=process.pid,
                interfaces=[name for _, name in socket.if_nameindex()],
                termination="verified",
            )
        )
    )


if __name__ == "__main__":
    main()
