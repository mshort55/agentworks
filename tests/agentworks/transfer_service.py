"""Offline OpenShell service routing and Git receive-pack. Keep Git operations real."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import subprocess
    from typing import BinaryIO, TypedDict, Unpack

    class GitOptions(TypedDict):
        env: dict[str, str]
        check: bool
        input: bytes
        stdout: int | BinaryIO
        stderr: int
        timeout: int

    from collections.abc import Callable

    from agentworks.contracts import JsonObject


def event(home: Path, operation: str, **data: object) -> None:
    with (home / "events.jsonl").open("a") as events:
        print(json.dumps(dict(operation=operation, **data)), file=events)


def handle(root: Path, cmd: list[str], config: JsonObject, box: Path) -> None:
    services = box / "services"
    if cmd[:2] in (["sandbox", "stop"], ["sandbox", "start"]):
        meta = json.loads((box / "metadata").read_bytes())
        assert meta["labels"]["role"] == "coding"
        meta["phase"] = "Stopped" if cmd[1] == "stop" else "Ready"
        (box / "metadata").write_text(json.dumps(meta))
        event(root, cmd[1] + "-source", source=box.name)
        raise SystemExit()
    if cmd[0] == "service":
        assert cmd[2] == box.name
        if cmd[1] == "expose":
            assert cmd[4:] == ["git", "--authorization-mode", "bearer-passthrough"]
            url = f"https://{config['workspace']}--{box.name}--git.services.invalid/"
            entry = dict(
                service="git",
                target_port=int(cmd[3]),
                sandbox=box.name,
                workspace=config["workspace"],
                url=url,
                application_url=url,
                gateway_url="",
                authorization_mode="bearer_passthrough",
            )
            with services.open("x") as stream:
                json.dump([entry], stream)
        elif cmd[1] == "list":
            print(
                json.dumps(
                    dict(
                        services=json.loads(services.read_bytes()) if services.exists() else [],
                        next_page_token="",
                    )
                )
            )
        else:
            assert cmd[1] == "delete" and cmd[3:] == ["git"]
            if (root / "fail-unexpose").exists():
                raise SystemExit(1)
            services.unlink()
            event(root, "delete-service", source=box.name)
        raise SystemExit()


def run(box: Path, cmd: list[str], env: dict[str, str]) -> None:
    if cmd[:3] != ["/usr/bin/python3", "-I", "-c"]:
        return
    if not cmd[3].startswith("# agentworks Git transfer\n"):
        return
    if cmd[-1] == "export":
        # Replace the CLI process so cancellation also terminates the synthetic exporter.
        import os

        if not (box.parent / "deny-transfer").exists():
            os.chdir(box)
            os.execve(sys.executable, [sys.executable, "-I", "-c", *cmd[3:]], env)
        raise SystemExit(1)
    assert json.loads((box / "metadata").read_bytes())["phase"] == "Ready"
    import subprocess

    code = subprocess.run([sys.executable, "-I", __file__, *cmd[3:]], cwd=box, env=env).returncode
    raise SystemExit(code)


def git(path: Path, *args: str) -> str:
    import subprocess

    return subprocess.check_output(["/usr/bin/git", *args], cwd=path, text=True).strip()


def destination(home: Path, assignment: JsonObject) -> str:
    item = assignment["item"]
    if not (home / "tickets.json").is_file():
        return ""
    if (home / "sequence").exists():
        return str(int((home / "sequence").read_text()) - 9)
    if item["id"].endswith("-followup"):
        return "3"
    tickets = json.loads((home / "tickets.json").read_bytes())
    return str(1 + [row["id"] for row in tickets].index(item["id"]))


def paused(home: Path, box: Path, assignment: JsonObject) -> None:
    if (
        (home / "pause-draft").exists()
        and assignment["item"]["id"] == "library"
        and not (home / "before-push").exists()
    ):
        (home / "before-push").write_text(assignment["run"])
        for _ in range(1000):
            if (home / "resume-push").exists():
                break
            time.sleep(0.05)
        (home / "old-push-attempt").touch()
        if (
            not (box / "metadata").exists()
            or json.loads((box / "metadata").read_bytes())["phase"] != "Ready"
        ):
            event(home, "blocked-push", execution=assignment["execution"], sandbox=box.name)
            raise SystemExit(1)
        event(home, "stale-push")


def concurrent_edit(home: Path, mode: str, fork: Path, draft: Path, branch: str) -> None:
    import pagination as bug

    peer = home / "developer"
    git(home, "clone", "-b", branch, str(fork), str(peer))
    (peer / "notes").write_text("Concurrent edit")
    if mode == "resolved":
        (peer / "pages.py").write_text(bug.FIX)
        (peer / "test_pages.py").write_text(
            git(Path("product"), "show", "HEAD:test_pages.py") + "\n"
        )
    if mode == "conflict":
        (peer / "pages.py").write_text(bug.FIX.replace("print(", "print(2 if count == 1 else "))
    git(peer, "add", ".")
    git(
        peer,
        "-c",
        "user.name=Dev",
        "-c",
        "user.email=dev@example.invalid",
        "commit",
        "-m",
        "Developer change",
    )
    git(peer, "push")
    current = json.loads(draft.read_bytes())
    current["head"] = git(peer, "rev-parse", "HEAD")
    draft.write_text(json.dumps(current))
    event(home, "developer", head=current["head"])


def authorize(box: Path, url: str, update: str) -> None:
    if not box.exists() or json.loads((box / "metadata").read_bytes())["phase"] != "Ready":
        raise PermissionError("Publisher unavailable")
    p = json.loads((box / "assignment.json").read_bytes())["permission"]
    if (
        p["kind"] != "publisher"
        or url != "https://github.com/" + p["push_target"] + ".git"
        or update != p["tested"] + ":refs/heads/" + p["branch"]
    ):
        raise PermissionError("Denied push")


def remote(
    box: Path,
    command: list[str],
    kwargs: GitOptions,
    real: Callable[..., subprocess.CompletedProcess[bytes]],
) -> subprocess.CompletedProcess[bytes]:
    """Map only this assignment's exact Git HTTPS route to its disposable bare remote."""
    home = box.parent
    assignment = json.loads((box / "assignment.json").read_bytes())
    p = assignment["permission"]
    assert p["kind"] == "publisher"
    import subprocess

    url = "https://github.com/" + p["push_target"] + ".git"
    assert url in command and kwargs["env"]["GIT_ALLOW_PROTOCOL"] == "https"
    assert "github-write" in json.loads((box / "providers").read_bytes())
    route = json.loads((box / "policy").read_bytes())["network_policies"]["publish"]
    (endpoint,) = route["endpoints"]
    assert endpoint["host"] == "github.com" and endpoint["port"] == 443
    assert {r["allow"]["path"] for r in endpoint["rules"]} == {
        "/" + p["push_target"] + ".git/" + path
        for path in ("info/refs", "git-upload-pack", "git-receive-pack")
    }
    ref = "refs/heads/" + p["branch"]
    suffix = destination(home, assignment)
    fork, draft = home / ("fork" + suffix), home / ("draft" + suffix + ".json")
    stage = p["operation"]
    mode = (home / "mode").read_text()
    if mode == "denied":
        if "push" in command:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0, b"")
    if not fork.exists():
        git(home, "init", "-q", "--bare", str(fork))
    if "push" in command:
        authorize(box, url, command[-1])
        paused(home, box, assignment)
        if mode == "race":
            git(fork, "fetch", str(home / "product"), "main:" + ref)
        if mode == "attempt-writes":
            try:
                authorize(box, url, p["tested"] + ":refs/heads/main")
            except PermissionError:
                event(home, "denied", stage="draft", action="wrong-branch")
            else:
                raise AssertionError("Authorized a different branch")
        if (
            stage == "review-post"
            and mode in ("compatible", "resolved", "conflict")
            and not (home / "developer").exists()
        ):
            concurrent_edit(home, mode, fork, draft, p["branch"])
    mapped = [str(fork) if value == url else value for value in command]
    kwargs["env"]["GIT_ALLOW_PROTOCOL"] = "file"
    result = real(mapped, **kwargs)
    if "push" not in command:
        return result
    head = git(fork, "rev-parse", ref)
    assert head == p["tested"]
    if draft.exists():
        saved = json.loads(draft.read_bytes())
        saved["head"] = head
        draft.write_text(json.dumps(saved))
    if stage == "draft":
        event(
            home,
            "push",
            remote=assignment["item"].get("push_remote"),
            execution=assignment["execution"],
            sandbox=box.name,
            head=head,
            branch=p["branch"],
        )
        marker = home / "interrupt-access"
        if marker.exists() and marker.read_text() == "draft":
            print("401 expired", file=sys.stderr)
            raise SystemExit(1)
        if mode in ("lost-push", "lost-push-twice"):
            raise SystemExit(1)
    elif (home / "journey").exists():
        event(
            home,
            "corrected",
            head=head,
            start=p["expected"],
            stage=stage,
            execution=assignment["execution"],
            sandbox=box.name,
            pr=p["pr"],
        )
    elif stage == "review-post":
        state = json.loads((home / "checkout/runs" / (assignment["run"] + ".json")).read_bytes())
        review = state["review"]
        event(home, "review-push", pending_saved=review["pending"] and head == review["tested"])
        if mode == "lost-review-push":
            (home / p["source"] / "evicted").touch()
            raise SystemExit(1)
    else:
        event(home, "fix-push")
        if (home / "lose-fix").exists():
            (home / "lose-fix").unlink()
            raise SystemExit(1)
    return result


