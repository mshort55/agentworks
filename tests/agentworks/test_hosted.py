"""Setup through the packaged workflow, disposable service boundaries and Codex."""

import json
import subprocess
import sys
import tempfile
from hashlib import sha256
from pathlib import Path
from typing import TypedDict

import provider_fixture
import registry_fixture
import test_factory
from openshell_fixture import register
from skill_inputs import expected as expected_inputs
from test_factory import ROOT

sys.path.insert(0, str(ROOT / "automation"))
from agentworks import image, release, sandbox
from agentworks.contracts import Config


class WorkerProof(TypedDict):
    name: str
    sandbox: str
    policy: str
    image: str
    codex: str
    files: dict[str, str]
    skills: list[str]
    permissions: dict[str, str]


class Proof(TypedDict):
    login: str
    repository: str
    attempt: str
    sandbox: str
    worker: WorkerProof
    scope: dict[str, str | int]
    project: str
    mcp: str
    shell: str


class Job(TypedDict):
    access: float
    expires: float
    attempt: str
    seconds: float
    cleanup: dict[str, str]


class SetupResult(TypedDict):
    """Fields asserted by setup tests across the different responses."""

    state: str
    steps: dict[str, str]
    blocker: str
    capabilities: dict[str, str]
    cleanup: dict[str, str]
    first_incomplete: str
    action: str
    reason: str
    responsible: str
    proof: Proof
    execution: str
    link: str
    release: str
    jobs: list[Job]
    approval: str
    next_action: str
    checks: dict[str, dict[str, str]]
    resources: dict[str, str]
    changes: dict[str, str]
    attempt: str
    notification: dict[str, str]
    warnings: list[str]
    laptop_offline: str
    offline_observation: dict[str, object]


class HostedFixture(test_factory.Commands):
    codex = "codex-cli 0.981.2"
    project: str | None = None

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.checkout = self.home / "checkout"
        self.env = dict(
            HOME=tmp.name, PATH=f"{tmp.name}:/usr/bin:/bin", PYTHONDONTWRITEBYTECODE="1"
        )
        for name in ("docker", "gh", "openshell", "codex", "curl"):
            (self.home / name).symlink_to(Path(__file__).with_name("hosted_service.py").resolve())
        registry_fixture.publish(self.home, self.codex.removeprefix("codex-cli "), "a" * 64)
        register(self.home, self.env, "agentworks")
        self.env["AGENTWORKS_WORKER_BASE"] = "registry.test/dev/base"
        self.env.update(
            AGENTWORKS_JIRA_SITE="https://jira.invalid", AGENTWORKS_JIRA_EMAIL="dev@example.test"
        )
        self.config = Config(
            jira_site="https://jira.invalid",
            jira_email="dev@example.test",
            owner="dev",
            owner_id=11,
            repository_id=22,
            branch="main",
            gateway="agentworks",
            gateway_id=sha256(self.env["AGENTWORKS_GATEWAY_ENDPOINT"].encode()).hexdigest(),
            endpoint=self.env["AGENTWORKS_GATEWAY_ENDPOINT"],
            issuer=self.env["AGENTWORKS_GATEWAY_ISSUER"],
            audience=self.env["AGENTWORKS_GATEWAY_AUDIENCE"],
            client_id="worker",
            workspace="agentworks",
            workspace_id="inside",
            denied_workspace_id="outside",
            workspace_mode="managed",
            workspace_version=1,
            sandbox="both",
            project=self.project,
            tools=dict(git="2.47.3", gh="2.100.0", python="3.12.16", node="24.21.0", jira="0.3.0"),
            denied_workspace="other",
            principal="ci-dev",
            policy=sandbox.digest(sandbox.BASE),
            cli_version="v0.1.12-rhaiv.3",
            inputs=dict(
                image.inputs(image.context(), self.env),
                codex_version=self.codex.removeprefix("codex-cli "),
                codex_sha256="a" * 64,
            ),
            image="registry.test/dev/worker@sha256:" + "a" * 64,
            codex=self.codex,
            target="team/app",
            installation="release-1",
            providers={},
        )
        (self.home / "registry").write_text(
            json.dumps({image.tag(self.config["inputs"]): "sha256:" + "a" * 64})
        )
        registry_fixture.approve(self.home, self.env, self.config)
        self.env.update(
            AGENTWORKS_TARGET="team/app", AGENTWORKS_REGISTRY="registry.test/dev/worker"
        )
        self.config["providers"] = provider_fixture.register(
            self.home, self.env, self.config["installation"]
        )
        self.files = release.bundle(self.config)
        self.pin = release.pin(self.files)
        for path, data in self.files.items():
            dst = self.checkout / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
        self.baseline = self.home / ".config/agentworks/installation-11.json"
        self.baseline.parent.mkdir(parents=True)
        grants = dict(
            permissions=dict(admin=True, push=True),
            settings=dict(enabled=True, allowed_actions="all"),
            defaults=dict(
                default_workflow_permissions="read", can_approve_pull_request_reviews=False
            ),
        )
        self.baseline.write_text(
            json.dumps(
                dict(
                    config=self.config,
                    repository_id=22,
                    owner_id=11,
                    branch="main",
                    installation=self.config["installation"],
                    managed=release.manifest(self.files),
                    release=self.pin,
                    access=sha256(json.dumps(grants, sort_keys=True).encode()).hexdigest(),
                )
            )
        )
        self.baseline_time = self.baseline.stat().st_mtime_ns
        (self.home / "registered").write_text(
            json.dumps(dict(config=self.config, release=self.pin))
        )
        (self.home / "repo.json").write_text(
            json.dumps(
                dict(
                    id=22,
                    private=True,
                    fork=False,
                    owner=dict(login="dev", type="User", id=11),
                    default_branch="main",
                    has_issues=True,
                )
            )
        )

    def setup(self, *args: str, success: bool = True) -> SetupResult:
        result = subprocess.run(
            [ROOT / "bin/agentworks", "setup", "--json", *args],
            env=self.env,
            cwd=self.home,
            capture_output=True,
            text=True,
        )
        self.assertEqual(success, result.returncode == 0, result.stderr + result.stdout)
        self.assertNotIn("sensitive", result.stdout + result.stderr)
        return json.loads(result.stdout)

    def absent(self) -> None:
        import shutil

        provider_fixture.absent(self.home)
        shutil.rmtree(self.checkout)
        shutil.rmtree(self.home / ".config")
        (self.home / "no-workspace").touch()
        (self.home / "repo.json").unlink()

    def tick(self, seconds: int) -> None:
        self.advance_clock(seconds)


