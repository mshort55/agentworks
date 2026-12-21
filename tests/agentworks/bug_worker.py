"""Controlled service responses for a single Bug. Never contact a live account."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pagination as bug
from skill_inputs import role

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


HOME = Path.home()
PRODUCT = Path("product")
JIRA = HOME / "jira.json"
MODE = (HOME / "mode").read_text()
DISCLOSURE = "Co-authored with agentworks AI agents.\n\n"


def log(operation: str, **info: object) -> None:
    with (HOME / "events.jsonl").open("a") as events:
        print(json.dumps(dict(operation=operation, **info)), file=events)


class Wait(Exception):
    pass


def jira(task: JsonObject) -> JsonObject:
    assert ("$" + role("issues")) in task["goal"]
    assert task["permission"]["project"] == "ENG"
    fields = dict(
        key=bug.ISSUE,
        project="ENG",
        type="Bug",
        priority="Normal",
        visibility="90001",
        activity="Quality",
        points=1,
        assignee="developer",
        links=[],
        parent=None,
        description=bug.REPORT,
    )
    if "reference" in task:
        reference = task["reference"]
        if task["recovery"]:
            assert "NEVER create" in task["goal"]
            log("search", reference=reference)
            if (HOME / "truncate-search").exists():
                log("truncated", page=1, endpoint="search")
                raise SystemExit(1)
            if MODE == "twice":
                raise SystemExit(1)
            matches = [
                json.loads(JIRA.read_bytes()),
                dict(fields, key="ENG-43", description=bug.REPORT + "other-reference"),
            ]
            if MODE == "ambiguous":
                matches.append(dict(matches[0], key="ENG-44"))
            if MODE == "empty":
                matches = []
            if MODE == "paged":
                matches.reverse()
            keys = [f["key"] for f in matches if reference in f["description"]]
            log("search-result", candidates=[f["key"] for f in matches], matching=keys)
            if len(keys) != 1:
                raise Wait("Uncertain Jira identity")
        else:
            log("duplicates")
            if MODE == "duplicate" and not task.get("clarifications"):
                raise Wait(
                    "Likely duplicate https://jira.invalid/browse/ENG-42. Same expected count. "
                    "Recommend reuse ENG-42 or create separately."
                )
            fields.update(description=DISCLOSURE + bug.REPORT + reference)
            log("create", **fields)
            if MODE == "reassigned":
                fields["assignee"] = "teammate"
            if MODE == "repair":
                del fields["activity"]
            if MODE == "visibility":
                fields["visibility"] = "unknown"
            JIRA.write_text(json.dumps(fields))
            if MODE in ("lost-create", "empty", "ambiguous", "twice", "paged"):
                raise SystemExit(1)
    log("read", key=bug.ISSUE)
    fields = json.loads(JIRA.read_bytes())
    if fields["visibility"] != "90001":
        raise Wait("Verify visibility")
    if "activity" not in fields:
        from role_service import requests

        args = dict(issue_key=fields["key"], activity_type="Quality")
        calls = [
            ("update_issue", dict(args, priority="High")),
            ("update_issue", args),
            ("update_issue", dict(args, activity_type="Other")),
            ("get_issue", dict(issue_key=fields["key"])),
        ]
        extra, repaired, overwrite, read = requests(task, calls)
        assert "error" in extra and "result" in repaired and "error" in overwrite
        assert (
            json.loads(read["result"]["content"][0]["text"])["activity_type"]
            == args["activity_type"]
        )
        log("read", key=fields["key"])
        fields = json.loads(JIRA.read_bytes())
    description = fields.pop("description")
    fields.update(fields_verified=True, activity_reason="Routine defect")
    if "reference" in task:
        fields.update(
            reference=task["reference"],
            grade="A",
            grades=["A"],
            duplicates_checked=True,
            disclosure_verified=description.startswith(DISCLOSURE),
        )
        if MODE == "wrong-readback":
            fields["priority"] = "High"
        if MODE == "foreign-owner":
            fields["assignee"] = "teammate"
        if MODE == "wrong-grade":
            fields["grades"] = ["C"]
        if MODE == "reassigned":
            fields.update(
                reassignment_verified=True,
                reassignment="Jira history confirms transfer after creation by developer.",
            )
    return fields


def complete(task: JsonObject) -> JsonObject:
    if task["stage"] in ("review", "Spec", "Standards", "assess", "review-post"):
        from review_worker import review

        return review(task)
    if task["stage"] != "draft":
        log(task["stage"], execution=task["execution"])
    result = {k: task[k] for k in ("stage", "run", "revision", "execution")}
    if task["stage"] == "retest":
        head = git("rev-parse", "HEAD")
        assert check("retested").returncode == 0
        return dict(
            result,
            outcome="complete",
            evidence=dict(key=bug.ISSUE, start=head, tested=head, checks={TEST: "passed"}),
        )
    if task["stage"] == "answer":
        current = json.loads((HOME / "draft.json").read_bytes())
        return dict(
            result,
            outcome="complete",
            evidence=dict(
                answer="Please retry",
                discussion=task["blocker"]["discussion"],
                verified=True,
                head=current["head"],
            ),
        )
    if task["stage"] in ("batch", "ci", "publish-fix"):
        from fix_worker import fix

        return dict(result, outcome="complete", evidence=fix(task))
    if task["stage"] == "handoff":
        issue = json.loads(JIRA.read_bytes())
        assert issue["links"] == [bug.DRAFT]
        checks = task["checks"]
        assert checks["ci"] == "passed" and checks["signal"]["description"] == "Review completed"
        assert (
            checks["head"] == task["github_evidence"]["head"]
            and task["github_evidence"]["pr"] == bug.DRAFT
        )
        if checks["body"] not in issue.setdefault("comments", []):
            issue["comments"].append(checks["body"])
            log("jira-handoff", body=checks["body"])
            JIRA.write_text(json.dumps(issue))
            if (HOME / "lose-handoff").exists():
                raise SystemExit(1)
        warning = {}
        if (HOME / "no-review").exists():
            if (HOME / "closed-status").exists():
                issue["status"] = "Closed"
            warning = dict(warning=bug.ISSUE + " has no Review transition")
        else:
            issue["status"] = "Review"
        JIRA.write_text(json.dumps(issue))
        return dict(
            result,
            outcome="complete",
            evidence=dict(
                key=bug.ISSUE,
                pr=bug.DRAFT,
                comment="https://jira.invalid/browse/ENG-42#comment-7",
                body=issue["comments"][-1],
                status=issue["status"],
                tested=checks["head"],
                verified=True,
                no_blockers=True,
                **warning,
            ),
        )
    if task["stage"] == "draft" and MODE == "denied":
        info = dict(reason="Push denied to dev/app as dev", affected=[bug.TARGET], needed="Retry")
        return dict(result, outcome="denied", evidence=info)
    try:
        worker = {"jira": jira, "implement": implement, "verify": verify, "draft": draft}
        evidence = worker[task["stage"]](task)
        if task["stage"] == "implement" and MODE == "patch":
            evidence["patch"] = (PRODUCT / "pages.py").read_text()
        if task["stage"] == "implement" and MODE == "changed-fork":
            evidence["push_target"] = "dev/different"
        if task["stage"] == "implement" and MODE == "changed-base":
            evidence["base"] = "release-2"
        if task["stage"] == "verify" and MODE == "private":
            evidence["documentation"] = json.dumps(
                dict(
                    error={
                        "credential": "CREDENTIAL_F57",
                        "detail": (PRODUCT / "private.py").read_text(),
                    }
                )
            )
        if task["stage"] == "verify" and MODE == "failure-patch":
            evidence["failures"] = [dict(head=evidence["start"], check=TEST, patch=bug.FIX)]
    except Wait as exc:
        info = dict(reason=str(exc), affected=[bug.TARGET], needed="Answer with Resume")
        if MODE == "duplicate":
            info["candidate"] = bug.ISSUE
        if MODE == "visibility":
            info["key"] = bug.ISSUE
        return dict(result, outcome="wait", evidence=info)
    return dict(result, outcome="complete", evidence=evidence)


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=PRODUCT, text=True).strip()


TEST = "python3 -m unittest test_pages.Pagination.test_page_count"


def commit(subject: str) -> None:
    git("add", ".")
    git(
        "commit",
        "-s",
        "-m",
        subject,
        "-m",
        "Include the final page.\nJira: ENG-42\nCo-authored with agentworks AI agents",
    )


def check(kind: str) -> subprocess.CompletedProcess[str]:
    p = subprocess.run(TEST.split(), cwd=PRODUCT, capture_output=True, text=True)
    log(kind, head=git("rev-parse", "HEAD"), exit=p.returncode)
    return p


def implement(task: JsonObject) -> JsonObject:
    assert "$tdd" in task["goal"] and "$diagnosing-bugs" in task["goal"]
    issue = json.loads(JIRA.read_bytes())
    assert issue["status"] == "In Progress"
    git("config", "user.name", "Developer")
    git("config", "user.email", "dev@example.invalid")
    git("switch", "-qc", bug.BRANCH)
    start = git("rev-parse", "HEAD")
    git("remote", "add", "team-fork", f"https://github.com/{bug.FORK}.git")
    if MODE == "changed-remote":
        git("remote", "set-url", "--push", "team-fork", "https://github.com/dev/different.git")
    if task.get("reason"):
        previous = (PRODUCT / "test_pages.py").read_text()
        (PRODUCT / "test_pages.py").write_text(previous.replace("[(11", '[(1, "1"), (11'))
        commit("test: cover a one-item page")
        assert check("regression").returncode == 0
        return dict(
            key=issue["key"],
            start=start,
            tested=git("rev-parse", "HEAD"),
            branch=bug.BRANCH,
            base="main",
            destination=bug.TARGET,
            push_remote="team-fork",
            push_target=bug.FORK,
            cause="Integer division discarded the remainder",
            correction="Round up partial pages",
            before="1",
            after="2",
            regression=TEST,
            checks={TEST: "passed"},
            status="In Progress",
        )

    def run() -> str:
        actual = subprocess.check_output(
            ["python3", "pages.py", "11", "10"], cwd=PRODUCT, text=True
        ).strip()
        log("scenario", actual=actual)
        return actual

    before = run()
    (PRODUCT / "test_pages.py").write_text(bug.REGRESSION)
    failed = check("regression")
    assert failed.returncode == 1 and "'2' != '1'" in failed.stderr
    (PRODUCT / "pages.py").write_text(bug.FIX)
    if MODE in ("lost-review-push", "compatible", "resolved", "conflict"):
        (PRODUCT / "pages.py").write_text(bug.FIX.replace("print(", "print(0 if count == 1 else "))
    if MODE == "ineffective":
        with (PRODUCT / "AGENTS.md").open("a") as rules:
            rules.write("Regression tests must fail when the bug returns.\n")
        (PRODUCT / "test_pages.py").write_text(bug.REGRESSION.replace("output.strip()", "expected"))
    after = run()
    commit("fix: include the last partial page")
    assert check("regression").returncode == 0
    return dict(
        key=issue["key"],
        start=start,
        tested=git("rev-parse", "HEAD"),
        branch=bug.BRANCH,
        base="main",
        destination=bug.TARGET,
        push_remote="team-fork",
        push_target=bug.FORK,
        cause="Integer division discarded the remainder",
        correction="Round up partial pages",
        before=before,
        after=after,
        regression=TEST,
        checks={TEST: "passed"},
        status="In Progress",
    )


def final_check() -> subprocess.CompletedProcess[str]:
    if MODE != "final-failure":
        return check("final")

    # Extend the selected test on both heads without committing the extra assertion.
    test = PRODUCT / "test_pages.py"
    original = test.read_text()
    method = "def test_page_count(self):"
    try:
        test.write_text(
            original.replace(
                method,
                f"{method}\n"
                "        from pathlib import Path\n"
                "        self.assertIn('partial page', Path('pages.py').read_text())",
            )
        )
        return check("final")
    finally:
        test.write_text(original)


def verify(task: JsonObject) -> JsonObject:
    assert ("$" + role("architecture")) in task["goal"] and ("$" + role("commits")) in task["goal"]
    assert (PRODUCT / "AGENTS.md").read_text().startswith("Run " + TEST)
    item = task["implementation"]
    failures: list[JsonObject] = []
    rewrite = {}
    if MODE == "branch-rules":
        assert "test_pages.Pagination.test_page_count" in (PRODUCT / "REVIEW.md").read_text()
        command = "python3 -B -m unittest test_pages.Pagination.test_page_count"
        (PRODUCT / "REVIEW.md").write_text("Required: " + command + "\n")
        commit("docs: require the published pagination check")
        status = subprocess.run(command.split(), cwd=PRODUCT, capture_output=True)
        log("branch-test", command=command, exit=status.returncode, head=git("rev-parse", "HEAD"))
        assert not status.returncode
    if MODE.startswith("rewrite"):
        first = git("rev-parse", "HEAD")
        if MODE == "rewrite-tree":
            (PRODUCT / "extra").write_text("Different change")
            git("add", "extra")
        git(
            "commit",
            "-s",
            "--amend",
            "-m",
            "fix: include the last partial page",
            "-m",
            "Improve metadata.\nJira: ENG-42\nCo-authored with agentworks AI agents",
        )
        replacement = git("rev-parse", "HEAD")
        rewrite = dict(
            rewrite=dict(
                pairs=[dict(old=first, new=replacement)],
                unpublished=True,
                owned=True,
                signatures_verified=True,
                signing_required=MODE == "rewrite-sign",
            )
        )
    while True:
        head = git("rev-parse", "HEAD")
        git("diff", "--check", item["start"], head)
        message = git("log", "-1", "--format=%B")
        assert "Signed-off-by: Developer" in message and "Jira: " + bug.ISSUE in message
        assert "Co-authored with agentworks AI agents" in message
        if MODE == "omit-final":
            break
        result = final_check()
        if result.returncode == 0:
            break
        assert MODE == "final-failure" and not failures
        assert result.returncode == 1 and "'partial page' not found in" in result.stderr
        failures.append(dict(head=head, check=TEST))
        (PRODUCT / "pages.py").write_text("# Include the last partial page.\n" + bug.FIX)
        commit("docs: clarify why the CLI rounds up")
    issue = json.loads(JIRA.read_bytes())
    findings = (
        "Root Cause\n"
        + item["cause"]
        + "\nFix\n"
        + item["correction"]
        + f"\n{TEST} failed with 1, then passed with 2 on {head}."
    )
    checks = {"git diff --check": "passed"} if MODE == "omit-final" else {TEST: "passed"}
    return dict(
        key=issue["key"],
        start=item["tested"],
        tested=head,
        checks=checks,
        documentation="No external documentation affected",
        findings=findings,
        findings_verified=True,
        disclosure_verified=True,
        commits_verified=True,
        full_diff_verified=True,
        failures=failures,
        **rewrite,
    )


def draft(task: JsonObject) -> JsonObject:
    item = task["implementation"]
    verified = task["verification"]
    assert ("$" + role("pull-requests")) in task["goal"]
    if MODE == "lost-push-twice":
        raise SystemExit(1)
    head = subprocess.check_output(
        ["git", "rev-parse", bug.BRANCH], cwd=HOME / "fork", text=True
    ).strip()
    assert head == verified["tested"]
    destination = HOME / "draft.json"
    draft = dict(
        pr=bug.DRAFT,
        head=head,
        draft=True,
        title=bug.TITLE,
        base=item["base"],
        destination=item["destination"],
        branch=item["branch"],
        push_target=item["push_target"],
        body=DISCLOSURE
        + bug.TITLE
        + "\nhttps://jira.invalid/browse/"
        + bug.ISSUE
        + "\n"
        + verified["findings"],
    )
    if task.get("reason"):
        saved = json.loads(destination.read_bytes())
        draft = dict(saved, **draft)
        destination.write_text(json.dumps(draft))
    if not destination.exists():
        destination.write_text(json.dumps(draft))
        log("draft-open")
        if MODE == "lost-pr":
            raise SystemExit(1)
    saved = json.loads(destination.read_bytes())
    if saved != draft:
        raise Wait("Existing draft differs from verified work")
    return dict(
        key=item["key"],
        base=saved["base"],
        destination=saved["destination"],
        branch=saved["branch"],
        push_remote=item["push_remote"],
        push_target=saved["push_target"],
        checks=verified["checks"],
        tested=verified["tested"],
        head=saved["head"],
        pr=saved["pr"],
        disclosure_verified=saved["body"].startswith(DISCLOSURE),
        draft_verified=saved["draft"],
    )


if __name__ == "__main__":
    print(json.dumps(complete(json.loads(Path("task.json").read_bytes()))))
