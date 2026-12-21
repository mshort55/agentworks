"""Read current Guided PR evidence. This helper cannot authorize a write."""

import json
import re
import sys
from hashlib import sha256
from pathlib import Path
from typing import NotRequired, TypedDict, TypeGuard, cast

if __name__ == "__main__":
    # A normal invocation must leave the managed plugin inventory unchanged.
    sys.dont_write_bytecode = True

from publish import CREDIT, Issues, command, issue_keys, require


class Context(Issues):
    target: str
    source: str
    base: str
    branch: str
    approved: dict[str, str]
    reports: NotRequired[object]
    clarifications: NotRequired[list[object]]


class Resume(TypedDict):
    next: str
    head: str
    scope: NotRequired[str]
    comment: NotRequired[str]
    batches: NotRequired[list[str]]


class Comment(TypedDict):
    user: dict[str, str]
    body: str
    html_url: str


class Ref(TypedDict):
    ref: str
    repo: dict[str, str]
    sha: str


class PullRequest(TypedDict):
    body: str
    head: Ref
    base: Ref
    html_url: str
    draft: bool
    state: str


def _mapping(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def matching_reports(reports: object, head: str, scope: str) -> bool:
    if not _mapping(reports) or set(reports) != {"Spec", "Standards"}:
        return False
    if not all(isinstance(report, dict) for report in reports.values()):
        return False
    reviews = cast(dict[str, dict[str, object]], reports)
    pair = reviews["Spec"].get("pair")
    if not isinstance(pair, str) or not pair.strip():
        return False
    for report in reviews.values():
        findings = report.get("findings")
        if (
            report.get("pair") != pair
            or report.get("scope") != scope
            or report.get("reviewed") != head
            or not _list(findings)
            or not all(isinstance(f, str) and f.strip() for f in findings)
        ):
            return False
    return True


def inspect(url: str, context: Context) -> Resume:
    target = context["target"]
    require(
        re.fullmatch(r"[\w-]+/[\w.-]+", target, re.ASCII)
        and target.split("/")[1] not in (".", "..")
        and re.fullmatch(re.escape(f"https://github.com/{target}/pull/") + r"[1-9]\d*", url),
        "Confirm the PR URL and target",
    )
    number = url.rsplit("/", 1)[1]

    def get(path: str, *args: str) -> object:
        return json.loads(command("gh", "api", path, "--hostname", "github.com", *args))

    pr = cast(PullRequest, get(f"repos/{target}/pulls/{number}"))
    prefix = CREDIT + ".\n\n"
    require(
        pr["body"].startswith(prefix) and pr["body"].count(CREDIT) == 1,
        "Confirm the PR disclosure before resuming",
    )
    head = pr["head"]["sha"]
    require(
        pr["state"] == "open"
        and pr["html_url"] == url
        and pr["base"]["repo"]["full_name"] == target
        and pr["base"]["ref"] == context["base"]
        and pr["head"]["repo"]["full_name"] == context["source"]
        and pr["head"]["ref"] == context["branch"]
        and re.fullmatch("[0-9a-f]{40}", head)
        and re.search(r"https://\S+/" + re.escape(context["issue"]) + r"\b", pr["body"]),
        "Clarify the open PR, issue and destinations",
    )
    account = cast(dict[str, str], get("user"))["login"]
    pages = cast(
        list[list[Comment]],
        get(f"repos/{target}/issues/{number}/comments", "--paginate", "--slurp"),
    )
    comments = [
        c
        for page in pages
        for c in page
        if c["user"]["login"] == account
        and c["body"].startswith(prefix)
        and c["body"].count(CREDIT) == 1
        and re.match(
            r"(?:[a-f0-9]{40} — Both reviewers found no issues\.$|"
            r"Reviewed [a-f0-9]{40}\. Tested [a-f0-9]{40}\.)",
            c["body"][len(prefix) :],
        )
    ]
    require(len(comments) <= 1, "Check previous review outcomes")
    if comments:
        comment = comments[0]
        body = comment["body"][len(prefix) :]
        outcome = re.match(r"Reviewed ([a-f0-9]{40})\. Tested ([a-f0-9]{40})\.", body)
        if outcome:
            require(body[outcome.end() :].strip(), "Confirm the missing review details")
            reviewed, tested = outcome.groups()
        else:
            reviewed = tested = body[:40]
        history = cast(
            list[list[dict[str, str]]],
            get(f"repos/{target}/pulls/{number}/commits", "--paginate", "--slurp"),
        )
        commits = [entry["sha"] for page in history for entry in page]
        require(
            reviewed in commits
            and tested in commits
            and commits.index(reviewed) <= commits.index(tested)
            and head in commits,
            "Confirm review commits against this PR",
        )
        replies = cast(
            list[list[Comment]],
            get(f"repos/{target}/pulls/{number}/comments", "--paginate", "--slurp"),
        )
        batches: dict[int, str] = {}
        for page in pages + replies:
            for row in page:
                if row["user"]["login"] != account or not row["body"].startswith(prefix):
                    continue
                text = row["body"][len(prefix) :]
                if text.startswith("CodeRabbit batch "):
                    match = re.match(r"CodeRabbit batch ([1-3]) tested ([a-f0-9]{40})\b", text)
                    require(
                        match
                        and match[2] in commits
                        and batches.setdefault(int(match[1]), match[2]) == match[2],
                        "Confirm previously pushed CodeRabbit fixes",
                    )
        require(
            sorted(batches) == list(range(1, len(batches) + 1))
            and len(set(batches.values())) == len(batches),
            "Confirm CodeRabbit batch count",
        )
        return Resume(
            next="checks",
            head=head,
            comment=comments[0]["html_url"],
            batches=[batches[i] for i in sorted(batches)],
        )
    require(pr["draft"] is True and context["approved"], "Confirm draft and approved inputs")
    for path, digest in context["approved"].items():
        require(
            sha256(Path(path).read_bytes()).hexdigest() == digest, "Locate the approved revision"
        )
    keys = issue_keys(context)
    scope = sha256(
        json.dumps(
            [
                url,
                keys if len(keys) > 1 else keys[0],
                context["approved"],
                context.get("clarifications", []),
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    complete = matching_reports(context.get("reports"), head, scope)
    return Resume(next="assess" if complete else "pair", head=head, scope=scope)


if __name__ == "__main__":
    try:
        print(json.dumps(inspect(sys.argv[1], json.load(sys.stdin))))
    except (ValueError, KeyError, TypeError, OSError, AttributeError, IndexError) as error:
        print(json.dumps(dict(next="clarify", reason=str(error))))
