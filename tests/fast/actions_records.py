"""Exercise the installed package in an isolated interpreter with a synthetic receipt."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path.cwd()))
from agentworks import actions, gateway, intake, results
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


if __name__ == "__main__":
    request = json.load(sys.stdin)
    if "draft" in request:
        record = request["draft"]
        try:
            results.accept(record, json.dumps(request["reply"]))
        except ValueError as error:
            print(json.dumps(dict(error=str(error), record=record)))
        else:
            print(json.dumps(record))
    else:
        print(json.dumps(validate(request)))
