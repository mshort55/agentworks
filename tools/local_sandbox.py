"""Run provider-free probes on a dedicated local ARM64 OpenShell test gateway."""

import json
import re
import secrets
import subprocess
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from agentworks.contracts import JsonObject

from tools.arm64_openshell import IMAGES

SUPERVISOR = "sha256:" + IMAGES["quay.io/ai-openshell/supervisor"][1]


def require(condition: object, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


@dataclass(frozen=True)
class Gateway:
    command: list[str]
    image: str
    policy: Path
    namespace: str
    evidence: Path
    env: dict[str, str]
    docker: str = "docker"
    authorize: Callable[[bytes], None] | None = None

    def read(self, *args: str) -> JsonObject:
        return json.loads(
            subprocess.check_output(
                [*self.command, *args, "-o", "json"],
                env=self.env,
                stdin=subprocess.DEVNULL,
                timeout=60,
            )
        )

    def engine(self, *args: str) -> str:
        return subprocess.check_output(
            [self.docker, *args], env=self.env, stdin=subprocess.DEVNULL, timeout=30, text=True
        )

    @contextmanager
    def create(self, name: str) -> Generator["Sandbox"]:
        """Record ownership before launch. Leave uncertain resources for reconciliation."""
        require(re.fullmatch(r"[a-z][a-z0-9-]{0,18}", name), "Invalid local sandbox name")
        require(re.fullmatch(r"[^@]+@sha256:[a-f0-9]{64}", self.image), "Pin the worker image")
        require(self.read("provider", "list")["providers"] == [], "Expected an empty gateway")
        entries = self.read("sandbox", "list")["sandboxes"]
        require(all(item["name"] != name for item in entries), "Sandbox already exists")
        snapshot = self.policy.read_bytes()
        if self.authorize is not None:
            self.authorize(snapshot)
        path = self.evidence / name
        path.mkdir(mode=0o700, parents=True)
        owner = secrets.token_hex(16)
        (path / "owner").write_text(owner)
        policy = path / "requested.yaml"
        policy.write_bytes(snapshot)
        expected = json.loads(policy.read_bytes())
        # OpenShell adds its supervisor log directory to every policy.
        expected["filesystem_policy"]["read_only"].append("/var/log")
        started = time.time()
        receipt = self.read(
            "sandbox",
            "create",
            "--name",
            name,
            "--annotation",
            "agentworks=" + owner,
            "--annotation",
            "image=" + self.image,
            "--from",
            self.image,
            "--detach",
            "--no-auto-providers",
            "--no-create-retry",
            "--no-tty",
            "--timeout",
            "40",
            "--policy",
            str(policy),
        )
        box = Sandbox(self, name, str(UUID(receipt["id"])), owner, path, expected)
        box.check_owner(receipt)
        try:
            box.record("created", started=started)
            for _ in range(100):
                if box.status()["phase"] == "Ready":
                    break
                time.sleep(0.1)
            box.verify()
            yield box
        finally:
            box.delete()


@dataclass(frozen=True)
class Sandbox:
    gateway: Gateway
    name: str
    id: str
    owner: str
    path: Path
    policy: JsonObject

    @property
    def command(self) -> list[str]:
        return [
            *self.gateway.command,
            "sandbox",
            "exec",
            "--no-tty",
            "--no-login-shell",
            self.name,
            "--",
        ]

    def run(self, *args: str, data: bytes = b"") -> bytes:
        self.verify()
        return subprocess.check_output(
            [*self.command, *args], input=data, env=self.gateway.env, timeout=120
        )

    def record(self, event: str, **values: object) -> None:
        with (self.path / "events.jsonl").open("a") as out:
            print(json.dumps(dict(event=event, time=time.time(), id=self.id, **values)), file=out)

    def check_owner(self, state: JsonObject) -> None:
        require(
            state["name"] == self.name
            and state["workspace"] == "default"
            and state["id"] == self.id
            and state["annotations"]["agentworks"] == self.owner
            and state["annotations"]["image"] == self.gateway.image,
            "Uncertain sandbox ownership",
        )

    def status(self) -> JsonObject:
        state = self.gateway.read("sandbox", "get", self.name)
        self.check_owner(state)
        return state

    def resources(self) -> tuple[list[str], list[str]]:
        engine = self.gateway.engine
        selector = "label=openshell.ai/sandbox-id=" + self.id
        return (
            engine("ps", "-aq", "--no-trunc", "--filter", selector).splitlines(),
            engine("volume", "ls", "-q", "--filter", selector).splitlines(),
        )

    def verify(self) -> None:
        state = self.status()
        admission = state["configuration_admission"]
        effective = self.gateway.read("policy", "get", self.name, "--full")
        require(
            state["phase"] == "Ready"
            and admission["state"] == "accepted"
            and not admission["error"]
            and effective["status"] == "effective"
            and effective["hash"] == admission["policy_hash"]
            and effective["active_version"] == admission["policy_version"]
            and effective["policy"] == state["policy"] == self.policy,
            "Unverified sandbox policy",
        )
        providers = self.gateway.read("sandbox", "provider", "list", self.name)
        require(providers["providers"] == [], "Unexpected sandbox providers")
        ids, volumes = self.resources()
        require(len(ids) == 2 and len(volumes) == 3, "Unexpected sandbox resources")
        for volume in json.loads(self.gateway.engine("volume", "inspect", *volumes)):
            labels = volume["Labels"]
            require(
                volume["Name"] in volumes
                and labels["openshell.ai/sandbox-id"] == self.id
                and labels["openshell.ai/sandbox-namespace"] == self.gateway.namespace,
                "Unexpected sandbox volume",
            )
        containers: dict[str, JsonObject] = {}
        for item in json.loads(self.gateway.engine("inspect", *ids)):
            labels = item["Config"]["Labels"]
            require(
                item["Id"] in ids
                and item["State"]["Running"]
                and labels["openshell.ai/sandbox-name"] == self.name
                and labels["openshell.ai/sandbox-id"] == self.id
                and labels["openshell.ai/sandbox-namespace"] == self.gateway.namespace,
                "Unexpected sandbox container",
            )
            containers[labels["openshell.ai/isolation-role"]] = dict(
                id=item["Id"], image=item["Image"], network=item["HostConfig"]["NetworkMode"]
            )
        worker = containers["sandbox"]
        require(
            worker["image"] == self.gateway.image.split("@")[1]
            and worker["network"] == "none"
            and containers["supervisor"]["image"] == SUPERVISOR,
            "Unverified sandbox image or network",
        )
        self.record(
            "verified",
            containers=containers,
            volumes=volumes,
            policy=effective["hash"],
            providers=[],
        )

    def delete(self) -> None:
        ids, volumes = self.resources()
        self.status()
        self.record("deleting", containers=ids, volumes=volumes)
        subprocess.run(
            [*self.gateway.command, "sandbox", "delete", self.name],
            check=True,
            env=self.gateway.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            timeout=60,
        )
        for _ in range(80):
            if self.resources() == ([], []):
                break
            time.sleep(0.25)
        require(self.resources() == ([], []), "Sandbox containers or volumes remain")
        entries = self.gateway.read("sandbox", "list")["sandboxes"]
        require(
            all(item["id"] != self.id and item["name"] != self.name for item in entries),
            "Sandbox retirement unverified",
        )
        self.record("absent")
