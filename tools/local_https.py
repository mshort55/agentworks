"""Command-scoped HTTPS for trusted local clients in Linux network namespaces."""

import fcntl
import os
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def isolate(module: str) -> None:
    """Re-enter a tools module in a private network with just loopback."""
    parent = os.environ.pop("_AGENTWORKS_PARENT_NET", None)
    current = os.readlink("/proc/self/ns/net")
    if parent is None:
        os.execve(
            "/usr/bin/unshare",
            ["unshare", "-Urn", sys.executable, "-BS", "-m", module, *sys.argv[1:]],
            dict(HOME="/nonexistent", PATH=os.defpath, _AGENTWORKS_PARENT_NET=current),
        )
    if current == parent or socket.if_nameindex() != [(1, "lo")]:
        raise RuntimeError("Expected isolated loopback")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        fcntl.ioctl(sock, 0x8914, struct.pack("16sH22x", b"lo", 1))  # SIOCSIFFLAGS IFF_UP


@contextmanager
def serve(handler: type[BaseHTTPRequestHandler]) -> Generator[tuple[str, str]]:
    """Yield the loopback authority and temporary certificate for one invocation."""
    if socket.if_nameindex() != [(1, "lo")]:
        raise RuntimeError("Expected isolated loopback")
    with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), handler) as server:
        cert = str(Path(home) / "cert")
        key = str(Path(home) / "key")
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-nodes",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-days",
                "1",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-keyout",
                key,
                "-out",
                cert,
            ],
            cwd=home,
            env=dict(HOME=home, PATH=os.defpath),
            check=True,
            capture_output=True,
            timeout=5,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield f"127.0.0.1:{server.server_port}", cert
        finally:
            server.shutdown()
            thread.join()
