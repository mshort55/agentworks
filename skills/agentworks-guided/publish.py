"""Bind a Guided publication to the exact change displayed in the session."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from functools import partial
from typing import Literal, NotRequired, TypedDict, TypeGuard

if __name__ == "__main__":
    # A normal invocation must leave the managed plugin inventory unchanged.
    sys.dont_write_bytecode = True

from destination import push_url

CREDIT = "Co-authored with agentworks AI agents"


class Issues(TypedDict):
    issue: str
    children: NotRequired[list[str]]


class Change(Issues):
    branch: str
    base: str
    remote: str
    source: str
    target: str
    title: str
    documentation: str
    start: str
    head: str
    checks: dict[str, int]
    body: str
    signing: bool


class Preview(TypedDict):
    change: Change
    push_url: str
    digest: str
    push_digest: str


class Push(TypedDict):
    pushed: str


class Draft(TypedDict):
    url: str
    head: str
    issue: str


def _children(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _checks(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def require(ok: object, message: str) -> None:
    if not ok:
        raise ValueError(message)


def command(*args: str, data: str | None = None) -> str:
    result = subprocess.run(args, input=data, text=True, capture_output=True)
    if result.returncode:
        # Git diagnostics and gh payloads can contain credentials or private data.
        raise ValueError(f"{args[0]} {args[1]} failed. Check access and reconcile before retrying.")
    return result.stdout.strip()


def valid_key(key: object) -> bool:
    return isinstance(key, str) and bool(re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9]\d*", key))


def issue_keys(change: Issues) -> list[str]:
    children = change.get("children", [])
    require(_children(children), "Confirm contributing children")
    keys = [change["issue"], *children]
    require(
        all(valid_key(key) for key in keys) and len(keys) == len(set(keys)),
        "Invalid Jira issue list",
    )
    return keys


def verify(change: Change) -> str:
    for field in (
        "branch",
        "base",
        "remote",
        "source",
        "target",
        "issue",
        "title",
        "documentation",
    ):
        require(change[field].strip(), f"Missing {field}")
    for repo in (change["source"], change["target"]):
        require(
            re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", repo)
            and repo.split("/")[1] not in (".", ".."),
            "Invalid repository",
        )
    for ref in (change["branch"], change["base"]):
        require(command("git", "check-ref-format", "--branch", ref) == ref, "Use a literal branch")
    require(
        re.fullmatch(r"[\w.-]+", change["remote"]) and not change["remote"].startswith("-"),
        "Invalid push remote",
    )
    url = push_url(partial(command, "git"), change["remote"], change["source"])
    require(
        (change["source"].lower(), change["branch"]) != (change["target"].lower(), change["base"]),
        "Refusing push to the PR base",
    )
    start, head = change["start"], change["head"]
    require(
        re.fullmatch(r"[a-f0-9]{40}", start)
        and command("git", "rev-parse", "HEAD") == head
        and start != head
        and command("git", "branch", "--show-current") == change["branch"]
        and not command("git", "status", "--porcelain"),
        "Check branch, clean tree and tested head",
    )
    command("git", "merge-base", "--is-ancestor", start, head)
    checks = change["checks"]
    require(
        _checks(checks)
        and checks
        and all(name.strip() and type(code) is int and code == 0 for name, code in checks.items()),
        "Required checks missing or failing",
    )
    issue = change["issue"]
    keys = issue_keys(change)
    body = change["body"]
    require(
        body.startswith(CREDIT + ".\n\n")
        and body.count(CREDIT) == 1
        and re.search(r"https://\S+/" + issue + r"\b", body),
        "Check PR disclosure and Jira link",
    )
    require(type(change["signing"]) is bool, "Confirm signing requirements")
    signing = command("git", "config", "--bool", "--default=false", "commit.gpgsign") == "true"
    for sha in command("git", "rev-list", f"{start}..{head}").splitlines():
        lines = command("git", "show", "-s", "--format=%B", sha).splitlines()
        committer = command("git", "show", "-s", "--format=%cn <%ce>", sha)
        references = [line for line in lines if line.startswith("Jira:")]
        require(
            len(references) == 1
            and references[0] in {f"Jira: {key}" for key in keys}
            and CREDIT in lines
            and f"Signed-off-by: {committer}" in lines,
            f"Invalid commit metadata at {sha}",
        )
        if change["signing"] or signing:
            command("git", "verify-commit", sha)
    return url


def publish(change: Change, action: Literal["draft", "push"], remote: str) -> Push | Draft:
    branch, sha = change["branch"], change["head"]
    source, target = change["source"], change["target"]
    ref = "refs/heads/" + branch

    def tip() -> str:
        return command("git", "ls-remote", "--refs", remote, ref)

    expected = f"{sha}\t{ref}"
    current = tip()
    require(current in ("", expected), "Remote branch already points elsewhere")
    endpoint = f"repos/{target}/pulls"
    qualified = source.split("/")[0] + ":" + branch
    matches: list[dict[str, object]] = []
    if action in ("push", "draft"):
        pages = json.loads(
            command(
                "gh",
                "api",
                endpoint,
                "--hostname",
                "github.com",
                "--method",
                "GET",
                "-f",
                f"head={qualified}",
                "-f",
                "state=all",
                "--paginate",
                "--slurp",
            )
        )
        require(pages and all(isinstance(page, list) for page in pages), "Incomplete PR history")
        matches = [pr for page in pages for pr in page]
        require(len(matches) <= 1, "Ambiguous draft history")
        require(not matches or current, "Existing PR branch missing. Reconcile before retrying.")
    if not current:
        command("git", "push", "--no-follow-tags", remote, f"{sha}:{ref}")
    require(tip() == expected, "Check remote head")
    if action == "push":
        return Push(pushed=sha)

    if matches:
        pr = matches[0]
    else:
        new = dict(
            head=qualified if source != target else branch,
            base=change["base"],
            title=change["title"],
            body=change["body"],
            draft=True,
        )
        if source != target:
            new["head_repo"] = source.split("/")[1]
        pr = json.loads(
            command(
                "gh",
                "api",
                endpoint,
                "--hostname",
                "github.com",
                "--input",
                "-",
                data=json.dumps(new),
            )
        )
    number = pr["number"]
    require(type(number) is int and number > 0, "Invalid draft number")
    saved = json.loads(command("gh", "api", f"{endpoint}/{number}", "--hostname", "github.com"))
    url = f"https://github.com/{target}/pull/{number}"
    require(
        saved["html_url"] == url
        and saved["draft"] is True
        and saved["state"] == "open"
        and saved["head"]["repo"]["full_name"] == source
        and saved["head"]["ref"] == branch
        and saved["head"]["sha"] == sha
        and saved["base"]["repo"]["full_name"] == target
        and saved["base"]["ref"] == change["base"]
        and saved["title"] == change["title"]
        and saved["body"] == change["body"],
        "Unverified draft. Stop before Jira linking or review.",
    )
    return Draft(url=url, head=sha, issue=change["issue"])


def main() -> Preview | Push | Draft:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["preview", "push", "draft"])
    parser.add_argument("approved_digest", nargs="?")
    args = parser.parse_args()
    change: Change = json.load(sys.stdin)
    remote = verify(change)

    def approval(action: str) -> str:
        return hashlib.sha256(
            json.dumps(dict(change=change, push_url=remote, action=action), sort_keys=True).encode()
        ).hexdigest()

    if args.action == "preview":
        return Preview(
            change=change, push_url=remote, digest=approval("draft"), push_digest=approval("push")
        )
    require(
        args.approved_digest == approval(args.action),
        "Changed or missing preview. Obtain fresh approval.",
    )
    return publish(change, args.action, remote)


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        sys.exit(str(error))
