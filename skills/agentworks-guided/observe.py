"""One GitHub observation in an active Guided session or an Automated worker."""

import json
import subprocess
import sys
from datetime import datetime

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


def seconds(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else 0


def normalize(node):
    if "context" in node:
        return dict(
            id=node["id"],
            name=node["context"],
            state=node["state"],
            url=node["targetUrl"],
            description=node["description"] or "",
            at=seconds(node["createdAt"]),
            app=(node.get("creator") or {}).get("login"),
            required=node["isRequired"],
        )
    return dict(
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
    def __init__(self, command, record):
        self.command = command
        self.draft = record["draft"]
        self.number = self.draft["pr"].split("/")[-1]
        self.root = "repos/" + self.draft["destination"]
        self.owner = record["github"]
        if self.api("user")["login"] != self.owner:
            raise ValueError("Unverified GitHub account")

    def api(self, path, body=None, *, pages=False):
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
        return [item for page in result for item in page] if pages else result

    def read(self, head):
        pr = self.api(self.root + "/pulls/" + self.number)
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

    def inspect(self, head):
        pr = self.read(head)
        checks, rabbit = [], []
        cursor = None
        while True:
            node = self.api(
                "graphql", dict(query=ROLLUP, variables=dict(id=pr["node_id"], cursor=cursor))
            )["data"]["node"]
            (commit,) = node["commits"]["nodes"]
            commit = commit["commit"]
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

    def comments(self):
        return self.api(self.root + "/issues/" + self.number + "/comments", pages=True)

    def feedback(self, pr, since):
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
        feedback = {}

        def collect(item, category):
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
            threads = result["data"]["node"]["reviewThreads"]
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
        for key, item in list(feedback.items()):
            if not key.startswith("thread"):
                if item["digest"] in seen:
                    del feedback[key]
                seen.add(item["digest"])
        return feedback


def guided(url, context):
    from resume import inspect

    result = inspect(url, context)
    if result["next"] != "checks":
        return result
    draft = dict(
        pr=url,
        destination=context["target"],
        branch=context["branch"],
        push_target=context["source"],
        base=context["base"],
    )
    login = json.loads(subprocess.check_output(["gh", "api", "user", "--hostname", "github.com"]))[
        "login"
    ]
    source = Source([], dict(draft=draft, github=login))
    pr, manual, checks, signal = source.inspect(result["head"])
    result.update(draft=pr["draft"], manual=manual, required=checks, signal=signal)
    if not pr["draft"] and signal:
        result["feedback"] = source.feedback(pr, 0)
    return result


if __name__ == "__main__":
    print(json.dumps(guided(sys.argv[1], json.load(sys.stdin))))
