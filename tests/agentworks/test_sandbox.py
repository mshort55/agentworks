# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Exercise worker lifecycle through installed Actions and controlled OpenShell."""

import json
import unittest
import test_hosted


class Sandbox(unittest.TestCase):
    setUp = test_hosted.Hosted.setUp
    setup = test_hosted.Hosted.setup
    codex = test_hosted.Hosted.codex
    project = "ENG"

    def history(self):
        return [
            row[5:]
            for row in map(json.loads, (self.home / "history").read_text().splitlines())
            if row[0] == "openshell"
            and row[1:5] == ["--gateway", "agentworks", "--workspace", "agentworks"]
        ]

    def test_probe_checks_creation_policy_and_attachments_before_execution(self):
        result = self.setup()
        history = self.history()
        (create,) = [row for row in history if row[:2] == ["sandbox", "create"]]
        self.assertIn("--policy", create)
        self.assertIn("--no-auto-providers", create)
        self.assertEqual(self.config["image"], create[create.index("--from") + 1])
        self.assertCountEqual(
            ["github-read", "openai", "jira-read"],
            [create[i + 1] for i, arg in enumerate(create) if arg == "--provider"],
        )
        name = create[create.index("--name") + 1]
        self.assertRegex(name, "^aw-[0-9a-f]{16}$")
        self.assertEqual(name, result["proof"]["worker"]["name"])
        first_exec = next(i for i, row in enumerate(history) if row[:2] == ["sandbox", "exec"])
        checks = history[history.index(create) : first_exec]
        for mode in ("--base", "--full"):
            self.assertIn(["policy", "get", name, mode, "-o", "json"], checks)
        self.assertTrue(any(row[:4] == ["sandbox", "provider", "list", name] for row in checks))
        self.assertFalse((self.home / name).exists())

    def test_hosted_probe_checks_transfer_integrity_and_exec_status(self):
        self.setup()
        commands = self.history()
        (upload,) = [row for row in commands if row[:2] == ["sandbox", "upload"]]
        (download,) = [row for row in commands if row[:2] == ["sandbox", "download"]]
        self.assertRegex(upload[-1], r"^/sandbox/[a-f0-9]{32}\.json$")
        self.assertEqual(upload[-1], download[-2])
        self.assertNotIn("--no-git-ignore", upload)
        self.assertNotIn("sensitive", json.dumps(commands))

    def test_invalid_exec_transport_stops_before_transferring_inputs(self):
        for fault in (
            "wrong-directory",
            "stdin-dropped",
            "exit-lost",
            "missing-placeholder",
            "plaintext",
        ):
            with self.subTest(fault=fault):
                (self.home / "fault").write_text(fault)
                (self.home / "history").write_text("")
                self.assertEqual("worker", self.setup(success=False)["blocker"])
                self.assertFalse(any(row[:2] == ["sandbox", "upload"] for row in self.history()))
                self.assertFalse(list(self.home.glob("aw-*")))

    def test_filtered_or_changed_transfer_never_reaches_codex(self):
        for fault in ("ignored-upload", "damaged-upload", "damaged-download"):
            with self.subTest(fault=fault):
                (self.home / "fault").write_text(fault)
                (self.home / "history").write_text("")
                self.assertEqual("worker", self.setup(success=False)["blocker"])
                self.assertFalse(any("codex" in row for row in self.history()))
                self.assertFalse(list(self.home.glob("aw-*")))

    def test_worker_refreshes_an_expired_cache_before_using_the_sandbox(self):
        (self.home / "fault").write_text("cache-expired")
        result = self.setup()
        calls = self.history()
        created = next(i for i, row in enumerate(calls) if row[:2] == ["sandbox", "create"])
        used = next(i for i, row in enumerate(calls) if row[:2] == ["sandbox", "exec"])
        self.assertIn(["whoami", "-o", "json"], calls[created:used])
        self.assertEqual("observed", result["state"])
        self.assertNotIn("sensitive", json.dumps(calls))

    def test_preexisting_sandbox_stops_before_create_and_survives_cleanup(self):
        (self.home / "fault").write_text("collision")
        result = self.setup(success=False)
        name = result["proof"]["sandbox"]
        self.assertEqual("worker", result["blocker"])
        self.assertEqual("unused", result["cleanup"]["sandbox"])
        self.assertEqual("untouched", (self.home / name / "prior").read_text())
        self.assertFalse(
            any(
                row[:2] in (["sandbox", "create"], ["sandbox", "delete"], ["sandbox", "exec"])
                for row in self.history()
            )
        )

    def test_lost_replies_recover_once_and_timeout_retires_only_owned_worker(self):
        (self.home / "fault").write_text("provisioning-timeout")
        result = self.setup(success=False)
        name = result["proof"]["sandbox"]
        self.assertEqual(("worker", "removed"), (result["blocker"], result["cleanup"]["sandbox"]))
        self.assertFalse((self.home / name).exists())
        self.assertFalse(any(cmd[:2] == ["sandbox", "exec"] for cmd in self.history()))
        (self.home / "history").write_text("")
        (self.home / "fault").write_text("lost-create-delete")
        recovered = self.setup()
        self.assertEqual("observed", recovered["state"])
        commands = self.history()
        for action in ("create", "delete"):
            self.assertEqual(1, sum(row[:2] == ["sandbox", action] for row in commands))
        self.assertFalse(list(self.home.glob("aw-*")))

    def test_isolated_attach_detach_and_independent_authorization(self):
        """A disposable canary. Never perform these mutations in a real setup."""
        import subprocess

        home = self.home / "canary"
        home.mkdir()
        env = dict(
            HOME=str(home),
            XDG_CONFIG_HOME=str(home / ".config"),
            PATH=self.env["PATH"],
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
            env=env | {"OPENSHELL_OIDC_CLIENT_SECRET": "sensitive-worker"},
            check=True,
            capture_output=True,
        )
        name = "aw-1111111111111111"
        policy = home / "policy.yaml"
        policy.write_text('{"version":1,"network_policies":{}}')

        def sandbox(*args):
            p = subprocess.run(
                [cli, "--gateway", "agentworks", "--workspace", "agentworks", "sandbox", *args],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertNotIn("sensitive", p.stdout + p.stderr)
            return p

        self.canary = []

        def observe(expected, status, output):
            execute = ("exec", name, "--workdir", "/sandbox", "--no-login-shell", "--no-tty", "--")
            check = sandbox(
                *execute,
                "python3",
                "-I",
                "-c",
                "import os; v=os.getenv('GH_TOKEN'); print('absent' if v is None else "
                "'placeholder' if v.startswith('openshell:resolve:env:') else 'exposed')",
            )
            self.assertEqual((0, expected), (check.returncode, check.stdout.strip()))
            service = sandbox(*execute, "gh", "api", "user", "--jq", ".login")
            self.canary.append(
                [
                    check.stdout.strip(),
                    service.returncode,
                    (service.stdout + service.stderr).strip(),
                ]
            )
            self.assertEqual(
                (status, output), (service.returncode, (service.stdout + service.stderr).strip())
            )

        sandbox(
            "create",
            "--name",
            name,
            "--detach",
            "--no-auto-providers",
            "--no-create-retry",
            "--no-tty",
            "--from",
            self.config["image"],
            "--policy",
            str(policy),
            "--label",
            "role=canary",
            "--annotation",
            "image=" + self.config["image"],
            "-o",
            "json",
        ).check_returncode()
        observe("absent", 77, "NetworkPolicyDenied")
        sandbox(
            "provider", "attach", name, "github-read", "--wait", "--timeout", "30", "-o", "json"
        ).check_returncode()
        observe("placeholder", 0, "dev")
        (self.home / "fault").write_text("unauthorized-canary")
        observe("placeholder", 1, "HTTP 403")
        (self.home / "fault").unlink()
        sandbox(
            "provider", "detach", name, "github-read", "--wait", "--timeout", "30", "-o", "json"
        ).check_returncode()
        observe("absent", 77, "NetworkPolicyDenied")
        sandbox("delete", name).check_returncode()

    def test_gateway_changes_abort_before_input_transfer(self):
        for failure in (
            "extra-provider",
            "duplicate-provider",
            "missing-provider-page",
            "admission-drift",
            "overridden-policy",
            "invalid-policy-version",
            "composed-policy-drift",
        ):
            with self.subTest(failure=failure):
                (self.home / "fault").write_text(failure)
                (self.home / "history").write_text("")
                self.assertEqual("worker", self.setup(success=False)["blocker"])
                self.assertFalse(
                    any(
                        row[:2] in (["sandbox", "exec"], ["sandbox", "upload"])
                        for row in self.history()
                    )
                )
                self.assertFalse(list(self.home.glob("aw-*")))
