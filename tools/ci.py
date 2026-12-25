"""Run one reviewed group in a disposable CI checkout."""

import argparse
import json
import shlex
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from tools.verification import redirected

# Keep these explicit. The Invoke registry also contains private checks.
COMPATIBILITY = (
    "tests.test_selection.Selection.test_exact_only",
    "tests.test_organization.Organization.test_confirm_pin",
    "tests.test_organization.Organization.test_rebuild",
    "tests.test_imports.Imports.test_regeneration",
    "tests.test_imports.Imports.test_distribution",
    "tests.test_entries.Entries.test_routing",
    "tests.test_entries.Entries.test_onboarding",
    "tests.test_entries.Entries.test_advice",
    "tests.agentworks.test_verifier.Selection.test_bound_inputs",
    "tests.agentworks.test_verifier.Selection.test_batch",
    "tests.agentworks.test_verifier.Selection.test_exact_check",
    "tests.agentworks.test_timing.Timing.test_disposable_copies",
    "tests.agentworks.test_timing.Timing.test_compatible_observations",
    "tests.agentworks.test_timing.Timing.test_narrow_selections",
    "tests.test_delivery_boundaries.Boundaries.test_declined_publication",
    "tests.test_delivery_boundaries.Boundaries.test_validation_replay",
    "tests.test_delivery_boundaries.Boundaries.test_denied_transfer",
    "tests.test_routing.Routing.test_playground",
    "tests.test_routing.Routing.test_worker_integrity",
)
SIMULATIONS = (
    "test_factory.Factory.test_plan_required_before_any_request",
    "test_delivery.Delivery.test_clean_review_waits_for_two_isolated_workers_on_the_published_commit",
    "test_roles.Roles.test_scripts_cannot_borrow_coding_or_reviewer_authority",
    "test_transfer.Transfer.test_publisher_receives_only_the_verified_commit_after_restart",
    "test_transfer.Transfer.test_retry_waits_for_failed_publisher_cleanup",
    "test_transfer.Transfer.test_retry_waits_for_the_review_reply_even_without_a_publisher",
    "test_checks.Checks.test_auto_merge_keeps_draft_and_ends_watch",
)
PYTEST = {
    "tests": ("tests/unit", "tests/fast"),
    "connected": ("tests/connected",),
    "installation": ("tests/infra/test_installation.py",),
    "github": ("tests/infra/test_local_github.py",),
    "worker": ("tests/infra/worker_offline.py",),
}


def invoke(*cases: str) -> list[str]:
    if not cases:
        raise ValueError("Select at least one case")
    return ["invoke", "test", *(arg for case in cases for arg in ("--case", case))]


def quarantine() -> dict[str, dict[str, str]]:
    root = Path("tests/quarantine")
    manifest = root / "registry.toml"
    if redirected(manifest):
        raise ValueError("Unexpected redirected quarantine registry")
    registry = tomllib.loads(manifest.read_text())
    files = {f.name for f in root.glob("test_*.py")}
    if files != registry.keys():
        raise ValueError("Quarantine files and registry differ")
    required = {"owner", "reason", "remove_when", "replacement"}
    for record in registry.values():
        if record.keys() != required or not all(
            isinstance(record[key], str) and record[key].strip() for key in required
        ):
            raise ValueError("Incomplete quarantine entry")
    return registry


def main() -> int:
    groups = {
        "lint": [["invoke", "lint"], invoke("tests.test_imports.Imports.test_lint_scope")],
        "compatibility": [invoke(*COMPATIBILITY)],
        "simulations": [invoke(*SIMULATIONS)],
        "activation": [invoke("tests.test_install.Install.test_interrupted_activation")],
    }
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("group", choices=[*groups, *PYTEST, "quarantine"])
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    group = args.group
    records = quarantine() if group in {"tests", "quarantine"} else {}
    proof = None
    if group == "quarantine":
        if not records:
            print("No quarantined checks")
            return 0
        for name, entry in records.items():
            print(name, entry, flush=True)
        paths = tuple(f"tests/quarantine/{name}" for name in records)
    elif group in PYTEST:
        paths = PYTEST[group]
    else:
        paths = ()
    if paths:
        if not args.preview:
            for name in paths:
                target = Path(name)
                if redirected(target) or not target.exists():
                    parser.error(f"Missing or redirected requirement {name}")
        proof = (
            "<new-private-directory>" if args.preview else str(Path(tempfile.mkdtemp()) / "proof")
        )
        groups[group] = [
            [
                "tools.verification",
                "--clean",
                "--evidence",
                proof,
                *(arg for path in paths for arg in ("--require", path)),
            ]
        ]

    with tempfile.TemporaryDirectory() as home:
        env = {
            "HOME": home,
            "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }
        if group == "activation":
            print("Using a synthetic Codex plugin client for activation", flush=True)
            if not args.preview:
                from tests.infra.codex_plugin import plugin_bin

                env["PATH"] = f"{plugin_bin(Path(home))}:{env['PATH']}"
        for command in groups[group]:
            prefix = ["unshare", "-nr"] if group in {"activation", "worker"} else []
            cmd = [*prefix, sys.executable, "-m", *command]
            print(shlex.join(cmd), flush=True)
            if not args.preview and (code := subprocess.run(cmd, env=env).returncode):
                return code
    if proof and not args.preview:
        report = json.loads((Path(proof) / "report.json").read_text())
        if report["state"] != "passed":
            raise ValueError("Missing pass for required checks")
        if group == "tests":
            passed = {case.split()[0] for case in report["expected"]}
            for name, entry in records.items():
                if entry["replacement"] not in passed:
                    raise ValueError(f"Missing quarantine replacement for {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
