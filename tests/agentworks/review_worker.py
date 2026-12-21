"""Scripted native worker responses in disposable Git clones."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pagination as bug
from bug_worker import HOME, JIRA, MODE, PRODUCT, check, commit, git, log

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


def review(task: JsonObject) -> JsonObject:
    stage = task["stage"]
    head = task["permission"]["tested"] if stage == "review-post" else git("rev-parse", "HEAD")
    if stage != "review-post":
        log(stage, execution=task["execution"], sandbox=Path.cwd().name, head=head)
    result = {k: task[k] for k in ("stage", "run", "revision", "execution")}
    draft = HOME / "draft.json"
    saved = json.loads(draft.read_bytes())
    if stage == "review":
        assert "$code-review" in task["goal"]
        assert bug.DRAFT in json.loads(JIRA.read_bytes())["links"]
        assert saved["head"] == head
        approved = Path(task["files"]["spec.md"]).read_text()
        evidence: JsonObject = dict(
            reviewed=head,
            base=git("rev-parse", "origin/main"),
            standards=["AGENTS.md"],
            scope=approved,
            issues=[bug.ISSUE],
            diff_verified=True,
            link_verified=True,
        )
        if MODE == "branch-rules":
            evidence["standards"].append("REVIEW.md")
        if MODE == "empty-diff":
            evidence["base"] = head
        if MODE == "wrong-scope":
            evidence["scope"] = "Read only the Jira summary."
        if MODE == "extra-issue":
            evidence["issues"].append("ENG-123")
        if MODE == "no-rules":
            evidence["standards"] = list[str]()
        if MODE == "invented-rules":
            evidence["standards"].append("docs/missing.md")
        return dict(result, outcome="launch", evidence=evidence)
    if stage in ("Spec", "Standards"):
        # Separate, concurrent read-only Codex invocations. Barrier in simulated service only.
        peer = "Spec" if stage == "Standards" else "Standards"
        (HOME / stage).touch()
        for _ in range(100):
            if (HOME / peer).exists():
                break
            time.sleep(0.02)
        assert (HOME / peer).exists()
        assignment = task["assignment"]
        assert not {"history", "implementation", "reports", "draft", "verification"} & task.keys()
        assert "Integer division" not in json.dumps(task)
        assert assignment["reviewed"] == head
        log("review-diff", files=git("diff", "--name-only", assignment["base"], head).splitlines())
        assert "Review the CLI" in (PRODUCT / "AGENTS.md").read_text()
        if MODE == "branch-rules":
            assert "REVIEW.md" in (PRODUCT / "AGENTS.md").read_text()
            assert "test_pages" in (PRODUCT / "REVIEW.md").read_text()
            log("guide", axis=stage, text=(PRODUCT / "REVIEW.md").read_text(), head=head)
        if stage == "Spec":
            assert assignment["scope"] == bug.SPEC and assignment["issues"] == [bug.ISSUE]
            assert Path(task["files"]["plan.md"]).read_text().startswith(bug.PLAN)
        else:
            assert "files" not in task
            assert "Feature Envy" in task["goal"] and "AGENTS.md" in assignment["standards"]
        findings = []
        if MODE in ("lost-review-push", "compatible", "resolved", "conflict"):
            if stage == "Spec":
                assert "count == 1" in (PRODUCT / "pages.py").read_text()
                findings = [
                    "For nonnegative item counts include the last partial page. 1 10 prints 0."
                ]
            else:
                findings = ["Consider renaming count to total."]
        if MODE == "ineffective" and stage == "Standards":
            assert "must fail" in (PRODUCT / "AGENTS.md").read_text()
            assert "expected, expected" in (PRODUCT / "test_pages.py").read_text()
            findings = [
                "AGENTS.md requires regression tests fail on recurrence. Assertion ignores output."
            ]
        evidence: JsonObject = dict(reviewed=head, findings=findings)
        if MODE == "stale-report" and stage == "Spec":
            evidence["reviewed"] = "f" * 40
    elif stage == "assess":
        assert set(task["review"]["reports"]) == {"Spec", "Standards"}
        if (
            (HOME / "interrupt-reassessment").exists()
            and "remote" in task["review"]
            and not task["recovery"]
        ):
            Path("evicted").touch()
            raise SystemExit(1)
        decisions = []
        if MODE in ("lost-review-push", "compatible", "resolved", "conflict"):
            assert "$tdd" in task["goal"]
            git("config", "user.name", "Developer")
            git("config", "user.email", "dev@example.invalid")
            if "remote" in task["review"]:
                git("fetch", str(HOME / "fork"), bug.BRANCH)
                head = git("rev-parse", "FETCH_HEAD")
                assert head == task["review"]["remote"]
                if git("branch", "--show-current"):
                    git("branch", "-m", "saved-fix")
                else:
                    git("remote", "add", "team-fork", f"https://github.com/{bug.FORK}.git")
                git("switch", "-qc", bug.BRANCH, head)
            else:
                git("switch", "-qc", bug.BRANCH)
                git("remote", "add", "team-fork", f"https://github.com/{bug.FORK}.git")
            if MODE == "conflict" and "remote" in task["review"]:
                key = "ENG-420" if (HOME / "wrong-discussion").exists() else bug.ISSUE
                return dict(
                    result,
                    outcome="wait",
                    evidence=dict(
                        reason="Conflicting requirements",
                        needed="Choose intended behavior",
                        affected=[bug.ISSUE],
                        discussion=f"https://jira.invalid/browse/{key}#comment-1",
                    ),
                )
            resolved = MODE == "resolved" and "remote" in task["review"]
            if not resolved:
                (PRODUCT / "test_pages.py").write_text(
                    bug.REGRESSION.replace("[(11", '[(1, "1"), (11')
                )
                assert check("review-test").returncode == 1
                (PRODUCT / "pages.py").write_text(bug.FIX)
                commit("fix: count a single item")
            assert check("review-test").returncode == 0
            decisions = [
                dict(
                    axis="Spec",
                    index=0,
                    finding="single item omitted",
                    action="resolved" if resolved else "fixed",
                    reason="Count every item. CLI regression passed.",
                    attempts=[dict(prediction="CLI 1 10 gives 1", result="passed")],
                ),
                dict(
                    axis="Standards",
                    index=0,
                    finding="name",
                    action="deferred",
                    reason="unrelated rename",
                ),
            ]
        if MODE == "ineffective":
            decisions = [
                dict(
                    axis="Standards",
                    index=0,
                    finding="Regression ignores output",
                    action="unresolved",
                    reason="Cannot reproduce on restored version, need help.",
                    attempts=[dict(prediction="Original fails", result="Still passed")],
                )
            ]
        evidence: JsonObject = dict(
            key=bug.ISSUE,
            reviewed=task["review"]["reviewed"],
            start=head,
            tested=git("rev-parse", "HEAD"),
            decisions=decisions,
            checks=task["draft"]["checks"],
        )
    else:
        assert stage == "review-post"
        body = task["review"]["body"]
        if task["permission"]["kind"] == "publisher":
            assert saved["head"] == head
            if "Count a single item" not in saved["body"]:
                saved["body"] += "\nCount a single item and check the CLI."
                draft.write_text(json.dumps(saved))
            return dict(result, outcome="complete", evidence=dict(head=head))
        assert task["permission"]["kind"] == "reply"
        if body not in saved.setdefault("comments", []):
            saved["comments"].append(body)
            log("comment")
            draft.write_text(json.dumps(saved))
            if MODE == "lost-comment":
                raise SystemExit(1)
        saved = json.loads(draft.read_bytes())
        number = 1 + saved["comments"].index(body)
        evidence: JsonObject = dict(
            comment=bug.DRAFT + f"#issuecomment-{number}",
            body=body,
            head=saved["head"],
            disclosure_verified=True,
            findings_verified=True,
            description_verified=True,
        )
    return dict(result, outcome="complete", evidence=evidence)
