# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Exercise the image trust boundary through agentworks setup and Actions."""

import unittest

import registry_fixture
import test_hosted


class Image(unittest.TestCase):
    codex = "controlled"
    project = "LAB"
    setUp = test_hosted.Hosted.setUp
    setup = test_hosted.Hosted.setup

    def test_unapproved_permissions_stop_before_build_or_dispatch(self):
        self.env.pop("AGENTWORKS_REGISTRY_SHA256", None)
        self.assertEqual("registry", self.setup("--plan", success=False)["blocker"])
        self.assertFalse((self.home / "builds").exists())
        self.assertFalse((self.checkout / "requests").exists())

    def test_stale_or_misbound_registry_observations_fail_before_dispatch(self):
        for change, blocker in (
            (dict(expires=1), "registry"),
            (dict(owner_id=44), "registry"),
            (dict(gateway_id="other"), "pull"),
            (dict(gateway_push="timeout"), "pull"),
        ):
            with self.subTest(change=change):
                registry_fixture.approve(self.home, self.env, self.config, **change)
                self.assertEqual(blocker, self.setup(success=False)["blocker"])
        self.assertFalse((self.checkout / "requests").exists())

    def test_jira_origin_must_match_the_pinned_provider(self):
        self.env["AGENTWORKS_JIRA_SITE"] = "https://wrong.invalid"
        self.assertEqual("registration", self.setup("--plan", success=False)["blocker"])

    def test_unreadable_or_unrecognized_manifest_never_authorizes_rebuild(self):
        for fault in ("registry-timeout", "digest-disagreement", "unknown-tag"):
            with self.subTest(fault=fault):
                (self.home / "fault").write_text(fault)
                self.assertEqual("registry", self.setup("--plan", success=False)["blocker"])
        self.assertFalse((self.home / "builds").exists())

    def test_worker_base_requires_pin_and_invalidates_previous_build(self):
        self.env["AGENTWORKS_WORKER_BASE"] = "registry.test/dev/base:latest"
        self.assertEqual("build", self.setup("--plan", success=False)["blocker"])
        self.env["AGENTWORKS_WORKER_BASE"] = "registry.test/dev/other"
        self.assertEqual("build", self.setup("--plan")["steps"]["image"])
        self.assertFalse((self.home / "builds").exists())

    def test_worker_rejects_changed_recipe_and_missing_jira_package_before_codex_execution(self):
        for fault in ("wrong-recipe", "missing-jira"):
            with self.subTest(fault=fault):
                (self.home / "fault").write_text(fault)
                self.assertEqual("worker", self.setup(success=False)["blocker"])
        self.assertFalse((self.home / "workers").exists())

    def test_changed_jira_launch_directory_cannot_run_codex(self):
        (self.home / "fault").write_text("mcp-cwd")
        self.assertEqual("registration", self.setup(success=False)["blocker"])
        self.assertFalse((self.home / "workers").exists())
