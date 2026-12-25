#!/usr/bin/python3 -B
"""Synthetic CLI and resource history for disposable local OpenShell tests."""

import json
import sys
import time
import uuid
from pathlib import Path
from typing import NoReturn

home = Path.home()
state = home / "active.json"
args = sys.argv[1:]
with (home / "commands").open("a") as out:
    print(json.dumps(sys.argv), file=out)


def reply(data: object) -> NoReturn:
    print(json.dumps(data))
    raise SystemExit()


def arg(key: str) -> str:
    return args[args.index(key) + 1]


def engine() -> None:
    if not state.exists():
        return
    box = json.loads(state.read_bytes())
    if args[0] == "ps":
        print("worker\nsupervisor")
    elif args[:2] == ["volume", "ls"]:
        print("one\ntwo\nthree")
    elif args[:2] == ["volume", "inspect"]:
        reply([dict(Name=name, Labels=labels(box)) for name in args[2:]])
    else:
        assert args[0] == "inspect"
        containers: list[dict[str, object]] = []
        for role, image in (
            ("sandbox", box["annotations"]["image"].split("@")[1]),
            (
                "supervisor",
                "sha256:9c49eee1202c158bbec5680f56167cd34a53eafb0883108622104ef811dd73ee",
            ),
        ):
            metadata = labels(box)
            metadata["openshell.ai/isolation-role"] = role
            containers.append(
                dict(
                    Id="worker" if role == "sandbox" else role,
                    Image=image,
                    Config=dict(Labels=metadata),
                    State=dict(Running=True),
                    HostConfig=dict(NetworkMode="none"),
                )
            )
        reply(containers)


def labels(box: dict[str, str]) -> dict[str, str]:
    return {
        "openshell.ai/sandbox-id": box["id"],
        "openshell.ai/sandbox-name": box["name"],
        "openshell.ai/sandbox-namespace": "test",
    }


if Path(sys.argv[0]).name == "docker":
    engine()
    raise SystemExit()

args = args[4:]
if args[:2] in (["provider", "list"], ["sandbox", "provider"]):
    reply(dict(providers=[]))
if args[:2] == ["sandbox", "list"]:
    if (home / "replace-policy").exists():
        (home / "replace-policy").replace(home / "policy")
    reply(dict(sandboxes=[json.loads(state.read_bytes())] if state.exists() else []))
if args[:2] == ["sandbox", "create"]:
    assert not state.exists()
    policy = json.loads(Path(arg("--policy")).read_bytes())
    policy["filesystem_policy"]["read_only"].append("/var/log")
    saved = dict(
        name=arg("--name"),
        workspace="default",
        id=str(uuid.uuid4()),
        phase="Ready",
        annotations=dict(agentworks=arg("--annotation").split("=")[1], image=arg("--from")),
        policy=policy,
        configuration_admission=dict(state="accepted", error="", policy_hash="h", policy_version=1),
    )
    state.write_text(json.dumps(saved))
    if (home / "lose-create-reply").exists():
        (home / "lose-create-reply").unlink()
        raise SystemExit(1)
    reply(saved)
active = json.loads(state.read_bytes())
if args[:2] == ["sandbox", "get"]:
    reply(active)
if args[:2] == ["policy", "get"]:
    reply(dict(status="effective", hash="h", active_version=1, policy=active["policy"]))
if args[:2] == ["sandbox", "delete"]:
    state.unlink()
    raise SystemExit()
assert args[:2] == ["sandbox", "exec"]
if args[-1] == "validate":
    if (home / "hold-validation").exists():
        (home / "validating").touch()
        for _ in range(500):
            if not (home / "hold-validation").exists():
                break
            time.sleep(0.01)
    reply(dict(outcome="complete", evidence=json.load(sys.stdin)))
if args[-1] in ("api", "data"):
    reply(
        dict(
            outcome="wait", evidence=dict(reason="Await merge", needed="Merge", affected=[args[-1]])
        )
    )
if args[-2:] == ["cat", "product/page.txt"]:
    (home / "checked-out").touch()
    for _ in range(500):
        if (home / "resume").exists():
            print("Page 1 of 2")
            raise SystemExit()
        time.sleep(0.01)
    raise RuntimeError("Checkout barrier expired")
assert args[-4] == "-IBc" and sys.stdin.buffer.read().startswith(b"PACK")
