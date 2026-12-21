# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Observe setup at the CLI, installed jobs and saved private records."""

import json
import subprocess

import unittest
import test_hosted


class Readiness(unittest.TestCase):
    codex = "controlled"
    project = None
    setUp = test_hosted.Hosted.setUp
    setup = test_hosted.Hosted.setup

    def tick(self, seconds):
        (self.home / "advance").write_text(str(seconds))
        subprocess.run(["gh", "dispatch", "schedule"], env=self.env, cwd=self.home, check=True)

    def test_renewal_survives_restart_and_duplicate_jobs(self):
        first = self.setup()
        self.assertEqual("renewal", first["first_incomplete"])
        self.assertEqual("wait", first["action"])
        self.assertIn(first["execution"], first["link"])
        self.assertEqual("pending", first["capabilities"]["validation"])
        self.tick(0)
        (usage,) = (self.checkout / "usage").rglob("*.json")
        idle = json.loads(usage.read_bytes())
        self.assertEqual("schedule", idle["event"])
        self.assertGreater(idle["seconds"], 0)
        again = self.setup()
        self.assertEqual(first["execution"], again["execution"])
        self.assertEqual(1, len((self.home / "worker-jobs").read_text().splitlines()))
        self.tick(400)
        self.tick(500)
        self.assertEqual("disabled_manually", (self.home / "schedule").read_text())
        ready = self.setup("--plan")
        self.assertEqual(ready, self.setup())
        self.assertEqual("available", ready["capabilities"]["validation"])
        self.assertEqual("ready", ready["capabilities"]["delivery"])
        self.assertEqual("pending", ready["capabilities"]["targets"])
        self.assertEqual("unobserved", ready["laptop_offline"])
        one, two = ready["jobs"]
        self.assertGreater(two["access"], one["expires"])
        self.assertNotEqual(one["attempt"], two["attempt"])
        for job in ready["jobs"]:
            self.assertEqual("removed", job["cleanup"]["access"])
            self.assertGreater(job["seconds"], 0)
        self.assertEqual(2, len((self.home / "worker-jobs").read_text().splitlines()))

    def test_offline_progress_requires_independent_observation(self):
        (self.home / "advance").write_text("-900")
        first = self.setup()
        self.tick(-450)
        ready = self.setup("--plan")
        self.assertEqual("unobserved", ready["laptop_offline"])
        second = ready["jobs"][1]
        proof = dict(
            execution=first["execution"],
            attempt=second["attempt"],
            start=int(second["access"]) - 10,
            end=int(second["access"]) + 60,
            readback="c" * 64,
        )
        saved = self.home / "offline-observation"
        for change in (
            dict(execution="3" * 32),
            dict(attempt="12/attempts/1"),
            dict(end=proof["start"] + 1),
            dict(readback=""),
        ):
            saved.write_text(json.dumps(dict(proof, **change)))
            self.assertEqual("unobserved", self.setup("--plan")["laptop_offline"])
        saved.write_text(json.dumps(proof))
        observed = self.setup("--plan")
        self.assertEqual("observed", observed["laptop_offline"])
        self.assertEqual(proof, observed["offline_observation"])
        self.assertEqual("unproven", observed["capabilities"]["demonstrated_writes"])

    def test_rotation_requires_new_probes_and_binds_the_hosted_cli(self):
        from hashlib import sha256

        initial = self.setup()
        proof = initial["proof"]
        self.assertEqual(
            sha256((self.home / "openshell").read_bytes()).hexdigest(), proof["scope"]["cli"]
        )
        self.assertEqual("ci-dev", proof["scope"]["principal"])
        self.assertEqual("inside", proof["scope"]["workspace_id"])
        self.assertEqual("both", proof["scope"]["sandbox"])
        self.assertEqual("team/app", proof["scope"]["target"])
        self.tick(400)
        fault = self.home / "fault"
        for problem in (
            "expired-account",
            "other-image",
            "stale-provider",
            "network-denial",
            "same-observer",
        ):
            fault.write_text(problem)
            self.assertEqual("qualification", self.setup("--plan", success=False)["blocker"])
        fault.write_text("rotated")
        self.env["AGENTWORKS_WORKER_CLIENT_SECRET"] = "sensitive-rotated"
        self.assertEqual("stale", self.setup("--plan")["reason"])
        current = self.setup()
        self.assertNotEqual(initial["attempt"], current["attempt"])
        self.assertEqual(2, current["proof"]["scope"]["generation"])
        self.assertEqual("pending", current["capabilities"]["delivery"])
        self.assertTrue(current["warnings"])
        self.assertEqual(3, len((self.home / "worker-jobs").read_text().splitlines()))

    def test_missing_mismatched_or_self_reviewed_private_proof_cannot_start_a_probe(self):
        for problem in (
            "stale-readback",
            "missing-proof",
            "proof-digest",
            "wrong-readback",
            "self-reviewed",
        ):
            (self.home / "fault").write_text(problem)
            result = self.setup("--plan", success=False)
            self.assertEqual("qualification", result["blocker"])
            self.assertEqual("blocked", result["capabilities"]["validation"])
        self.assertFalse((self.checkout / "requests").exists())
        self.assertFalse((self.home / "worker-jobs").exists())

    def test_matched_checks_distinguish_validation_from_delivery(self):
        self.setup()
        self.tick(400)
        fault = self.home / "fault"
        fault.write_text("role-denial-missing")
        data = self.setup("--plan")
        self.assertEqual("available", data["capabilities"]["validation"])
        self.assertEqual("blocked", data["capabilities"]["delivery"])
        self.assertEqual("administrator", data["checks"]["delivery"]["responsible"])
        for name in ("gateway", "workflow", "read-only"):
            fault.write_text("stale-" + name)
            data = self.setup("--plan", success=False)
            self.assertEqual("stale", data["checks"][name]["status"])
            self.assertEqual("blocked", data["capabilities"]["validation"])
        self.assertEqual(2, len((self.home / "worker-jobs").read_text().splitlines()))

    def test_uncertain_cleanup_blocks_until_owned_sandbox_removed(self):
        fault = self.home / "fault"
        fault.write_text("unaccounted")
        data = self.setup(success=False)
        self.assertEqual("cleanup", data["blocker"])
        self.assertEqual("cleanup", self.setup(success=False)["blocker"])
        name = data["proof"]["worker"]["name"]
        self.assertTrue((self.home / name).exists())
        fault.unlink()
        self.assertEqual("cleanup", self.setup("--plan", success=False)["blocker"])
        self.assertTrue((self.home / name).exists())
        report = self.setup()
        self.assertFalse((self.home / name).exists())
        self.assertEqual(
            dict(access="removed", sandbox="removed", registration="removed"), report["cleanup"]
        )
        self.assertEqual("observed", report["state"])
        self.assertEqual(1, len((self.home / "worker-jobs").read_text().splitlines()))

    def test_one_opt_in_reconciles_lost_post_and_reuses_closed_issue(self):
        self.setup()
        path = self.home / "issues.json"
        self.assertFalse(path.exists())
        (self.home / "lost-comment").touch()
        for count in (1, 2):
            notice = self.setup("--test-mention")["notification"]
            self.assertEqual("verified", notice["post"])
            self.assertEqual("verified", notice["closure"])
            self.assertEqual("unverified", notice["receipt"])
            self.assertEqual(notice, self.setup()["notification"])
            (issue,) = json.loads(path.read_bytes())
            self.assertEqual("closed", issue["state"])
            self.assertEqual(count, len(issue["comments"]))
        self.assertEqual(1, len((self.home / "worker-jobs").read_text().splitlines()))

    def test_opt_in_reconciles_interrupted_mention_before_another_post(self):
        self.setup("--test-mention")
        event = self.checkout / "setup/mention.json"
        original = event.read_bytes()
        (receipt,) = (self.checkout / "setup/mentions").glob("*.json")
        receipt.write_text('{"post":"uncertain","closure":"pending"}')
        issues = self.home / "issues.json"
        (issue,) = json.loads(issues.read_bytes())
        issues.write_text(json.dumps([dict(issue, state="open")]))
        self.assertEqual("uncertain", self.setup()["notification"]["post"])
        notice = self.setup("--test-mention")["notification"]
        self.assertEqual("verified", notice["post"])
        self.assertEqual("verified", notice["closure"])
        (issue,) = json.loads(issues.read_bytes())
        self.assertEqual("closed", issue["state"])
        self.assertEqual(1, len(issue["comments"]))
        self.assertEqual(original, event.read_bytes())
        receipt.unlink()
        recovered = self.setup("--test-mention")["notification"]
        self.assertEqual("verified", recovered["post"])
        self.assertEqual(1, len(json.loads(issues.read_bytes())[0]["comments"]))

    def test_dispatch_interruption_and_lost_schedule_recover_only_missing_work(self):
        fault = self.home / "fault"
        fault.write_text("before-request")
        self.setup(success=False)
        fault.unlink()
        saved = self.setup("--plan")
        self.assertEqual("command", saved["action"])
        first = self.setup()
        self.assertEqual(saved["execution"], first["execution"])
        private = self.checkout / first["link"].split("/blob/main/")[1]
        self.assertEqual("renewal", json.loads(private.read_bytes())["first_incomplete"])
        (self.home / "schedule").write_text("disabled_manually")
        self.setup()
        self.assertEqual("active", (self.home / "schedule").read_text())
        self.tick(400)
        report = json.loads(private.read_bytes())
        self.assertEqual("ready", report["state"])
        self.assertEqual(2, len((self.home / "worker-jobs").read_text().splitlines()))

    def test_stopped_setup_claim_needs_confirmed_cleanup_before_replacement(self):
        first = self.setup()
        (self.checkout / "setup" / (first["execution"] + ".json")).unlink()
        self.assertEqual("pending", self.setup()["state"])
        path = self.home / "run"
        job = json.loads(path.read_bytes())
        path.write_text(json.dumps(dict(job, status="completed", conclusion="cancelled")))
        fault = self.home / "fault"
        fault.write_text("unaccounted")
        self.assertEqual("cleanup", self.setup(success=False)["blocker"])
        fault.unlink()
        self.assertEqual("command", self.setup("--plan")["action"])
        replacement = self.setup()
        self.assertNotEqual(first["execution"], replacement["execution"])
        self.assertEqual("observed", replacement["state"])
        self.assertEqual(replacement["proof"], self.setup()["proof"])
        self.assertEqual(2, len((self.home / "worker-jobs").read_text().splitlines()))

    def test_stopped_probe_reconciles_only_its_marked_worker_after_lost_create(self):
        fault = self.home / "fault"
        fault.write_text("unaccounted")
        first = self.setup(success=False)
        fault.unlink()
        key, name = first["execution"], first["proof"]["sandbox"]
        (self.checkout / "setup" / (key + ".json")).unlink()
        claim = self.checkout / "sandboxes" / (name + ".json")
        saved = json.loads(claim.read_bytes())
        claim.write_text(json.dumps(dict(saved, id=None)))
        self.assertEqual("pending", self.setup()["state"])
        job = self.home / "run"
        job.write_text(
            json.dumps(dict(json.loads(job.read_bytes()), status="completed", conclusion="failure"))
        )
        metadata = self.home / name / "metadata"
        actual = json.loads(metadata.read_bytes())
        metadata.write_text(json.dumps(dict(actual, annotations={"agentworks": "foreign"})))
        self.assertEqual("cleanup", self.setup(success=False)["blocker"])
        metadata.write_text(json.dumps(actual))
        self.assertEqual("cleanup", self.setup("--plan", success=False)["blocker"])
        self.assertIsNone(json.loads(claim.read_bytes())["id"])
        self.assertTrue(metadata.exists())
        replacement = self.setup()
        self.assertNotEqual(key, replacement["execution"])
        self.assertFalse(metadata.exists())
        self.assertEqual(saved["id"], json.loads(claim.read_bytes())["id"])

    def test_failure_before_reserving_a_probe_retries_only_after_confirmed_stop(self):
        first = self.setup()
        key = first["execution"]
        (self.checkout / "setup" / (key + ".json")).unlink()
        (self.checkout / "sandboxes/executions" / (key + ".json")).unlink()
        (self.checkout / "sandboxes" / (first["proof"]["sandbox"] + ".json")).unlink()
        self.assertEqual("pending", self.setup()["state"])
        job = self.home / "run"
        job.write_text(
            json.dumps(dict(json.loads(job.read_bytes()), status="completed", conclusion="failure"))
        )
        self.assertEqual("interrupted", self.setup("--plan")["reason"])
        self.assertNotEqual(key, self.setup()["execution"])

    def test_lost_probe_receipt_cannot_retire_an_unidentified_worker(self):
        first = self.setup()
        (self.checkout / "setup" / (first["execution"] + ".json")).unlink()
        path = self.home / "run"
        job = json.loads(path.read_bytes())
        path.write_text(json.dumps(dict(job, status="completed", conclusion="cancelled")))
        name = first["proof"]["sandbox"]
        reservation = self.checkout / "sandboxes" / (name + ".json")
        record = json.loads(reservation.read_bytes())
        for change in (dict(id=["invalid"]), dict(image="other-image")):
            with self.subTest(change=change):
                reservation.write_text(json.dumps(dict(record, **change)))
                self.assertEqual("cleanup", self.setup(success=False)["blocker"])
                self.assertEqual(1, len((self.home / "worker-jobs").read_text().splitlines()))

    def test_failed_renewal_preserves_first_probe(self):
        first = self.setup()
        fault = self.home / "fault"
        fault.write_text("account")
        self.tick(400)
        self.assertEqual("identity", self.setup("--plan", success=False)["blocker"])
        fault.unlink()
        retry = self.setup()
        self.assertEqual(first["execution"], retry["execution"])
        self.assertEqual(first["jobs"], retry["jobs"])
        self.tick(500)
        ready = self.setup("--plan")
        self.assertEqual("ready", ready["state"])
        self.assertEqual(3, len((self.home / "worker-jobs").read_text().splitlines()))
