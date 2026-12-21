"""Submit tool requests to the publication worker and inspect the saved GitHub records."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import NotRequired, TypedDict


class Permission(TypedDict):
    kind: str
    operation: str
    owner: str
    target: str
    push_target: str
    key: str
    branch: str
    base: str
    tested: str
    pr: str | None
    jira_site: str
    disclosure: str
    threads: NotRequired[dict[str, dict[str, str]]]


class GithubWorker(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.box = Path(temp.name) / "publisher"
        self.box.mkdir()
        self.draft = self.box.parent / "draft.json"
        self.code = (
            Path(__file__).resolve().parents[2] / "automation/agentworks/github_gate.py"
        ).read_text()
        self.p = Permission(
            kind="publisher",
            operation="draft",
            owner="dev",
            target="team/app",
            push_target="dev/app",
            key="ENG-42",
            branch="fix/pages",
            base="main",
            tested="a" * 40,
            pr=None,
            jira_site="https://jira.invalid",
            disclosure="Credit\n\n",
        )
        self.body = "Credit\n\nhttps://jira.invalid/browse/ENG-42"
        (self.box / "providers").write_text('["github-write"]')

    def tool(self, **args: str) -> dict[str, object]:
        from github_service import program

        (self.box / "assignment.json").write_text(json.dumps(dict(permission=self.p)))
        message = dict(
            method="tools/call", id=1, jsonrpc="2.0", params=dict(name="github", arguments=args)
        )
        output = subprocess.check_output(
            [sys.executable, "-I", "-c", program(self.code)],
            cwd=self.box,
            input=json.dumps(message) + "\n",
            text=True,
            env=dict(GH_TOKEN="openshell:resolve:env:v1_GH_TOKEN"),
        )
        return json.loads(output)

    def test_only_the_assigned_draft_can_be_created_and_retried(self) -> None:
        draft = dict(action="draft", title="Handle missing pages", body=self.body)
        for attempt in [
            dict(draft, base="unrelated"),
            dict(draft, body="no credit"),
            dict(action="merge"),
        ]:
            self.assertIn("error", self.tool(**attempt))
            self.assertFalse(self.draft.exists())
        result = self.tool(**draft)["result"]
        saved = json.loads(self.draft.read_bytes())
        self.assertTrue(saved["draft"])
        self.assertEqual("dev/app", saved["push_target"])
        self.assertEqual("main", saved["base"])
        self.assertEqual(result, self.tool(**draft)["result"])
        self.assertIn("error", self.tool(action="close"))

    def test_retry_cannot_post_a_second_reply_on_the_same_head(self) -> None:
        self.tool(action="draft", title="Handle missing pages", body=self.body)
        url = json.loads(self.draft.read_bytes())["pr"]
        self.p.update(
            kind="reply",
            operation="publish-fix",
            pr=url,
            threads={"thread1": dict(url=url + "#discussion_r1")},
        )
        reply = dict(
            action="reply", body="Credit\n\n" + self.p["tested"] + " fixed", thread="thread1"
        )
        self.assertIn("error", self.tool(**dict(reply, thread="thread2")))
        self.assertIn("error", self.tool(**dict(reply, body="Credit\n\nunrelated")))
        self.assertIn("result", self.tool(**reply))
        self.assertIn("result", self.tool(**reply))
        self.assertIn("error", self.tool(**dict(reply, body=reply["body"] + " again")))
        self.assertEqual({"thread1": reply["body"]}, json.loads(self.draft.read_bytes())["replies"])

    def test_top_level_correction_requires_a_distinct_reply_linking_each_finding(self) -> None:
        from github_service import program

        self.tool(action="draft", title="Handle missing pages", body=self.body)
        url = json.loads(self.draft.read_bytes())["pr"]
        first, second = url + "#issuecomment-51", url + "#pullrequestreview-52"
        self.p.update(
            kind="reply",
            operation="publish-fix",
            pr=url,
            threads={"comment51": dict(url=first), "review52": dict(url=second)},
        )
        body = self.p["disclosure"] + self.p["tested"] + " tested "
        self.assertIn("result", self.tool(action="reply", body=body + first, thread="comment51"))
        self.assertIn("result", self.tool(action="reply", body=body + second, thread="review52"))

        def verified(a: str, b: str) -> bool:
            proof = dict(
                head=self.p["tested"],
                replies=dict(
                    comment51=url + "#issuecomment-" + a, review52=url + "#issuecomment-" + b
                ),
            )
            return (
                subprocess.run(
                    [sys.executable, "-I", "-c", program(self.code), "verify"],
                    cwd=self.box,
                    input=json.dumps(proof),
                    text=True,
                    capture_output=True,
                    env=dict(GH_TOKEN="openshell:resolve:env:v1_GH_TOKEN"),
                ).returncode
                == 0
            )

        self.assertFalse(verified("1", "1"))
        self.assertFalse(verified("2", "1"))
        self.assertTrue(verified("1", "2"))
        saved = json.loads(self.draft.read_bytes())
        saved["comments"][1] = body + second + "0"
        self.draft.write_text(json.dumps(saved))
        self.assertFalse(verified("1", "2"))
