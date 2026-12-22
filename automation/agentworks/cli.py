"""Standalone developer entry point. Keep source checkouts untouched."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from . import controls, release, targets, watchers
from .contracts import is_object, is_rows, load_record
from .github import Repository, api
from .intake import Playground, Selection, identifier, matching_receipt, reservation, validation_id

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Callable, Mapping
    from typing import Never

    from .contracts import Config, JsonObject


def authorize() -> tuple[Repository, JsonObject]:
    repo = Repository(api("user")["login"])
    info = repo.verify()
    if any(not key["read_only"] for key in api(repo.root + "/keys", pages=True)):
        raise ValueError("Remove writable deploy keys")
    if api(repo.root + "/invitations", pages=True):
        raise ValueError("Resolve pending repository invitations")
    return repo, info


def setup(args: Namespace) -> None:
    from . import hosted

    return hosted.setup(args, authorize)


def capture(args: Namespace, *, directory: Path = Path()) -> Selection:
    if not set(args.plan) <= set(args.file):
        raise ValueError("Each --plan path must also be selected with --file")
    files: dict[str, str] = {}
    for path in sorted(set(args.file)):
        if not (directory / path).is_file():
            raise ValueError(f"Select a readable plan or supporting file: {path}")
        files[path] = base64.b64encode((directory / path).read_bytes()).decode()
    selection = Selection(
        files=files, plans=sorted(set(args.plan)), targets=sorted(set(args.target))
    )
    if any(v is not None for v in (args.playground_run, args.base, args.scenario)):
        selection["playground"] = Playground(
            run=args.playground_run, scenario=args.scenario, base=args.base
        )
    return selection


def submit(args: Namespace) -> None:
    selection = capture(args)
    run = identifier(selection)
    validation = args.operation == "validate"
    if validation:
        print(
            "Validation uploads only selected files to a private Actions report. No delivery.",
            file=sys.stderr,
        )
    repo: Repository | None = None
    original: str | None = None
    record: JsonObject | None = None
    if hasattr(args, "run"):
        repo, _ = authorize()
        original, data = read_run(repo, args)
        record = load_record(data)
        if "revision" not in record:
            raise ValueError("Wait for the accepted run")
        if record.get("delivery_enabled") is not True:
            raise ValueError("Inspect the saved run. Delivery approval is unverified.")
        if record.get("playground") != selection.get("playground"):
            raise ValueError("Preserve the Playground run, scenario and base on revision")
        if args.yes and not args.revision:
            raise ValueError("Include --revision SHA from the approved status record.")
        if args.revision is not None and args.revision != record["revision"]:
            raise ValueError("Revision changed. Inspect status and obtain fresh approval.")
    if not args.yes:
        summary: JsonObject = dict(
            files=list(selection["files"]),
            sha256={
                name: hashlib.sha256(base64.b64decode(data)).hexdigest()
                for name, data in selection["files"].items()
            },
            plans=selection["plans"],
            targets=selection["targets"],
            digest=run,
        )
        if "playground" in selection:
            summary["playground"] = selection["playground"]
        if record is not None:
            summary.update(replace_run=args.run, revision=record["revision"])
        print(json.dumps(summary, indent=2))
        purpose = "private validation" if validation else "Automated delivery"
        if input(f"Approve these files and targets for {purpose}? [y/N] ") != "y":
            raise ValueError("Submission cancelled")
    if repo is None:
        repo, _ = authorize()
    if validation:
        _, pin = release.verify_installation(repo, delivery=False)
        key = validation_id(selection, pin)
        request = dict(operation="validate", selection=selection, release=pin)
        path = f"requests/{key}.json"
        report = f"validations/{key}.json"
        queued = reservation(key, False)
        saved = saved_record(repo, path)
        record = saved_record(repo, report)
        if saved is None:
            if record is None:
                repo.create_once(report, json.dumps(queued).encode())
            elif record != queued:
                raise ValueError(
                    "Missing validation request. Inspect the saved report before retrying."
                )
            repo.create_once(path, json.dumps(request).encode())
        elif saved != request or not matching_receipt(record, key, pin, False):
            raise ValueError("Inspect the conflicting private validation request and report.")
        print(repo.link(key, collection="validations"))
        return
    if original is not None and record is not None:
        if run != record.get("digest", original):
            config, pin = release.verify_installation(repo, delivery=True)
            if record["release"] != pin:
                raise ValueError("Restore the original installation before revising")
            destinations = targets.approve(config, pin, run, selection)
            request = dict(
                operation="revise",
                destinations=destinations,
                run=original,
                revision=record["revision"],
                release=record["release"],
                selection=selection,
            )
            repo.put("requests/" + uuid.uuid4().hex + ".json", json.dumps(request).encode())
        print(repo.link(original))
        return

    def approve() -> tuple[str, Mapping[str, object]]:
        config, pin = release.verify_installation(repo, delivery=True)
        return pin, targets.approve(config, pin, run, selection)

    print(repo.link(automated(repo, selection, approve)))


class SubmissionRecords(Protocol):
    def read(self, path: str) -> tuple[bytes | None, str | None]: ...
    def create_once(self, path: str, content: bytes) -> None: ...


def matching_submission(
    request: JsonObject, record: JsonObject | None, selection: Selection, run: str
) -> bool:
    if record is None:
        return False
    original = record
    if record.get("snapshot"):
        snapshots = record.get("snapshots")
        if not is_rows(snapshots) or not snapshots or snapshots[0].get("run") != run:
            return False
        original = snapshots[0]
    destinations = request.get("destinations")
    return (
        original.get("digest", run) == run
        and original.get("destinations", destinations) == destinations
        and request.get("selection") == selection
        and request.get("operation") == "submit"
        and set(request) == {"operation", "selection", "release", "destinations"}
        and isinstance(request["release"], str)
        and bool(request["release"])
        and is_object(destinations)
        and destinations.keys() == set(selection["targets"])
        and all(is_object(d) and d.get("selection") == run for d in destinations.values())
        and matching_receipt(record, run, request["release"], True)
    )


def automated(
    repo: SubmissionRecords,
    selection: Selection,
    approve: Callable[[], tuple[str, Mapping[str, object]]],
    *,
    expected_destinations: Mapping[str, object] | None = None,
) -> str:
    """Only a new submission or an exact incomplete reservation needs fresh authority."""
    run = identifier(selection)
    path = f"requests/{run}.json"
    state = f"runs/{run}.json"
    queued = reservation(run, True)
    prior = saved_record(repo, path)
    record = saved_record(repo, state)
    if prior is not None:
        if not matching_submission(prior, record, selection, run) or (
            expected_destinations is not None and prior["destinations"] != expected_destinations
        ):
            raise ValueError("Conflicting private submission. Inspect the saved request and run.")
        return run
    if record is not None and record != queued:
        raise ValueError("Missing submission request. Inspect the saved run before retrying.")
    pin, destinations = approve()
    request = dict(operation="submit", selection=selection, release=pin, destinations=destinations)
    if record is None:
        repo.create_once(state, json.dumps(queued).encode())
    repo.create_once(path, json.dumps(request).encode())
    return run


def saved_record(repo: SubmissionRecords, path: str) -> JsonObject | None:
    from .openshell import unique

    raw, _ = repo.read(path)
    if raw is None:
        return None
    value = json.loads(raw, object_pairs_hook=unique)
    if not is_object(value):
        raise ValueError("Inspect the invalid private record.")
    return value


def read_run(repo: Repository, args: Namespace) -> tuple[str, bytes]:
    run = args.run.removeprefix(repo.link("")).removesuffix(".json")
    if not re.fullmatch("[0-9a-f]{64}", run):
        raise ValueError("Use a run ID or this factory's run link")
    data, _ = repo.read(f"runs/{run}.json")
    if not data:
        raise ValueError("Missing run receipt. Inspect the private request and Actions history.")
    return run, data


def status(args: Namespace) -> None:
    repo = Repository(api("user")["login"])
    repo.verify()
    key = args.run.removeprefix(repo.link("", collection="validations")).removesuffix(".json")
    if re.fullmatch("[a-f0-9]{64}", key):
        report, _ = repo.read(f"validations/{key}.json")
        if report:
            data = json.loads(report)
            data.pop("run", None)  # The worker protocol uses a common task identity.
            print(json.dumps(dict(link=repo.link(key, collection="validations"), **data), indent=2))
            return
    run, data = read_run(repo, args)
    receipt: JsonObject = dict(link=repo.link(run), **load_record(data))
    tree = api(repo.root + "/git/trees/" + repo.branch + "?recursive=1")
    if tree.get("truncated"):
        raise ValueError("Incomplete private revision history")
    conflicts = [
        load_record(repo.read(item["path"])[0])
        for item in tree["tree"]
        if re.fullmatch(rf"conflicts/{run}/[0-9a-f]{{40}}[.]json", item["path"])
    ]
    if conflicts:
        receipt["conflicts"] = conflicts
    print(json.dumps(receipt, indent=2))


def control_repository() -> Repository:
    from . import installation, jobs, readiness

    repo, _ = authorize()
    config: Config = json.loads(repo.read("factory.json")[0] or "{}")
    installation.validate_config(config)
    pin = repo.protected("AGENTWORKS_RELEASE_SHA256")
    jobs.app_review(repo, config, pin)
    installation.check_dispatch(repo)
    readiness.verify(repo, config, pin)
    return repo


def control(args: Namespace) -> None:
    repo = authorize()[0] if args.notification else control_repository()
    run, data = read_run(repo, args)
    if "revision" not in (record := load_record(data)):
        raise ValueError("Wait for the run to start")
    request = dict(
        operation=args.operation,
        run=run,
        revision=record["revision"],
        notification=args.notification,
    )
    if not args.notification:
        node, _, _ = controls.locate(record, args.issue)
        request.update(target=args.issue, execution=node.get("execution"))
        if args.operation == "resume" and node["status"] == "waiting":
            private = node.get("blocker", {}).get("discussion") == record["url"]
            if private != bool(args.answer and args.answer.strip()):
                raise ValueError(
                    "Use --answer for a private question only. Otherwise reply in the linked discussion."
                )
            request["answer"] = args.answer
    repo.put("requests/" + uuid.uuid4().hex + ".json", json.dumps(request).encode())
    print(repo.link(run))


def review_pr(args: Namespace) -> None:
    repo = control_repository()
    request = controls.review_request(repo, args.pr, args.full)
    if request:
        repo.put("requests/" + uuid.uuid4().hex + ".json", json.dumps(request).encode())
        print(repo.link(request["run"]))


def check_pr(args: Namespace) -> None:
    repo = control_repository()
    for _, record in watchers.watches(repo):
        if record["draft"]["pr"] == args.pr:
            request = dict(
                operation="check-pr",
                run=record["run"],
                pr=args.pr,
                revision=record["revision"],
                execution=record["execution"],
            )
            repo.put("requests/" + uuid.uuid4().hex + ".json", json.dumps(request).encode())
            print(repo.link(record["run"]))
            return
    raise ValueError("Use a watched PR URL from this factory")


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        if sys.argv[1:2] == ["setup"]:
            if "--json" in sys.argv:
                from . import hosted

                result = hosted.report()
                hosted.block(result, "arguments")
                print(json.dumps(result))
                self.exit(2)
            message = "Invalid setup arguments. Run agentworks setup --help."
        super().error(message)


def main() -> None:
    parser = Parser()
    commands = parser.add_subparsers(required=True)
    init = commands.add_parser("setup", allow_abbrev=False)
    init.set_defaults(handler=setup, gateway="agentworks", workspace="agentworks")
    init.add_argument("--test-mention", action="store_true")
    for option in ("gateway", "workspace", "github-user", "target", "registry", "jira-project"):
        init.add_argument("--" + option)
    init.add_argument("--json", action="store_true")
    init.add_argument("--plan", action="store_true")
    init.add_argument("--adopt")
    init.add_argument("--openshell-only", action="store_true")
    init.add_argument("--apps-reviewed", action="store_true")
    for name in ("validate", "submit", "revise"):
        send = commands.add_parser(name, allow_abbrev=False)
        send.set_defaults(handler=submit, operation=name)
        if name == "revise":
            send.add_argument("run")
            send.add_argument("--revision")
        for option in ("file", "plan", "target"):
            send.add_argument("--" + option, action="append", required=True)
        for option in ("playground-run", "scenario", "base"):
            send.add_argument("--" + option)
        send.add_argument("--yes", action="store_true")
    show = commands.add_parser("status")
    show.set_defaults(handler=status)
    show.add_argument("run")
    check = commands.add_parser("check-pr")
    check.set_defaults(handler=check_pr)
    check.add_argument("pr")
    retry = commands.add_parser("retry")
    retry.set_defaults(handler=control, operation="retry")
    retry.add_argument("run")
    operation = retry.add_mutually_exclusive_group()
    operation.add_argument("--notification")
    operation.add_argument("--issue")
    resume = commands.add_parser("resume")
    resume.set_defaults(handler=control, operation="resume", notification=None)
    resume.add_argument("run")
    resume.add_argument("--answer")
    resume.add_argument("--issue")
    review = commands.add_parser("review-pr")
    review.set_defaults(handler=review_pr)
    review.add_argument("pr")
    review.add_argument("--full", action="store_true")
    args = parser.parse_args()
    args.admin_secret = os.environ.pop("OPENSHELL_OIDC_CLIENT_SECRET", None)
    from . import providers

    args.provider_secrets = providers.secrets()
    args.worker_secret = os.environ.pop("AGENTWORKS_WORKER_CLIENT_SECRET", None)
    from . import hosted

    try:
        args.handler(args)
    except hosted.Blocked as exc:
        parser.exit(1, f"agentworks: {hosted.REMEDIES[exc.reason]}\n")
    except (EOFError, ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"agentworks: {exc}\n")
