"""Exercise the Guided publication commands with a disposable fork and GitHub double."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, Literal, overload
from unittest.mock import patch

import pagination as bug

if TYPE_CHECKING:
    from publish import Change, Draft, Preview, Push

GUIDED = Path(__file__).resolve().parents[2] / "skills/agentworks-guided"
CREDIT = "Co-authored with agentworks AI agents"
CHECK = "python3 -m unittest test_pages.Pagination.test_page_count"


def install_github(root: Path) -> None:
    # Redirect transport only. Leave the real advertised push URL observable.
    shim = root / "git"
    shim.write_text("""#!/bin/sh
case "$1" in
  push|ls-remote) exec /usr/bin/git -c "url.file://$HOME/fork.git.insteadOf=https://github.com/dev/app.git" -c "url.file://$HOME/fork.git.insteadOf=https://github.com/team/app.git" "$@" ;;
  *) exec /usr/bin/git "$@" ;;
esac
""")
    shim.chmod(0o700)
    (root / "gh").symlink_to(Path(__file__).with_name("guided_github.py").resolve())


class Publication(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = bug.seed(self.root)
        self.work = self.root / "isolated"
        self.fork = self.root / "fork.git"
        self.env = dict(
            HOME=temp.name,
            PATH=f"{temp.name}:/usr/bin:/bin",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_ALLOW_PROTOCOL="file",
        )
        self.base = self.git("rev-parse", "HEAD", cwd=self.source)
        self.git("clone", "--bare", str(self.source), str(self.fork), cwd=self.root)
        self.git("worktree", "add", "-b", bug.BRANCH, str(self.work), self.base, cwd=self.source)
        self.git("remote", "add", "fork", f"https://github.com/{bug.FORK}.git")
        install_github(self.root)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", *args],
            check=True,
            cwd=cwd or self.work,
            env=self.env,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def implement(self) -> None:
        (self.work / "test_pages.py").write_text(bug.REGRESSION)
        red = subprocess.run(CHECK.split(), cwd=self.work, env=self.env, capture_output=True)
        self.assertEqual(1, red.returncode)
        self.assertIn(b"AssertionError: '2' != '1'", red.stderr)
        (self.work / "pages.py").write_text(bug.FIX)
        self.git("add", "pages.py", "test_pages.py")
        self.git(
            "commit",
            "-s",
            "-m",
            "fix: count partial pages",
            "-m",
            f"Round up for remaining items.\nJira: {bug.ISSUE}\n{CREDIT}",
        )
        self.git("diff", self.base, "HEAD")
        subprocess.run(CHECK.split(), cwd=self.work, env=self.env, capture_output=True, check=True)
        self.head = self.git("rev-parse", "HEAD")
        self.preview: Change = {
            "issue": bug.ISSUE,
            "remote": "fork",
            "source": bug.FORK,
            "branch": bug.BRANCH,
            "target": bug.TARGET,
            "base": "main",
            "start": self.base,
            "head": self.head,
            "checks": {CHECK: 0},
            "documentation": "No change to the CLI contract.",
            "signing": False,
            "title": "fix: count partial pages",
            "body": (
                f"{CREDIT}.\n\nCount partial pages to avoid losing items.\n"
                "floor → ceiling division. CLI callers see 11 10 return 2 instead of 1.\n"
                f"{CHECK} passed on {self.head}. Revert restores truncation.\n"
                "No known gaps. [x] Findings verified. https://jira.invalid/browse/ENG-42"
            ),
        }

    @overload
    def call(self, action: Literal["preview"], /, *, ok: Literal[True] = True) -> Preview: ...
    @overload
    def call(
        self, action: Literal["draft"], digest: str, /, *, ok: Literal[True] = True
    ) -> Draft: ...
    @overload
    def call(
        self, action: Literal["push"], digest: str, /, *, ok: Literal[True] = True
    ) -> Push: ...
    @overload
    def call(self, *args: str, ok: Literal[False]) -> str: ...
    def call(self, *args: str, ok: bool = True) -> Preview | Draft | Push | str:
        result = subprocess.run(
            ["python3", GUIDED / "publish.py", *args],
            cwd=self.work,
            input=json.dumps(self.preview),
            text=True,
            capture_output=True,
            env=self.env,
        )
        self.assertEqual(ok, result.returncode == 0, result.stderr)
        return json.loads(result.stdout) if ok else result.stderr

    def test_only_approved_child_keys_can_contribute_to_the_primary_pr(self) -> None:
        self.implement()
        self.preview.update(issue="ENG-40", children=[bug.ISSUE, "ENG-43"])
        self.preview["body"] = self.preview["body"].replace(bug.ISSUE, "ENG-40")
        digest = self.call("preview")["digest"]
        self.preview["children"] = ["ENG-43"]
        self.assertIn("metadata", self.call("draft", digest, ok=False))
        self.assertFalse((self.root / "pulls.json").exists())
        self.preview["children"] = [bug.ISSUE, "ENG-43"]
        self.assertEqual("ENG-40", self.call("draft", digest)["issue"])

    def test_decline_and_stale_evidence_stay_local(self) -> None:
        self.implement()
        preview = self.call("preview")
        self.assertEqual(self.preview, preview["change"])
        self.preview["base"] = "release"
        self.assertIn("preview", self.call("draft", preview["digest"], ok=False))
        self.preview["checks"][CHECK] = 1
        self.assertIn("checks", self.call("preview", ok=False))
        self.assertFalse(self.git("ls-remote", "fork", f"refs/heads/{bug.BRANCH}"))
        self.assertFalse((self.root / "pulls.json").exists())

    def test_session_recovery_rejects_preview_drift_or_missing_authority(self) -> None:
        self.implement()
        approved = self.call("preview")["digest"]
        self.call("draft", ok=False)
        for name, value in (
            ("body", self.preview["body"] + "Additional edits"),
            ("base", "stable"),
            ("children", ["ENG-12"]),
            ("head", "a" * 40),
        ):
            with patch.dict(self.preview, {name: value}):
                self.call("draft", approved, ok=False)
        self.assertFalse(self.git("ls-remote", "fork", "refs/heads/" + bug.BRANCH))
        self.assertFalse((self.root / "pulls.json").exists())
        self.assertEqual(bug.DRAFT, self.call("draft", approved)["url"])
        self.assertEqual(bug.DRAFT, self.call("draft", approved)["url"])
        self.assertEqual(1, len(json.loads((self.root / "pulls.json").read_text())))

    def test_push_only_then_approved_draft_with_lost_receipt(self) -> None:
        self.implement()
        approval = self.call("preview")["push_digest"]
        self.call("push", approval)
        self.assertIn("approval", self.call("draft", approval, ok=False))
        self.assertEqual(self.head, self.git("rev-parse", bug.BRANCH, cwd=self.fork))
        self.assertFalse((self.root / "pulls.json").exists())
        approval = self.call("preview")["digest"]
        (self.root / "lose").touch()
        self.call("draft", approval, ok=False)
        self.assertEqual(bug.DRAFT, self.call("draft", approval)["url"])
        (draft,) = json.loads((self.root / "pulls.json").read_text())
        self.assertEqual(
            (True, self.head, bug.TARGET, "main"),
            (
                draft["draft"],
                draft["head"]["sha"],
                draft["base"]["repo"]["full_name"],
                draft["base"]["ref"],
            ),
        )
        self.assertEqual(self.preview["body"], draft["body"])
        self.assertEqual("main", self.git("branch", "--show-current", cwd=self.source))
        self.assertEqual("", self.git("status", "--porcelain", cwd=self.source))

    def test_closed_draft_does_not_restore_a_deleted_branch(self) -> None:
        self.implement()
        approval = self.call("preview")["digest"]
        self.call("draft", approval)
        store = self.root / "pulls.json"
        (draft,) = json.loads(store.read_text())
        draft["state"] = "closed"
        store.write_text(json.dumps([draft]))
        self.git("branch", "-D", bug.BRANCH, cwd=self.fork)
        self.call("draft", approval, ok=False)
        self.assertFalse(self.git("ls-remote", "fork", f"refs/heads/{bug.BRANCH}"))
        self.assertEqual([draft], json.loads(store.read_text()))

    def test_a_blank_command_cannot_prove_passing_checks(self) -> None:
        self.implement()
        self.preview["checks"] = {"   ": 0}
        self.assertIn("checks", self.call("preview", ok=False))

    def test_wrong_head_blocks_handoff(self) -> None:
        self.implement()
        (self.root / "wrong").touch()
        self.assertIn("draft", self.call("draft", self.call("preview")["digest"], ok=False))
        self.assertEqual(1, len(json.loads((self.root / "pulls.json").read_text())))

    def test_protected_direct_push_and_missing_signature(self) -> None:
        self.implement()
        self.preview["signing"] = True
        self.assertIn("verify-commit", self.call("preview", ok=False))
        self.preview.update(signing=False, base=bug.BRANCH, target=bug.FORK)
        self.assertIn("PR base", self.call("preview", ok=False))
        self.assertFalse(self.git("ls-remote", "fork", f"refs/heads/{bug.BRANCH}"))

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires ssh-keygen")
    def test_direct_push_with_signed_commit(self) -> None:
        key = self.root / "key"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-f", str(key), "-N", ""],
            env=self.env,
            check=True,
        )
        signers = self.root / "signers"
        signers.write_text("dev@example.invalid " + key.with_suffix(".pub").read_text())
        self.git("config", "commit.gpgsign", "true")
        self.git("config", "gpg.format", "ssh")
        self.git("config", "user.signingkey", str(key))
        self.git("config", "gpg.ssh.allowedSignersFile", str(signers))
        self.implement()
        self.preview.update(source=bug.TARGET, signing=True)
        self.git("remote", "set-url", "fork", f"https://github.com/{bug.TARGET}.git")
        self.assertEqual(self.head, self.call("draft", self.call("preview")["digest"])["head"])

    def test_push_url_change_invalidates_the_preview(self) -> None:
        self.implement()
        approval = self.call("preview")["digest"]
        self.git("remote", "set-url", "--push", "fork", f"git@github.com:{bug.FORK}.git")
        self.assertIn("preview", self.call("draft", approval, ok=False))
        self.assertFalse((self.root / "pulls.json").exists())

    def test_diverged_branch_stays_untouched(self) -> None:
        self.implement()
        self.git("branch", bug.BRANCH, self.base, cwd=self.fork)
        self.assertIn("elsewhere", self.call("draft", self.call("preview")["digest"], ok=False))
        self.assertEqual(self.base, self.git("rev-parse", bug.BRANCH, cwd=self.fork))
        self.assertFalse((self.root / "pulls.json").exists())

    def test_resume_from_pr_url_reuses_only_matching_reports_and_approved_files(self) -> None:
        self.implement()
        self.call("draft", self.call("preview")["digest"])
        import hashlib

        files = {
            str(self.root / name): hashlib.sha256((self.root / name).read_bytes()).hexdigest()
            for name in ("spec.md", "plan.md")
        }
        request: dict[str, object] = dict(
            issue=bug.ISSUE,
            target=bug.TARGET,
            base="main",
            branch=bug.BRANCH,
            source=bug.FORK,
            approved=files,
        )

        def resume() -> dict[str, str | list[str]]:
            reply = subprocess.run(
                ["python3", GUIDED / "resume.py", bug.DRAFT],
                cwd=self.work,
                env=self.env,
                capture_output=True,
                text=True,
                input=json.dumps(request),
            )
            self.assertEqual(0, reply.returncode, reply.stderr)
            return json.loads(reply.stdout)

        saved = self.root / "pulls.json"
        (pr,) = json.loads(saved.read_bytes())
        for body in (
            "https://jira.invalid/browse/ENG-42",
            pr["body"].replace(".\n\n", ".\n"),
            pr["body"] + "\n" + CREDIT + ".",
        ):
            saved.write_text(json.dumps([dict(pr, body=body)]))
            self.assertEqual("clarify", resume()["next"])
        saved.write_text(json.dumps([pr]))
        first = resume()
        self.assertEqual("pair", first["next"])
        report: dict[str, object] = dict(
            reviewed=self.head, pair="fresh", scope=first["scope"], findings=[]
        )
        reports = {"Spec": report}
        request.update(reports=reports)
        self.assertEqual("pair", resume()["next"])
        reports["Standards"] = dict(report, pair="other")
        self.assertEqual("pair", resume()["next"])
        reports["Standards"] = dict(report, reviewed="a" * 40)
        self.assertEqual("pair", resume()["next"])
        for invalid in (
            dict(pair=" "),
            dict(pair=123),
            dict(findings=[None]),
            dict(findings=[" "]),
        ):
            with self.subTest(invalid=invalid):
                reports = {axis: dict(report, **invalid) for axis in ("Spec", "Standards")}
                request["reports"] = reports
                self.assertEqual("pair", resume()["next"])
        reports["Spec"] = dict(report, findings=["Single item is missing."])
        reports["Standards"] = dict(report)
        self.assertEqual("assess", resume()["next"])
        (self.root / "spec.md").write_text("Edited after approval")
        self.assertEqual("clarify", resume()["next"])
        (self.root / "spec.md").unlink()
        self.assertEqual("clarify", resume()["next"])
        (self.root / "spec.md").write_text(bug.SPEC)
        request.update(source="other/fork")
        self.assertEqual("clarify", resume()["next"])
        request.update(source=bug.FORK)
        self.assertFalse((self.root / "comments.json").exists())

        def resume_with_comment(text: str) -> str | list[str]:
            body = CREDIT + ".\n\n" + text
            (self.root / "comments.json").write_text(
                json.dumps(
                    [
                        dict(
                            user=dict(login="dev"),
                            body=body,
                            html_url=bug.DRAFT + "#issuecomment-7",
                        )
                    ]
                )
            )
            return resume()["next"]

        header = f"Reviewed {self.head}. Tested {self.head}."
        self.assertEqual("clarify", resume_with_comment(header))
        self.assertEqual(
            "clarify",
            resume_with_comment(f"Reviewed {self.base}. Tested {self.head}.\nTests passed."),
        )
        self.assertEqual(
            "clarify", resume_with_comment("f" * 40 + " — Both reviewers found no issues.")
        )
        self.assertEqual(
            "checks",
            resume_with_comment(header + "\nDeferred a rename as out of scope. CLI passed."),
        )
        self.git("commit", "--allow-empty", "-m", "Developer edit")
        self.git("push", "fork", bug.BRANCH)
        saved = self.root / "pulls.json"
        (pr,) = json.loads(saved.read_bytes())
        pr["head"]["sha"] = self.git("rev-parse", "HEAD")
        saved.write_text(json.dumps([pr]))
        self.assertEqual(
            "checks", resume_with_comment(self.head + " — Both reviewers found no issues.")
        )

    def test_resume_counts_distinct_coderabbit_pushes_and_refuses_ambiguity(self) -> None:
        self.implement()
        self.call("draft", self.call("preview")["digest"])
        first = self.head
        self.git("commit", "--allow-empty", "-m", "Fix batch two")
        self.git("push", "fork", bug.BRANCH)
        self.head = self.git("rev-parse", "HEAD")
        saved = self.root / "pulls.json"
        (pr,) = json.loads(saved.read_bytes())
        pr["head"]["sha"] = self.head
        saved.write_text(json.dumps([pr]))
        context: dict[str, object] = dict(
            issue=bug.ISSUE,
            target=bug.TARGET,
            base="main",
            branch=bug.BRANCH,
            source=bug.FORK,
            approved={},
        )

        def resume() -> dict[str, str | list[str]]:
            reply = subprocess.run(
                ["python3", GUIDED / "resume.py", bug.DRAFT],
                cwd=self.work,
                env=self.env,
                capture_output=True,
                text=True,
                input=json.dumps(context),
            )
            self.assertEqual(0, reply.returncode, reply.stderr)
            return json.loads(reply.stdout)

        def comment(text: str) -> dict[str, object]:
            return dict(
                user=dict(login="dev"),
                body=CREDIT + ".\n\n" + text,
                html_url=bug.DRAFT + "#issuecomment-7",
            )

        (self.root / "comments.json").write_text(
            json.dumps(
                [
                    comment(first + " — Both reviewers found no issues."),
                    comment("CodeRabbit batch 1 tested " + first),
                ]
            )
        )
        replies = [comment("CodeRabbit batch 2 tested " + self.head)] * 3 + [
            comment("Optional change deferred.")
        ]
        store = self.root / "replies.json"
        store.write_text(json.dumps(replies))
        result = resume()
        self.assertEqual("checks", result["next"])
        self.assertEqual([first, self.head], result["batches"])
        store.write_text(json.dumps(replies + [comment("CodeRabbit batch 2 tested " + first)]))
        self.assertEqual("clarify", resume()["next"])
