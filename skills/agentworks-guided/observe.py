"""One GitHub observation in an active Guided session or an Automated worker."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict, cast, overload

if TYPE_CHECKING:
    from resume import Context


class Signal(TypedDict):
    id: str
    name: str
    state: str
    url: str | None
    description: str
    at: float
    start: NotRequired[float]
    app: str | None
    required: bool


class Status(TypedDict):
    id: str
    context: str
    state: str
    targetUrl: str | None
    description: str | None
    createdAt: str
    creator: dict[str, str] | None
    isRequired: bool


class CheckRun(TypedDict):
    id: str
    name: str
    conclusion: str | None
    status: str
    detailsUrl: str | None
    title: str | None
    summary: str | None
    startedAt: str | None
    completedAt: str | None
    checkSuite: dict[str, dict[str, str] | None]
    isRequired: bool


class PageInfo(TypedDict):
    hasNextPage: bool
    endCursor: str | None


class Page[T](TypedDict):
    nodes: list[T]
    pageInfo: PageInfo


class Commit(TypedDict):
    oid: str
    statusCheckRollup: dict[str, Page[CheckRun | Status]] | None


class Node(TypedDict):
    commits: dict[str, list[dict[str, Commit]]]
    headRefOid: str
    isInMergeQueue: bool
    autoMergeRequest: object


class Thread(TypedDict):
    isResolved: bool
    comments: dict[str, list[dict[str, int]]]


class Comment(TypedDict):
    id: int
    user: dict[str, str]
    body: str
    html_url: str
    updated_at: str
    commit_id: str
    submitted_at: str | None


class Ref(TypedDict):
    sha: str
    ref: str
    repo: dict[str, str]


class PullRequest(TypedDict):
    state: str
    html_url: str
    head: Ref
    base: Ref
    node_id: str
    auto_merge: object
    draft: bool


class Draft(TypedDict):
    pr: str
    destination: str
    branch: str
    push_target: str
    base: str


class Record(TypedDict):
    draft: Draft
    github: str


type Feedback = dict[str, dict[str, str]]


ROLLUP = """
query Checks($id: ID!, $cursor: String) {
  node(id:$id) {
    ... on PullRequest {
      headRefOid isInMergeQueue autoMergeRequest { enabledAt }
      commits(last:1) { nodes { commit { oid statusCheckRollup {
        contexts(first:100, after:$cursor) {
          pageInfo { hasNextPage endCursor }
          nodes {
            ... on CheckRun {
              id name detailsUrl startedAt completedAt status conclusion title summary
              checkSuite { app { slug } } isRequired(pullRequestId:$id)
            }
            ... on StatusContext {
              id context description targetUrl state createdAt creator { login }
              isRequired(pullRequestId:$id)
            }
          }
        }
      } } } }
    }
  }
}"""
PROMOTE = """
mutation Promote($id: ID!) {
  markPullRequestReadyForReview(input:{pullRequestId:$id}) { pullRequest { isDraft } }
}"""


def seconds(value: str | None) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else 0


def normalize(node: Status | CheckRun) -> Signal:
    if "context" in node:
        return Signal(
            id=node["id"],
            name=node["context"],
            state=node["state"],
            url=node["targetUrl"],
            description=node["description"] or "",
            at=seconds(node["createdAt"]),
            app=(node.get("creator") or {}).get("login"),
            required=node["isRequired"],
        )
    return Signal(
        id=node["id"],
        name=node["name"],
        state=node["conclusion"] or node["status"],
        url=node["detailsUrl"],
        description=node["title"] or node["summary"] or "",
        at=seconds(node["completedAt"] or node["startedAt"]),
        start=seconds(node["startedAt"]),
        app=(node["checkSuite"]["app"] or {}).get("slug"),
        required=node["isRequired"],
    )


class Source:
    def __init__(self, command: list[str], record: Record) -> None:
        self.command = command
        self.draft = record["draft"]
        self.number = self.draft["pr"].split("/")[-1]
        self.root = "repos/" + self.draft["destination"]
        self.owner = record["github"]
        if cast(dict[str, str], self.api("user"))["login"] != self.owner:
            raise ValueError("Unverified GitHub account")

    @overload
    def api(self, path: str, body: object = None, *, pages: Literal[True]) -> list[Comment]: ...
    @overload
    def api(self, path: str, body: object = None, *, pages: Literal[False] = False) -> object: ...
    def api(self, path: str, body: object = None, *, pages: bool = False) -> object:
        command = self.command + ["gh", "api", path]
        if body is not None:
            command += ["--input", "-"]
        if pages:
            command += ["--paginate", "--slurp"]
        data = subprocess.check_output(
            command,
            input=json.dumps(body) if body is not None else "",
            text=True,
            stderr=subprocess.PIPE,
        )
        result = json.loads(data) if data else None
        if pages:
            return [item for page in cast(list[list[Comment]], result) for item in page]
        return result

    def read(self, head: str) -> PullRequest:
        pr = cast(PullRequest, self.api(self.root + "/pulls/" + self.number))
        if (
            pr["state"] != "open"
            or pr["html_url"] != self.draft["pr"]
            or pr["head"]["ref"] != self.draft["branch"]
            or pr["head"]["sha"] != head
            or pr["head"]["repo"]["full_name"] != self.draft["push_target"]
            or pr["base"]["repo"]["full_name"] != self.draft["destination"]
            or pr["base"]["ref"] != self.draft["base"]
        ):
            raise ValueError("Verify the open PR, destinations and tested head")
        return pr

    def inspect(self, head: str) -> tuple[PullRequest, bool, list[Signal], Signal | None]:
        pr = self.read(head)
        checks: list[Signal] = []
        rabbit: list[Signal] = []
        cursor = None
        while True:
            node = cast(
                dict[str, dict[str, Node]],
                self.api(
                    "graphql", dict(query=ROLLUP, variables=dict(id=pr["node_id"], cursor=cursor))
                ),
            )["data"]["node"]
            (edge,) = node["commits"]["nodes"]
            commit = edge["commit"]
            if node["headRefOid"] != head or commit["oid"] != head:
                raise ValueError("PR moved during observation")
            if not commit["statusCheckRollup"]:
                break
            contexts = commit["statusCheckRollup"]["contexts"]
            for item in contexts["nodes"]:
                entry = normalize(item)
                if (
                    entry["app"] in ("coderabbitai", "coderabbitai[bot]")
                    and entry["name"].lower() == "coderabbit"
                ):
                    rabbit.append(entry)
                elif entry["required"]:
                    checks.append(entry)
            if not contexts["pageInfo"]["hasNextPage"]:
                break
            cursor = contexts["pageInfo"]["endCursor"]
        manual = not (node["isInMergeQueue"] or node["autoMergeRequest"] or pr["auto_merge"])
        # A superseded run can finish after its replacement has started.
        signal = max(
            rabbit, key=lambda r: (r.get("start") or r["at"], r["state"] != "SUCCESS"), default=None
        )
        return pr, manual, checks, signal

    def comments(self) -> list[Comment]:
        return self.api(self.root + "/issues/" + self.number + "/comments", pages=True)

    def feedback(self, pr: PullRequest, since: float) -> Feedback:
        """Keep hashes and links in Actions. Product text stays on the source side."""
        from hashlib import sha256

        query = """query Threads($id:ID!, $cursor:String) {
          node(id:$id) { ... on PullRequest {
            reviewThreads(first:100,after:$cursor) {
              pageInfo { endCursor hasNextPage }
              nodes { id isResolved comments(first:1) { nodes { databaseId } } }
            }
          } }
        }"""
        prefix = self.root + "/pulls/" + self.number
        feedback: Feedback = {}

        def collect(item: Comment, category: str) -> None:
            if item["user"]["login"] != "coderabbitai[bot]" or not item["body"].strip():
                return
            digest = sha256(" ".join(item["body"].split()).encode()).hexdigest()
            feedback[category + str(item["id"])] = dict(url=item["html_url"], digest=digest)

        for item in self.api(prefix + "/reviews", pages=True):
            if item["commit_id"] == pr["head"]["sha"] and seconds(item.get("submitted_at")) >= int(
                since
            ):
                collect(item, "review")
        for item in self.comments():
            if item["user"]["login"] == "coderabbitai[bot]" and seconds(item["updated_at"]) >= int(
                since
            ):
                collect(item, "comment")
        comments = {row["id"]: row for row in self.api(prefix + "/comments", pages=True)}
        cursor = None
        while True:
            result = self.api(
                "graphql", dict(query=query, variables=dict(id=pr["node_id"], cursor=cursor))
            )
            threads = cast(dict[str, dict[str, dict[str, Page[Thread]]]], result)["data"]["node"][
                "reviewThreads"
            ]
            for thread in threads["nodes"]:
                if not thread["isResolved"]:
                    (first,) = thread["comments"]["nodes"]
                    collect(comments[first["databaseId"]], "thread")
            if not threads["pageInfo"]["hasNextPage"]:
                break
            cursor = threads["pageInfo"]["endCursor"]
        # A summary commonly repeats an inline finding. Prefer its open thread
        # and keep separate threads even when the wording is identical.
        seen = {item["digest"] for key, item in feedback.items() if key.startswith("thread")}
        for key, value in list(feedback.items()):
            if not key.startswith("thread"):
                if value["digest"] in seen:
                    del feedback[key]
                seen.add(value["digest"])
        return feedback


def guided(url: str, context: Context) -> Mapping[str, object]:
    from resume import inspect

    result = inspect(url, context)
    if result["next"] != "checks":
        return result
    draft = Draft(
        pr=url,
        destination=context["target"],
        branch=context["branch"],
        push_target=context["source"],
        base=context["base"],
    )
    login = json.loads(subprocess.check_output(["gh", "api", "user", "--hostname", "github.com"]))[
        "login"
    ]
    source = Source([], Record(draft=draft, github=login))
    pr, manual, checks, signal = source.inspect(result["head"])
    evidence: dict[str, object] = dict(result)
    evidence.update(draft=pr["draft"], manual=manual, required=checks, signal=signal)
    if not pr["draft"] and signal:
        evidence["feedback"] = source.feedback(pr, 0)
    return evidence


if __name__ == "__main__":
    print(json.dumps(guided(sys.argv[1], json.load(sys.stdin))))