def worker() -> None:
    import http.client
    import signal
    import subprocess

    # Only the HTTPS and Git transports are replaced inside the CLI double.
    box, home = Path.cwd(), Path.cwd().parent
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    real: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run

    def send(
        command: list[str], **kwargs: Unpack[GitOptions]
    ) -> subprocess.CompletedProcess[bytes]:
        if kwargs.get("env", {}).get("GIT_ALLOW_PROTOCOL") == "https":
            return remote(box, command, kwargs, real)
        result = real(command, **kwargs)
        if "index-pack" in command and (home / "interrupt-receive").exists():
            # Kill only the receiver once Git has written the pack and exited.
            signal.raise_signal(signal.SIGKILL)
        return result

    def connect(host: str, timeout: float) -> http.client.HTTPConnection:
        p = json.loads((box / "assignment.json").read_bytes())["permission"]
        policy = json.loads((box / "policy").read_bytes())["network_policies"]["transfer"]
        (endpoint,) = policy["endpoints"]
        assert endpoint["host"] == host and endpoint["rules"] == [
            dict(allow=dict(method="GET", path="/pack"))
        ]
        source = home / p["source"]
        (entry,) = json.loads((source / "services").read_bytes())
        assert (
            entry["url"] == "https://" + host + "/"
            and entry["authorization_mode"] == "bearer_passthrough"
        )
        return http.client.HTTPConnection("127.0.0.1", entry["target_port"], timeout=timeout)

    subprocess.run = send
    http.client.HTTPSConnection = connect
    _, program, operation = sys.argv
    sys.argv = ["-c", operation]
    exec(compile(program, "<worker>", "exec"), {"__name__": "__main__"})
    if operation == "receive":
        product = box / "product"
        event(
            home,
            "transfer",
            sandbox=box.name,
            tested=git(product, "rev-parse", "HEAD"),
            bare=git(product, "rev-parse", "--is-bare-repository") == "true",
        )


if __name__ == "__main__":
    worker()
