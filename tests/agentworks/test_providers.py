# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Observe native provider operations through setup and isolated CLI histories."""

import json
from pathlib import Path
import subprocess
import unittest

import test_hosted


class Providers(unittest.TestCase):
    setUp = test_hosted.Hosted.setUp
    setup = test_hosted.Hosted.setup
    absent = test_hosted.Hosted.absent
    project = None
    codex = "controlled"

    def writes(self):
        calls = [json.loads(line) for line in (self.home / "history").read_text().splitlines()]
        return [
            call[5:]
            for call in calls
            if call[0] == "openshell"
            and call[5:7] in (["profile", "import"], ["provider", "create"])
        ]

    def test_setup_separates_read_and_write_instances_without_disclosing_credentials(self):
        self.absent()
        self.setup("--apps-reviewed")
        writes = self.writes()
        self.assertEqual(3, sum(call[0] == "profile" for call in writes))
        self.assertCountEqual(
            ["github-read", "github-write", "jira-read", "jira-write", "openai"],
            [call[call.index("--name") + 1] for call in writes if call[0] == "provider"],
        )
        self.assertNotIn("sensitive", (self.home / "history").read_text())
        for artifact in [self.baseline, *self.checkout.rglob("*")]:
            if artifact.is_file():
                self.assertNotIn(b"sensitive-", artifact.read_bytes(), str(artifact))

    def test_missing_or_shared_credentials_block_before_import(self):
        self.absent()
        for value in ("", self.env["AGENTWORKS_JIRA_READ_TOKEN"]):
            self.env["AGENTWORKS_JIRA_WRITE_TOKEN"] = value
            self.assertEqual("providers", self.setup("--apps-reviewed", success=False)["blocker"])
            self.assertFalse(self.writes())
            self.assertFalse((self.home / "repo.json").exists())

    def test_check_all_approved_profile_bytes_and_lint_before_any_import(self):
        self.absent()
        approved = self.env["AGENTWORKS_PROVIDER_SHA256"]
        self.env["AGENTWORKS_PROVIDER_SHA256"] = "c" * 64
        self.assertEqual("providers", self.setup("--apps-reviewed", success=False)["blocker"])
        self.assertFalse(self.writes())
        self.env["AGENTWORKS_PROVIDER_SHA256"] = approved
        (self.home / "fault").write_text("bad-lint")
        self.assertEqual("providers", self.setup("--apps-reviewed", success=False)["blocker"])
        self.assertFalse(self.writes())

    def test_reconcile_lost_receipts_including_unavailable_readback(self):
        self.absent()
        fault = self.home / "fault"
        fault.write_text("lost-import")
        self.assertEqual("providers", self.setup("--apps-reviewed", success=False)["blocker"])
        self.assertEqual(1, len(self.writes()))
        fault.write_text("lost-provider")
        self.assertEqual("providers", self.setup("--apps-reviewed", success=False)["blocker"])
        self.assertEqual(4, len(self.writes()))
        fault.unlink()
        self.setup("--apps-reviewed", "--plan")
        self.assertEqual(4, len(self.writes()))
        self.setup("--apps-reviewed")
        self.setup("--plan")
        self.assertEqual(8, len(self.writes()))

    def test_reuse_needs_no_secrets_but_still_blocks_unowned_or_changed_resources(self):
        for key in list(self.env):
            if key.startswith("AGENTWORKS_") and key.endswith("_TOKEN"):
                del self.env[key]
        self.setup("--plan")
        for failure in (
            "unrelated-provider",
            "wrong-owner",
            "changed-credential",
            "changed-provider",
            "changed-profile",
            "invalid-version",
            "wrong-key",
        ):
            with self.subTest(failure=failure):
                (self.home / "fault").write_text(failure)
                self.assertEqual("providers", self.setup("--plan", success=False)["blocker"])
        self.assertFalse(self.writes())

    def test_worker_can_read_but_cannot_edit_an_owned_profile_or_credential(self):
        # Deliberate mutations are only safe on this disposable service double.
        self.setup("--plan")
        home = self.home / "canary"
        home.mkdir()
        env = dict(
            HOME=str(home),
            XDG_CONFIG_HOME=str(home / ".config"),
            PATH=self.env["PATH"],
            OPENSHELL_OIDC_CLIENT_SECRET="sensitive-worker",
            PYTHONDONTWRITEBYTECODE="1",
        )
        cli = self.home / "openshell"
        subprocess.run(
            [
                cli,
                "gateway",
                "add",
                "--name",
                "agentworks",
                "--oidc-issuer",
                "https://identity.example.test",
                "--oidc-client-id",
                "worker",
                "--oidc-audience",
                "test-audience",
                "https://gateway.example.test",
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        command = [cli, "--gateway", "agentworks", "--workspace", "agentworks"]
        subprocess.run(
            command + ["sandbox", "list", "-o", "json", "--page-size", "100"],
            env=env,
            check=True,
            capture_output=True,
        )
        path = home / "profile.json"
        profile = json.loads(Path(self.env["AGENTWORKS_PROVIDER_PROFILES"]).read_text())["jira"]
        path.write_text(json.dumps(dict(profile, description="canary", resource_version=1)))
        self.canary = []
        for args, secret in (
            (["profile", "update", "aw-jira", "-f", path], {}),
            (
                ["provider", "update", "jira-read", "--credential", "JIRA_API_TOKEN"],
                {"JIRA_API_TOKEN": "sensitive-canary"},
            ),
        ):
            result = subprocess.run(
                command + args, env=env | secret, text=True, capture_output=True
            )
            self.canary.append([args[0], result.returncode, result.stderr.strip()])
            self.assertEqual((1, "PermissionDenied"), (result.returncode, result.stderr.strip()))
        self.setup("--plan")
        self.assertNotIn("sensitive", (self.home / "history").read_text())

    def test_profile_drift_during_registration_blocks_remaining_credentials(self):
        self.absent()
        (self.home / "fault").write_text("drift-during-create")
        self.assertEqual("providers", self.setup("--apps-reviewed", success=False)["blocker"])
        self.assertEqual(1, sum(call[0] == "provider" for call in self.writes()))
