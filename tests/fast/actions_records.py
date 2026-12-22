"""Exercise the installed package in an isolated interpreter with a synthetic receipt."""

import json
import os
import sys
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path.cwd()))
from agentworks import actions, controls, gateway, intake, notifications, results, targets
from agentworks.contracts import JsonObject, load_record
from agentworks.github import Repository


class Records(Repository):
    def __init__(self, path: str, initial: JsonObject) -> None:
        super().__init__("dev")
        self.path = path
        self.data = json.dumps(initial).encode()
        self.version = 0

    def read(self, path: str) -> tuple[bytes, str]:
        assert path == self.path
        return self.data, str(self.version)

    def put(self, path: str, data: bytes, sha: str | bytes | None = None) -> str:
        assert (path, sha) == (self.path, str(self.version))
        self.data = data
        self.version += 1
        return str(self.version)


def validate(request: JsonObject) -> JsonObject:
    selection, pin = request["selection"], request["release"]
    run = intake.validation_id(selection, pin)
    path = f"validations/{run}.json"
    repo = Records(path, request["receipt"])
    workers: list[JsonObject] = []

    def execute(workspace: object, task: JsonObject, files: dict[str, str]) -> bytes:
        current = load_record(repo.read(path)[0])
        assert current["status"] == "running" and current["execution"] == task["execution"]
        workers.append(dict(files=files, execution=task["execution"], attempt=task["attempt"]))
        if len(workers) == 1:
            raise gateway.Interrupted
        reply = {key: task[key] for key in ("run", "revision", "execution", "stage")}
        return json.dumps(dict(reply, outcome="wait", evidence=request["blocker"])).encode()

    os.environ.update(GITHUB_SHA="rev", GITHUB_RUN_ID="12", GITHUB_RUN_ATTEMPT="1")
    initial = intake.initial_validation(
        request["receipt"], run, False, pin, "rev", "private", selection
    )
    assert initial
    with patch.multiple(gateway, connect=Mock(), execute=execute):
        actions.validate(repo, path, Mock(), dict(initial, validation=run), selection["files"], "0")
    saved = load_record(repo.read(path)[0])
    again = intake.initial_validation(saved, run, False, pin, "rev", "private", selection)
    return dict(receipt=saved, workers=workers, eligible_again=again is not None)


class PrivateRecords(Repository):
    """File-backed substitute for one private run and its original request."""

    def __init__(self, run: str) -> None:
        super().__init__("dev")
        self.receipt = f"runs/{run}.json"
        self.request = f"requests/{run}.json"
        self.store = Path.cwd().parent / "private"

    def read(self, path: str) -> tuple[bytes, str]:
        assert path == self.receipt or path == self.request + "?ref=rev"
        data = (self.store / path.partition("?")[0]).read_bytes()
        return data, sha256(data).hexdigest()

    def put(self, path: str, data: bytes, sha: str | bytes | None = None) -> str:
        assert path == self.receipt and sha == self.read(path)[1]
        (self.store / path).write_bytes(data)
        return sha256(data).hexdigest()

    def log(self, **event: object) -> None:
        with (self.store / "operations.jsonl").open("a") as stream:
            print(json.dumps(event), file=stream)


def delivery(request: JsonObject) -> None:
    run, fault = request["run"], request["fault"]
    repo = PrivateRecords(run)
    raw, token = repo.read(repo.receipt)
    record = load_record(raw)
    starts = 0
    reads = 0

    def provider(
        path: str, method: str = "GET", body: object = None, *, pages: bool = False
    ) -> list[JsonObject]:
        nonlocal reads
        repo.log(method=method, path=path)
        if path.endswith("/comments"):
            if method == "GET":
                return []
            raise ValueError("Issue missing")
        assert method == "GET" and pages and path == repo.root + "/issues?state=all"
        reads += 1
        if (fault == "removed" and reads > 1) or (fault == "removed-before-replacement" and starts):
            return []
        return [request["issue"]]

    def inspect(*args: object) -> JsonObject:
        if fault == "revoked":
            raise ValueError("Authority revoked")
        return dict(push_target="other/app" if fault == "destination" else "team/app")

    def execute(workspace: object, task: JsonObject, files: dict[str, str]) -> bytes:
        nonlocal starts
        repo.log(method="launch", files=files, execution=task["execution"])
        starts += 1
        if starts == 1:
            raise gateway.Interrupted
        reply = {key: task[key] for key in ("run", "revision", "execution", "stage")}
        return json.dumps(dict(reply, outcome="wait", evidence=request["blocker"])).encode()

    os.environ.update(GITHUB_SHA="rev", GITHUB_RUN_ID="12", GITHUB_RUN_ATTEMPT="1")
    with (
        patch.multiple(gateway, connect=Mock(), execute=execute),
        patch.object(notifications, "api", provider),
        patch.object(targets, "inspect", inspect),
    ):
        files = controls.snapshot(repo, record)
        actions.validate(repo, repo.receipt, Mock(), record, files, token)
        if fault.startswith("removed"):
            notifications.sync(repo, repo.receipt)


if __name__ == "__main__":
    request = json.load(sys.stdin)
    if "issue" in request:
        try:
            delivery(request)
        except ValueError as error:
            print(json.dumps(dict(error=str(error))))
        else:
            print("{}")
    elif "draft" in request:
        record = request["draft"]
        try:
            results.accept(record, json.dumps(request["reply"]))
        except ValueError as error:
            print(json.dumps(dict(error=str(error), record=record)))
        else:
            print(json.dumps(record))
    else:
        print(json.dumps(validate(request)))
