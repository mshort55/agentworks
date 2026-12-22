"""Stream scripted Responses events to one Codex process in a disposable Linux network namespace."""

import fcntl
import json
import secrets
import socket
import struct
import subprocess
import threading
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NotRequired, TypedDict


class Message(TypedDict):
    type: str
    output: NotRequired[str]
    role: NotRequired[str]
    content: list[dict[str, str]]


class Request(TypedDict):
    model: NotRequired[str]
    reasoning: NotRequired[dict[str, str]]
    input: list[Message]
    client_metadata: NotRequired[dict[str, str]]


type Reply = tuple[str, str | int]


def enable_loopback() -> None:
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Expected a private network namespace with loopback only")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        query = struct.pack("16sH22x", b"lo", 0)
        flags = fcntl.ioctl(sock, 0x8913, query)  # SIOCGIFFLAGS
        current = struct.unpack_from("H", flags, 16)[0]
        if not current & 1:
            fcntl.ioctl(sock, 0x8914, struct.pack("16sH22x", b"lo", current | 1))


def events(reply: Reply) -> Iterator[dict[str, object]]:
    kind, value = reply
    token = secrets.token_hex(8)
    response: dict[str, object] = dict(
        id="resp_" + token, object="response", status="in_progress", output=[]
    )
    yield dict(type="response.created", response=response)
    if kind == "message":
        item: dict[str, object] = dict(
            type="message",
            role="assistant",
            id="msg_" + token,
            content=[dict(type="output_text", text=value)],
        )
    else:
        name, arguments = {
            "mcp": (f"mcp__jira__{value}", {}),
            "command": ("exec_command", {"cmd": value, "login": False}),
            "poll": ("write_stdin", {"session_id": value, "chars": "", "yield_time_ms": 5000}),
        }[kind]
        item = dict(
            type="function_call",
            id="fc_" + token,
            call_id="call_" + token,
            name=name,
            arguments=json.dumps(arguments),
        )
    yield dict(
        type="response.output_item.added", output_index=0, item=dict(item, status="in_progress")
    )
    yield dict(
        type="response.output_item.done", output_index=0, item=dict(item, status="completed")
    )
    yield dict(
        type="response.completed", response=dict(response, status="completed", output=[item])
    )


def run(
    argv: Sequence[str],
    responder: Callable[[Request], Reply],
    timeout: float = 120,
    env: Mapping[str, str] | None = None,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    with provider(argv, responder) as command:
        return subprocess.run(
            command, input=stdin, env=env, capture_output=True, text=True, timeout=timeout
        )


@contextmanager
def provider(argv: Sequence[str], responder: Callable[[Request], Reply]) -> Generator[list[str]]:
    """Supply the loopback provider while the caller owns the client lifetime."""
    enable_loopback()
    if "exec" not in argv:
        raise ValueError("Expected a scripted Codex exec invocation")
    position = argv.index("exec") + 1
    errors: list[Exception] = []

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - match the HTTP handler API
            pass

        def do_POST(self) -> None:
            if self.path != "/v1/responses":
                self.send_error(404)
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                reply = responder(body)
                packets = list(events(reply))
            except Exception as exc:
                errors.append(exc)
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for sequence, packet in enumerate(packets):
                record = json.dumps(dict(packet, sequence_number=sequence))
                self.wfile.write(f"event: {packet['type']}\ndata: {record}\n\n".encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as http:
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{http.server_port}/v1"
            config = [
                "-c",
                'model_provider="fixture"',
                "-c",
                'model="gpt-5.4"',
                "-c",
                'model_providers.fixture.name="Fixture"',
                "-c",
                f'model_providers.fixture.base_url="{url}"',
                "-c",
                'model_providers.fixture.wire_api="responses"',
                "-c",
                "model_providers.fixture.request_max_retries=0",
                "-c",
                "model_providers.fixture.stream_max_retries=0",
            ]
            yield [*argv[:position], *config, *argv[position:]]
            if errors:
                raise errors[0]
        finally:
            http.shutdown()
            worker.join()