class Hosted(HostedFixture):
    def test_preview_only_inspects_the_selected_registration(self) -> None:
        self.env.update(
            OPENSHELL_GATEWAY="personal",
            OPENSHELL_GATEWAY_INSECURE="1",
            OPENSHELL_GATEWAY_ENDPOINT="https://sensitive.test",
        )
        active = self.home / "config/openshell/active_gateway"
        before = active.stat().st_mtime_ns
        preview = self.setup("--plan")
        self.assertEqual("verified", preview["steps"]["gateway"])
        calls = [json.loads(line) for line in (self.home / "history").read_text().splitlines()]
        self.assertEqual(
            [
                ["openshell", "--version"],
                ["openshell", "gateway", "list", "-o", "json"],
                [
                    "openshell",
                    "--gateway",
                    "agentworks",
                    "--workspace",
                    "agentworks",
                    "whoami",
                    "-o",
                    "json",
                ],
                [
                    "openshell",
                    "--gateway",
                    "agentworks",
                    "--workspace",
                    "agentworks",
                    "gateway",
                    "info",
                    "-o",
                    "json",
                ],
            ],
            [c for c in calls if c[0] == "openshell"][:4],
        )
        self.assertEqual(before, active.stat().st_mtime_ns)
        self.assertEqual("personal", active.read_text())
        self.assertEqual(self.baseline_time, self.baseline.stat().st_mtime_ns)
        self.assertFalse((self.checkout / "requests").exists())

    def test_worker_must_be_the_distinct_approved_user(self) -> None:
        for variable in (
            "AGENTWORKS_WORKER_CLIENT_SECRET",
            "AGENTWORKS_WORKER_CLIENT_ID",
            "AGENTWORKS_WORKER_SUBJECT",
            "AGENTWORKS_DENIED_WORKSPACE",
        ):
            with self.subTest(variable=variable):
                old = self.env.pop(variable)
                self.assertEqual("worker-account", self.setup("--plan", success=False)["blocker"])
                self.env[variable] = old
        for fault in ("worker-admin", "worker-unknown", "worker-extra", "worker-expired"):
            with self.subTest(fault=fault):
                (self.home / "fault").write_text(fault)
                self.assertEqual("worker-account", self.setup("--plan", success=False)["blocker"])
        self.assertEqual(self.baseline_time, self.baseline.stat().st_mtime_ns)
        self.assertNotIn("sensitive", (self.home / "history").read_text())

    def test_only_effective_target_access_and_explicit_denial_prove_isolation(self) -> None:
        for failure, reason in (
            ("missing-control", "workspace"),
            ("same-id", "workspace"),
            ("wrong-workspace", "workspace"),
            ("shared", "admission"),
            ("not-found", "admission"),
            ("network", "network"),
            ("unavailable", "admission"),
            ("login-failed", "worker-account"),
            ("generic-denial", "admission"),
            ("unexpected-member", "sharing"),
            ("indirect", "sharing"),
            ("indirect-visible", "sharing"),
            ("admin-member", "sharing"),
            ("duplicate-members", "sharing"),
            ("partial-members", "workspace"),
            ("lost-target", "admission"),
            ("other-access", "sharing"),
        ):
            with self.subTest(failure=failure):
                (self.home / "fault").write_text(failure)
                self.assertEqual(reason, self.setup("--plan", success=False)["blocker"])
        self.assertFalse((self.checkout / "requests").exists())

    def test_selection_rejects_missing_ambiguous_malformed_or_unexpected_identity(self) -> None:
        active = self.home / "config/openshell/active_gateway"
        for failure, reason in (
            ("no-gateway", "gateway"),
            ("duplicate", "gateway"),
            ("malformed", "gateway"),
            ("unexpected-endpoint", "gateway"),
            ("wrong-subject", "gateway-identity"),
            ("wrong-role", "gateway-identity"),
            ("wrong-version", "gateway-version"),
        ):
            with self.subTest(failure=failure):
                (self.home / "fault").write_text(failure)
                self.assertEqual(reason, self.setup(success=False)["blocker"])
        (self.home / "fault").unlink()
        for name in (
            "AGENTWORKS_GATEWAY_ISSUER",
            "AGENTWORKS_GATEWAY_AUDIENCE",
            "AGENTWORKS_ADMIN_CLIENT_ID",
        ):
            self.env[name], previous = "https://sensitive.test", self.env[name]
            self.assertEqual("gateway", self.setup("--plan", success=False)["blocker"])
            self.env[name] = previous
        del self.env["OPENSHELL_OIDC_CLIENT_SECRET"]
        self.assertEqual("gateway-identity", self.setup("--plan", success=False)["blocker"])
        self.assertEqual("personal", active.read_text())
        history = (self.home / "history").read_text()
        self.assertNotIn("sensitive", history)
        self.assertTrue(all(json.loads(line)[0] == "openshell" for line in history.splitlines()))
        self.assertEqual(self.baseline_time, self.baseline.stat().st_mtime_ns)
        self.assertFalse((self.checkout / "requests").exists())

    def test_skill_preview_and_terminal_have_the_same_effects(self) -> None:
        terminal = self.setup("--plan")
        skill = json.loads(self.invoke_skill("setup", "--plan", "--json"))
        self.assertEqual(terminal, skill)
        self.assertEqual(self.baseline_time, self.baseline.stat().st_mtime_ns)
        calls = [json.loads(line) for line in (self.home / "history").read_text().splitlines()]
        for call in calls:
            if "lint" in call:
                call[-1] = Path(call[-1]).name
        self.assertEqual(calls[: len(calls) // 2], calls[len(calls) // 2 :])
        for call in calls:
            self.assertFalse(
                set(call)
                & {"PUT", "POST", "PATCH", "create", "import", "update", "select", "login"}
            )

    def test_clean_runner_installs_before_access(self) -> None:
        from hashlib import sha256

        wrapper = self.home / ".local/share/agentworks/bin/openshell"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text(f'#!/bin/sh\nexec "{self.home}/openshell" "$@"\n')
        wrapper.chmod(0o700)
        self.env["AGENTWORKS_CLI_SHA256"] = sha256(wrapper.read_bytes()).hexdigest()
        self.assertEqual("observed", self.setup()["state"])
        history = [json.loads(line) for line in (self.home / "history").read_text().splitlines()]
        operations = [call[1] for call in history]
        self.assertLess(operations.index("cp"), operations.index("rm"))
        self.assertIn("gateway", operations[operations.index("rm") + 1 :])
        self.assertEqual(2, operations.count("--version"))

    def test_hosted_read(self) -> None:
        data = self.setup("--github-user", "dev", "--target", "team/app")
        self.assertEqual("observed", data["state"])
        self.assertEqual("pending", data["capabilities"]["delivery"])
        self.assertEqual(self.pin, data["release"])
        proof = data["proof"]
        self.assertEqual(("dev", "team/app"), (proof["login"], proof["repository"]))
        self.assertEqual("12/attempts/1", proof["attempt"])
        self.assertEqual(self.config["image"], proof["worker"]["image"])
        self.assertEqual(
            dict(access="removed", sandbox="removed", registration="removed"), data["cleanup"]
        )
        path = self.checkout / "setup" / (data["execution"] + ".json")
        self.assertEqual(data["proof"], json.loads(path.read_bytes())["proof"])
        self.assertFalse(
            any(
                Path(home).exists() for home in (self.home / "worker-jobs").read_text().splitlines()
            )
        )
        self.assertFalse(list(self.home.glob("aw-*")))
        self.assertFalse((self.checkout / "runs").exists())
        self.assertFalse((self.home / "issues.json").exists())

    def test_preview_does_not_dispatch_or_expose_model_output(self) -> None:
        self.assertEqual("planned", self.setup("--plan")["state"])
        self.assertFalse((self.checkout / "requests").exists())
        result = self.setup()
        before = (self.home / "history").read_text()
        preview = self.setup("--plan")
        self.assertEqual(result["proof"], preview["proof"])
        self.assertEqual(result["cleanup"], preview["cleanup"])
        for call in (self.home / "history").read_text()[len(before) :].splitlines():
            self.assertNotIn("PUT", json.loads(call))
            self.assertNotIn("create", json.loads(call))
        path = self.checkout / "setup" / (result["execution"] + ".json")
        result["proof"]["login"] = "sensitive"
        path.write_text(json.dumps(result))
        self.assertEqual("evidence", self.setup("--plan", success=False)["blocker"])

    def test_installation_has_real_policy_and_cli_pins_before_dispatch(self) -> None:
        fault = self.home / "fault"
        for problem, blocker in (
            ("release-drift", "installation"),
            ("app-expired", "apps"),
            ("environment", "access"),
        ):
            fault.write_text(problem)
            self.assertEqual(blocker, self.setup(success=False)["blocker"])
            self.assertFalse((self.checkout / "requests").exists())
        fault.unlink()
        result = self.setup()
        self.assertEqual("v0.1.12-rhaiv.3", result["resources"]["cli_version"])
        self.assertRegex(result["proof"]["worker"]["policy"], r"^[a-f0-9]{64}$")

    def test_missing_controls_block_probe(self) -> None:
        (self.home / "fault").write_text("missing-controls")
        result = self.setup(success=False)
        self.assertEqual("qualification", result["blocker"])
        self.assertIn("AGENTWORKS_CONTROLS", result["next_action"])
        self.assertEqual(self.pin, result["release"])
        self.assertFalse((self.checkout / "requests").exists())
        self.assertFalse((self.home / "worker-jobs").exists())

    def test_failures_are_distinct_and_provider_use_stops_at_denial(self) -> None:
        for fault, reason in (
            ("account", "identity"),
            ("destination", "destination"),
            ("prose", "evidence"),
            ("startup", "startup"),
            ("denied", "worker-account"),
            ("network", "network"),
            ("shared", "admission"),
            ("principal", "worker-account"),
            ("image", "worker"),
        ):
            with self.subTest(fault=fault):
                history = self.home / "history"
                history.write_text("")
                (self.home / "fault").write_text(fault)
                data = self.setup(success=False)
                self.assertEqual(reason, data["blocker"])
                self.assertEqual("pending", data["capabilities"]["github"])
                if reason in ("admission", "worker-account", "network"):
                    self.assertNotIn("--provider", history.read_text())
                    self.assertNotIn("codex", history.read_text())
                if fault not in ("shared", "network"):
                    self.assertEqual("removed", data["cleanup"]["registration"])
                self.assertFalse(list(self.home.glob("aw-*")))
                self.assertFalse(
                    any(
                        Path(home).exists()
                        for home in (self.home / "worker-jobs").read_text().splitlines()
                    )
                )

    def assert_rejected_job(self, fault: str) -> None:
        (self.home / "fault").write_text(fault)
        self.setup(success=False)
        history = (self.home / "history").read_text()
        if fault != "runtime":
            self.assertIn("/commits/", history)
        self.assertFalse((self.home / "worker-jobs").exists())
        self.assertFalse((self.checkout / "setup/claims").exists())

    def test_reject_actor(self) -> None:
        self.assert_rejected_job("wrong-actor")

    def test_reject_ref(self) -> None:
        self.assert_rejected_job("wrong-ref")

    def test_reject_workflow(self) -> None:
        self.assert_rejected_job("wrong-workflow")

    def test_reject_repo(self) -> None:
        self.assert_rejected_job("wrong-repo")

    def test_reject_event(self) -> None:
        self.assert_rejected_job("event")

    def test_reject_retry(self) -> None:
        self.assert_rejected_job("retry")

    def test_reject_stale_attempt(self) -> None:
        self.assert_rejected_job("stale")

    def test_reject_wrong_revision(self) -> None:
        self.assert_rejected_job("revision")

    def test_reject_modified_request(self) -> None:
        self.assert_rejected_job("request")

    def test_reject_mismatch_with_immutable_request_commit(self) -> None:
        self.assert_rejected_job("snapshot")

    def test_reject_modified_runtime(self) -> None:
        self.assert_rejected_job("runtime")

    def test_changed_runtime_cannot_import_before_job_verification(self) -> None:
        command = next(
            x.split("run: ")[1]
            for x in (self.checkout / release.WORKFLOW).read_text().splitlines()
            if x.strip().startswith("- run: ")
        )
        (self.checkout / "agentworks/__init__.py").write_text("open('imported', 'w').close()")
        import shlex

        job = subprocess.run(
            shlex.split(command),
            env=dict(self.env, AGENTWORKS_RELEASE_SHA256=self.pin),
            cwd=self.checkout,
            capture_output=True,
        )
        self.assertNotEqual(0, job.returncode)
        self.assertFalse((self.checkout / "imported").exists())

    def test_preview_absent_repository_and_missing_grants(self) -> None:
        self.absent()
        preview = self.setup("--plan")
        self.assertEqual("planned", preview["state"])
        self.assertEqual("repository", preview["first_incomplete"])
        self.assertEqual("create", preview["steps"]["repository"])
        self.assertEqual("pending", preview["steps"]["installation"])
        self.assertEqual("decision", preview["action"])
        self.assertIn("--apps-reviewed", preview["next_action"])
        for fault, reason in (
            ("login", "login"),
            ("scope", "grants"),
            ("worker-expired", "worker-account"),
        ):
            (self.home / "fault").write_text(fault)
            self.assertEqual(reason, self.setup(success=False)["blocker"])
        self.assertFalse(self.baseline.exists())
        self.assertFalse((self.home / "repo.json").exists())
        for call in (self.home / "history").read_text().splitlines():
            self.assertFalse({"PUT", "POST", "PATCH", "login"} & set(json.loads(call)))

    def test_create_once_and_resume_interrupted_install(self) -> None:
        self.absent()
        self.assertEqual("apps", self.setup(success=False)["blocker"])
        self.assertFalse((self.home / "repo.json").exists())
        (self.home / "fault").write_text("lost-create")
        self.setup("--apps-reviewed", success=False)
        self.assertTrue((self.home / "repo.json").exists())
        (self.home / "fault").write_text("interrupted-install")
        self.setup(success=False)
        self.assertTrue((self.checkout / "factory.json").exists())
        self.assertFalse((self.checkout / "requests").exists())
        registry_fixture.publish(self.home, "0.982.0", "b" * 64)
        registry = self.home / "registry"
        original = registry.read_bytes()
        registry.write_text(json.dumps(dict.fromkeys(json.loads(original), "sha256:" + "b" * 64)))
        registry_fixture.approve(self.home, self.env, self.config)
        (self.home / "fault").write_text("changed-pending-image")
        self.assertEqual("registry", self.setup(success=False)["blocker"])
        self.assertFalse((self.checkout / "requests").exists())
        registry.write_bytes(original)
        registry_fixture.approve(self.home, self.env, self.config)
        (self.home / "fault").write_text("lost-dispatch")
        result = self.setup()
        self.assertEqual("observed", result["state"])
        self.assertEqual(self.config["image"], result["proof"]["worker"]["image"])
        self.assertEqual(self.config["codex"], result["proof"]["worker"]["codex"])
        self.assertEqual("team/app", result["proof"]["repository"])
        history = (self.home / "history").read_text()
        self.assertEqual(1, history.count('"user/repos"'))
        self.assertEqual(1, len(list(self.checkout.glob("requests/*.json"))))
        self.assertNotIn("sensitive", history)
        self.assertTrue(json.loads((self.home / "repo.json").read_bytes())["has_issues"])
        for path, data in release.bundle(json.loads(self.baseline.read_text())["config"]).items():
            self.assertEqual(data, (self.checkout / path).read_bytes())

    def test_permissions_and_tree_conflicts_stop_before_repairs(self) -> None:
        repo = self.home / "repo.json"
        repo.write_text(json.dumps(dict(json.loads(repo.read_bytes()), has_issues=False)))
        for fault in (
            "writer",
            "key",
            "invitation",
            "dispatch",
            "settings",
            "truncated",
            "symlink",
            "fork",
            "changed-owner",
            "changed-id",
            "public",
        ):
            with self.subTest(fault=fault):
                (self.home / "fault").write_text(fault)
                self.setup(success=False)
        (self.home / "fault").unlink()
        extra = self.checkout / ".github/workflows/unexpected.yml"
        extra.write_text("sensitive")
        self.setup(success=False)
        extra.unlink()
        self.assertEqual(self.baseline_time, self.baseline.stat().st_mtime_ns)
        history = (self.home / "history").read_text()
        self.assertFalse(any(x in history for x in ("PUT", "PATCH", "POST", "login")))
        self.assertEqual("enable", self.setup("--plan")["steps"]["issues"])
        self.assertEqual("observed", self.setup()["state"])
        self.assertTrue(json.loads(repo.read_bytes())["has_issues"])

    def test_adopt_only_verified_baseline_and_preserve_history(self) -> None:
        history = self.checkout / "notes.md"
        history.write_text("private history")
        old = self.checkout / "agentworks/cli.py"
        old.write_bytes(b"# earlier release\n" + old.read_bytes())
        self.assertEqual("conflict", self.setup(success=False)["blocker"])
        self.baseline.unlink()
        self.assertEqual("apps", self.setup(success=False)["blocker"])
        preview = self.setup("--apps-reviewed", "--plan")
        self.assertEqual("adoption", preview["first_incomplete"])
        self.assertEqual(["agentworks/cli.py"], list(preview["changes"]))
        self.assertEqual(
            "adoption", self.setup("--apps-reviewed", "--adopt", "a" * 64, success=False)["blocker"]
        )
        self.assertFalse(self.baseline.exists())
        self.assertEqual(
            "observed", self.setup("--apps-reviewed", "--adopt", preview["approval"])["state"]
        )
        self.assertEqual("observed", self.setup("--plan")["state"])
        self.assertEqual("private history", history.read_text())
        old.write_text("preserve this manual edit")
        before = {f: f.read_bytes() for f in self.checkout.rglob("*") if f.is_file()}
        self.assertEqual(
            "conflict", self.setup("--adopt", preview["approval"], success=False)["blocker"]
        )
        self.assertEqual(before, {f: f.read_bytes() for f in before})

    def test_alternate_gateway_and_workspace(self) -> None:
        self.absent()
        register(self.home, self.env, "office")
        self.config.update(gateway="office", workspace="delivery")
        (self.home / "registered").write_text(
            json.dumps(dict(config=self.config, release=self.pin))
        )
        (self.home / "fault").write_text("no-workspace")
        preview = self.setup(
            "--plan",
            "--gateway",
            "office",
            "--workspace",
            "delivery",
            "--registry",
            "registry.test/dev/worker",
        )
        self.assertEqual("verified", preview["steps"]["gateway"])
        self.assertEqual("repository", preview["first_incomplete"])
        self.assertEqual("personal", (self.home / "config/openshell/active_gateway").read_text())

    def test_invalid_arguments_are_sanitized(self) -> None:
        invalid = self.setup("--unsupported", "sensitive", success=False)
        self.assertEqual("arguments", invalid["blocker"])
        self.assertEqual("agentworks setup --help", invalid["next_action"])
        self.assertFalse((self.home / "history").exists())

    def test_setup_stops_on_disabled_workflow_and_missing_tools(self) -> None:
        (self.home / "fault").write_text("disabled")
        self.assertEqual("access", self.setup(success=False)["blocker"])
        (self.home / "gh").unlink()
        self.assertEqual("login", self.setup("--plan", success=False)["blocker"])
        self.assertFalse((self.checkout / "requests").exists())

    def test_unexpected_provider_material_never_enters_the_release(self) -> None:
        data = json.loads(self.baseline.read_text())
        data["config"]["token"] = "sensitive"
        self.baseline.write_text(json.dumps(data))
        self.assertEqual("installation", self.setup("--apps-reviewed", success=False)["blocker"])
        self.assertFalse((self.checkout / "requests").exists())

    def test_native_denial_identifies_the_separate_workspace(self) -> None:
        fault = self.home / "fault"
        for problem in ("interceptor", "wrong-control"):
            fault.write_text(problem)
            self.assertEqual("admission", self.setup("--plan", success=False)["blocker"])
        fault.write_text("tonic")
        self.assertEqual("planned", self.setup("--plan")["state"])

    def test_running_validation_defers_upgrade(self) -> None:
        path = self.checkout / "validations" / ("b" * 64 + ".json")
        path.parent.mkdir()
        path.write_text(json.dumps(dict(status="running")))
        self.assertEqual("active", self.setup("--jira-project", "LAB", success=False)["blocker"])
        self.assertEqual(self.baseline_time, self.baseline.stat().st_mtime_ns)
        self.assertEqual(self.files["factory.json"], (self.checkout / "factory.json").read_bytes())

    def test_expired_grant_needs_another_registration(self) -> None:
        fault = self.home / "fault"
        fault.write_text("expired-grant")
        rejected = self.setup(success=False)
        self.assertEqual("worker-account", rejected["blocker"])
        self.assertFalse(list(self.home.glob("aw-*")))
        fault.unlink()
        observed = self.setup()
        self.assertEqual("observed", observed["state"])
        self.assertNotEqual(rejected["execution"], observed["execution"])
        self.assertEqual(2, len(set((self.home / "worker-jobs").read_text().splitlines())))

    def test_rotation_and_fresh_temporary_registration(self) -> None:
        self.setup("--plan")
        self.env["AGENTWORKS_WORKER_CLIENT_SECRET"] = "sensitive-rotated"
        self.assertEqual("worker-account", self.setup("--plan", success=False)["blocker"])
        (self.home / "fault").write_text("rotated")
        self.assertEqual("observed", self.setup()["state"])
        for path in (self.home / "worker-jobs").read_text().splitlines():
            self.assertFalse(Path(path).exists())
        self.assertNotIn("sensitive", (self.home / "history").read_text())
        self.assertNotIn("sensitive", self.baseline.read_text())

    def test_existing_dedicated_workspace_needs_explicit_review(self) -> None:
        self.absent()
        (self.home / "no-workspace").unlink()
        (self.home / "fault").write_text("unlabelled")
        preview = self.setup("--plan")
        self.assertEqual("workspace-adoption", preview["first_incomplete"])
        self.assertEqual("adoption", self.setup("--apps-reviewed", success=False)["blocker"])
        self.assertFalse((self.home / "repo.json").exists())
        self.assertEqual(
            "observed", self.setup("--apps-reviewed", "--adopt", preview["approval"])["state"]
        )
        self.assertEqual("observed", self.setup()["state"])
        calls = [json.loads(line) for line in (self.home / "history").read_text().splitlines()]
        self.assertFalse(any("workspace" in c and ("create" in c or "add" in c) for c in calls))

    def test_gateway_waits_for_effective_membership_preserving_personal_state(self) -> None:
        self.absent()
        personal = self.home / "personal-sandbox"
        personal.write_text("unpublished")
        (self.home / "fault").write_text("membership")
        pending = self.setup(
            "--apps-reviewed", "--registry", "registry.test/dev/worker", success=False
        )
        self.assertEqual(("propagation", "wait"), (pending["blocker"], pending["action"]))
        self.assertNotIn("import", (self.home / "history").read_text())
        (self.home / "fault").unlink()
        self.assertEqual("observed", self.setup()["state"])
        history = (self.home / "history").read_text()
        self.assertEqual(1, history.count('"workspace", "create"'))
        self.assertEqual(1, history.count('"member", "add"'))
        self.assertEqual("unpublished", personal.read_text())

    def test_workspace_writes_recover_without_duplicating_or_adopting(self) -> None:
        self.absent()
        fault = self.home / "fault"
        fault.write_text("workspace-lost")
        self.assertEqual("workspace", self.setup("--apps-reviewed", success=False)["blocker"])
        fault.write_text("membership-lost")
        self.assertEqual("workspace", self.setup(success=False)["blocker"])
        fault.unlink()
        self.assertEqual("observed", self.setup()["state"])
        self.assertEqual("observed", self.setup()["state"])
        calls = [json.loads(line) for line in (self.home / "history").read_text().splitlines()]
        self.assertEqual(1, sum("workspace" in c and "create" in c for c in calls))
        self.assertEqual(1, sum("member" in c and "add" in c for c in calls))
        self.assertNotIn("sensitive", self.baseline.read_text())

    def test_private_image_build_and_reuse(self) -> None:
        self.absent()
        (self.home / "fault").write_text("no-workspace")
        registry_fixture.publish(self.home, "0.981.2", "c" * 64)
        (self.home / ".env").write_text("sensitive")
        (self.home / "id_rsa").write_text("sensitive")
        selection = ["--registry", "registry.test/dev/worker", "--apps-reviewed"]
        plan = self.setup("--plan", *selection)
        self.assertEqual("build", plan["steps"]["image"])
        self.assertFalse((self.home / "builds").exists())
        first = self.setup(*selection)
        self.assertEqual("codex-cli 0.981.2", first["proof"]["worker"]["codex"])
        builds = [c for c in self.requests() if c[:3] == ["docker", "buildx", "build"]]
        (build,) = builds
        self.assertIn("CODEX_VERSION=0.981.2", build)
        self.assertIn("CODEX_SHA256=" + "c" * 64, build)
        image = first["proof"]["worker"]["image"]
        self.assertRegex(image, r"^registry.test/dev/worker@sha256:[a-f0-9]{64}$")
        self.assertEqual(image, self.setup()["proof"]["worker"]["image"])
        self.assertEqual(1, len((self.home / "builds").read_text().splitlines()))
        self.assertEqual(
            "registry", self.setup("--registry", "registry.test/dev/new", success=False)["blocker"]
        )

        prior = len(self.requests())
        self.env["AGENTWORKS_WORKER_BASE"] = "registry.test/dev/other"
        (self.home / "latest.json").write_text("sensitive")
        result = self.setup("--plan", success=False)
        self.assertEqual("codex-release", result["blocker"])
        for detail in ("Codex", "curl", "GitHub", "SHA-256"):
            self.assertIn(detail, result["next_action"])
        self.assertFalse(any(c[0] == "docker" for c in self.requests()[prior:]))

    def test_worker_services(self) -> None:
        data = self.setup("--jira-project", "LAB")
        proof = data["proof"]
        self.assertEqual("observed", data["capabilities"]["jira"])
        self.assertEqual("observed", data["capabilities"]["project"])
        self.assertEqual("pending", data["capabilities"]["jira_write"])
        self.assertEqual("LAB", proof["project"])
        self.assertEqual("jira.get_projects", proof["mcp"])
        self.assertEqual("verified", proof["shell"])
        self.assertEqual(expected_inputs()["worker"], proof["worker"]["skills"])
        self.assertEqual(expected_inputs()["files"], proof["worker"]["files"])
        self.assertEqual("read", proof["worker"]["permissions"]["jira"])
        self.assertNotIn("sensitive", json.dumps(data))

    def test_missing_registration_and_service_denials(self) -> None:
        self.assertEqual(
            "arguments", self.setup("--jira-user", "sensitive", success=False)["blocker"]
        )
        for fault, reason in (
            ("wrong-codex", "worker"),
            ("disabled-mcp", "registration"),
            ("expired", "jira-auth"),
            ("denied-project", "project"),
            ("files", "worker"),
            ("egress", "worker"),
            ("wrong-tools", "worker"),
            ("gh-network", "network"),
            ("gh-expired", "authentication"),
        ):
            with self.subTest(fault=fault):
                (self.home / "fault").write_text(fault)
                data = self.setup("--jira-project", "LAB", success=False)
                self.assertEqual(reason, data["blocker"])
                self.assertEqual("removed", data["cleanup"]["access"])
                if fault == "wrong-codex":
                    self.assertFalse(any("codex" in c for c in self.requests()))
                if reason == "project":
                    self.assertEqual("observed", data["capabilities"]["jira"])
                    self.assertEqual("pending", data["capabilities"]["project"])
        self.assertFalse((self.home / "issues.json").exists())

    def test_registry_and_sandbox_policy(self) -> None:
        for fault, reason in (
            ("public-image", "registry"),
            ("push-login", "registry"),
            ("push-grant", "pull"),
            ("digest-change", "registry"),
        ):
            with self.subTest(fault=fault):
                changed = {
                    "public-image": dict(visibility="public"),
                    "push-login": dict(docker_push="denied"),
                    "push-grant": dict(gateway_permissions=["pull", "push"]),
                }
                registry_fixture.approve(self.home, self.env, self.config, **changed.get(fault, {}))
                (self.home / "fault").write_text(fault)
                self.assertEqual(reason, self.setup(success=False)["blocker"])
        self.assertFalse((self.checkout / "requests").exists())
        (self.home / "fault").unlink()
        self.assertEqual("isolation", self.setup("--openshell-only", success=False)["blocker"])
        self.assertEqual("both", self.setup()["proof"]["worker"]["sandbox"])
        self.assertEqual("isolation", self.setup("--openshell-only", success=False)["blocker"])

    def test_managed_runtime_upgrade_registers_new_release_after_verifying_old(self) -> None:
        import shutil

        first = self.setup()
        alternate = self.home / "next"
        for path in ("bin", "skills", "automation"):
            shutil.copytree(ROOT / path, alternate / path)
        with (alternate / "automation/agentworks/delivery.py").open("a") as runtime:
            runtime.write("\n# Next release\n")

        def upgrade(*args: str, success: bool = True) -> SetupResult:
            result = subprocess.run(
                [alternate / "bin/agentworks", "setup", "--json", *args],
                env=self.env,
                cwd=self.home,
                text=True,
                capture_output=True,
            )
            self.assertEqual(success, result.returncode == 0, result.stdout)
            return json.loads(result.stdout)

        registered = self.home / "registered"
        self.assertEqual(["agentworks/delivery.py"], list(upgrade("--plan")["changes"]))
        self.assertEqual(first["release"], json.loads(registered.read_bytes())["release"])
        installed = self.checkout / "agentworks/delivery.py"
        original = installed.read_bytes()
        installed.write_bytes(original + b"# Hand edit")
        self.assertEqual("conflict", upgrade(success=False)["blocker"])
        installed.write_bytes(original)
        next_release = upgrade()
        self.assertNotEqual(first["release"], next_release["release"])
        self.assertEqual(next_release["release"], json.loads(registered.read_bytes())["release"])
        self.assertEqual(next_release["proof"], upgrade()["proof"])
        self.assertEqual(
            first["proof"],
            json.loads((self.checkout / "setup" / (first["execution"] + ".json")).read_bytes())[
                "proof"
            ],
        )

    def test_build_input_change_keeps_previous_digest(self) -> None:
        import shutil

        registry_fixture.publish(self.home, "0.982.0", "a" * 64)
        first = self.setup()
        self.assertEqual(self.config["image"], first["proof"]["worker"]["image"])
        self.assertEqual(self.config["codex"], first["proof"]["worker"]["codex"])
        self.assertFalse(any(c[0] == "curl" for c in self.requests()))
        alternate = self.home / "next"
        for path in ("bin", "skills", "automation"):
            shutil.copytree(ROOT / path, alternate / path)
        with (alternate / "automation/worker/Dockerfile").open("a") as dockerfile:
            dockerfile.write("\nLABEL release=next\n")
        result = subprocess.run(
            [alternate / "bin/agentworks", "setup", "--json"],
            env=self.env,
            cwd=self.home,
            text=True,
            capture_output=True,
        )
        self.assertEqual(0, result.returncode, result.stdout)
        worker = json.loads(result.stdout)["proof"]["worker"]
        self.assertEqual("codex-cli 0.982.0", worker["codex"])
        next_image = worker["image"]
        previous = first["proof"]["worker"]["image"]
        self.assertNotEqual(previous, next_image)
        self.assertIn(previous.split("@")[1], (self.home / "registry").read_text())
        self.assertEqual(
            first["proof"],
            json.loads((self.checkout / "setup" / (first["execution"] + ".json")).read_bytes())[
                "proof"
            ],
        )
