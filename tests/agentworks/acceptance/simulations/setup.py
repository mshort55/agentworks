"""Review controlled setup observations after the disposable installation is gone."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .proof import effects, faults, inventory_digest, outputs, runs, status

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


def read_only(call: JsonObject) -> bool:
    writes = {
        "workspace create",
        "workspace member add",
        "profile import",
        "provider create",
        "sandbox create",
        "gateway select",
        "login",
        "dispatch",
        "exec",
    }
    return call["before"] == call["after"] and not any(
        op[0] in {"PUT", "POST", "PATCH", "DELETE"} or op[1] in writes for op in call["operations"]
    )


def source_writes(call: JsonObject) -> bool:
    return any(
        op[0] in ("PUT", "POST", "PATCH", "DELETE")
        and not op[1].startswith("repos/dev/agentworks-actions/")
        for op in call["operations"]
    )


def resource(action: list[str | bool | list[str] | None]) -> str:
    name = action[4]
    if not isinstance(name, str):
        raise ValueError("Expected a resource name")
    return name


def tools(case: JsonObject) -> list[str]:
    return [resource(op) for op in actions(case, "sandbox exec")]


def refused(case: JsonObject) -> bool:
    return (
        outputs(case)[0]["blocker"] == "workflow"
        and case["final"]["job"] is not None
        and not case["final"]["registrations"]
        and not actions(case, "sandbox create")
    )


def no_resumption(case: JsonObject) -> bool:
    (call,) = case["calls"]
    start = call["offset"]
    if case["operations"][start : start + len(call["operations"])] != call["operations"]:
        return False
    later = case["operations"][start + len(call["operations"]) :]
    return any(op[0] == "GET" and "/actions/runs/" in op[1] for op in later) and not any(
        op[0] == "openshell" for op in later
    )


def owned(case: JsonObject, result: JsonObject) -> bool:
    proof = result["proof"]
    name = proof["sandbox"]
    saved = case["saved"][f"checkout/sandboxes/{name}.json"]
    receipt = case["saved"][f"checkout/setup/{result['execution']}.json"]
    (create,) = actions(case, "sandbox create")
    return (
        receipt["proof"] == proof
        and proof["release"] == result["release"]
        and bool(re.fullmatch(r"aw-[0-9a-f]{16}", name))
        and bool(saved["id"])
        and saved["name"] == proof["worker"]["name"] == name
        and saved["execution"] == proof["execution"] == result["execution"]
        and saved["image"] == proof["worker"]["image"]
        and create[4:] == [name, True, ["github-read", "jira-read", "openai"]]
        and proof["commands"]
        == ["gh api user --jq .login", "gh api repos/team/app --jq .full_name"]
        and proof["login"] == "dev"
        and proof["repository"] == "team/app"
        and "codex" in tools(case)
        and receipt["cleanup"]
        == result["cleanup"]
        == dict(access="removed", registration="removed", sandbox="removed")
        and not case["final"]["remaining"]
        and not case["final"]["sandboxes"]
        and len(actions(case, "sandbox delete")) == 1
    )


def actions(case: JsonObject, verb: str) -> list[list[str | bool | list[str] | None]]:
    return [op for op in case["operations"] if op[:2] == ["openshell", verb]]


def providers(case: JsonObject) -> bool:
    return len(actions(case, "profile import")) == 3 and sorted(
        resource(op) for op in actions(case, "provider create")
    ) == ["github-read", "github-write", "jira-read", "jira-write", "openai"]


def attachment(case: JsonObject) -> bool:
    return (
        len(actions(case, "sandbox provider attach"))
        == len(actions(case, "sandbox provider detach"))
        == 1
        and case["canary"]
        == [
            ["absent", 77, "NetworkPolicyDenied"],
            ["placeholder", 0, "dev"],
            ["placeholder", 1, "HTTP 403"],
            ["absent", 77, "NetworkPolicyDenied"],
        ]
        and not case["final"]["sandboxes"]
    )


def verify(name: str, cases: list[JsonObject]) -> bool | None:
    v = cases[0]
    calls = outputs(v)
    if name == "provider.management":
        _, edits, canary, reuse = cases
        return (
            providers(v)
            and calls[0]["state"] == "observed"
            and edits["canary"]
            == [["profile", 1, "PermissionDenied"], ["provider", 1, "PermissionDenied"]]
            and edits["calls"][0]["before"]["providers"] == edits["final"]["providers"]
            and attachment(canary)
            and faults(reuse)
            == dict.fromkeys(
                (
                    "unrelated-provider",
                    "wrong-owner",
                    "changed-credential",
                    "changed-provider",
                    "changed-profile",
                    "invalid-version",
                    "wrong-key",
                ),
                "providers",
            )
        )
    if name == "gateway.selection":
        _, alternate, rejected = cases
        expected = {
            "no-gateway": "gateway",
            "duplicate": "gateway",
            "malformed": "gateway",
            "unexpected-endpoint": "gateway",
            "wrong-subject": "gateway-identity",
            "wrong-role": "gateway-identity",
            "wrong-version": "gateway-version",
        }
        return (
            all(
                actions(c, "gateway info") == [["openshell", "gateway info", alias, workspace]]
                and outputs(c)[0]["steps"]["gateway"] == "verified"
                and outputs(c)[0]["expected"]["worker"] == "ci-dev"
                for c, alias, workspace in (
                    (v, "agentworks", "agentworks"),
                    (alternate, "office", "delivery"),
                )
            )
            and faults(rejected) == expected
            and [r["blocker"] for r in outputs(rejected)[7:]]
            == ["gateway"] * 3 + ["gateway-identity"]
            and all(
                c["before"] == c["after"] and c["after"]["active"] == "personal"
                for case in cases
                for c in case["calls"]
            )
        )
    if name == "setup.cli":
        install, reuse, upgrade, updated, invalid, wrong = v["calls"]
        planning, unavailable = outputs(cases[1])
        pin = install["before"]["artifact"]
        return (
            planning["steps"]["cli"] == "install"
            and unavailable["blocker"] == "cli-engine"
            and all(c["before"] == c["after"] for c in cases[1]["calls"])
            and calls[0]["cli_version"] == "v0.1.12-rhaiv.3"
            and [r["steps"]["cli"] for r in calls[:4]]
            == ["installed", "reuse", "upgrade", "upgraded"]
            and pin == install["after"]["cli"] == reuse["after"]["cli"] == updated["after"]["cli"]
            and reuse["after"]["created"] == 1
            and upgrade["before"] == upgrade["after"]
            and upgrade["after"]["cli"] != pin
            and not invalid["after"]["executed"]
            and all(
                c["output"]["blocker"] == "cli-build" and c["after"]["cli"] == pin
                for c in (invalid, wrong)
            )
            and v["final"]["created"] == v["final"]["removed"] == 4
        )
    if name == "setup.preview":
        terminal, skill = v["calls"]
        fresh, saved = cases[1:]
        before, probe, later, corrupt = outputs(saved)
        previews = [c for case in cases for c in case["calls"] if "--plan" in c["args"]]
        return (
            terminal["command"] == "setup"
            and skill["command"] == "invoke_skill"
            and terminal["output"] == skill["output"]
            and terminal["operations"] == skill["operations"]
            and bool(terminal["operations"])
            and len(previews) == 6
            and all(read_only(c) for c in previews)
            and faults(fresh)
            == {"login": "login", "scope": "grants", "worker-expired": "worker-account"}
            and "--apps-reviewed" in outputs(fresh)[0]["next_action"]
            and not fresh["final"]["baseline"]
            and before["state"] == "planned"
            and probe["proof"] == later["proof"]
            and probe["proof"]["login"] == "dev"
            and corrupt["blocker"] == "evidence"
        )
    if name == "workspace.access":
        _, roles, membership = cases
        return (
            faults(v) == {"interceptor": "admission", "wrong-control": "admission"}
            and calls[-1]["state"] == "planned"
            and calls[-1]["steps"]["membership"] == "verified"
            and [op[3] for op in actions(v["calls"][-1], "sandbox list")] == ["agentworks", "other"]
            and calls[-1]["resources"]["denied_workspace_id"] == "outside"
            and faults(roles)
            == dict.fromkeys(
                ("worker-admin", "worker-unknown", "worker-extra", "worker-expired"),
                "worker-account",
            )
            and faults(membership)
            == {
                "missing-control": "workspace",
                "same-id": "workspace",
                "wrong-workspace": "workspace",
                "shared": "admission",
                "not-found": "admission",
                "network": "network",
                "unavailable": "admission",
                "login-failed": "worker-account",
                "generic-denial": "admission",
                "unexpected-member": "sharing",
                "indirect": "sharing",
                "indirect-visible": "sharing",
                "admin-member": "sharing",
                "duplicate-members": "sharing",
                "partial-members": "workspace",
                "lost-target": "admission",
                "other-access": "sharing",
            }
            and all(read_only(c) for variant in cases for c in variant["calls"])
        )
    if name == "setup.resume":
        _, workspace, profiles = cases
        return (
            v["operations"].count(["POST", "user/repos"]) == 1
            and faults(v)["lost-create"] == faults(v)["interrupted-install"] == "installation"
            and faults(v)["changed-pending-image"] == "registry"
            and calls[-1]["state"] == "observed"
            and len(v["final"]["requests"]) == 1
            and faults(workspace) == {"workspace-lost": "workspace", "membership-lost": "workspace"}
            and len(actions(workspace, "workspace create"))
            == len(actions(workspace, "workspace member add"))
            == 1
            and outputs(workspace)[2]["execution"] == outputs(workspace)[3]["execution"]
            and faults(profiles) == {"lost-import": "providers", "lost-provider": "providers"}
            and providers(profiles)
            and all(case["final"]["registrations"] == 1 for case in cases)
        )
    if name == "setup.adopt":
        _, active, workspace, unrelated = cases
        edit, apps, preview, wrong, accepted, later, conflict = calls
        last = v["calls"][-1]
        work = outputs(workspace)
        return (
            edit["blocker"] == conflict["blocker"] == "conflict"
            and apps["blocker"] == "apps"
            and preview["first_incomplete"] == wrong["blocker"] == "adoption"
            and list(preview["changes"]) == ["agentworks/cli.py"]
            and v["calls"][4]["args"] == ["--apps-reviewed", "--adopt", preview["approval"]]
            and accepted["state"] == "observed"
            and accepted["execution"] == later["execution"]
            and last["before"] == last["after"]
            and last["after"]["managed"] != v["calls"][4]["after"]["managed"]
            and last["after"]["notes"] == v["calls"][0]["before"]["notes"] is not None
            and outputs(active)[0]["blocker"] == "active"
            and read_only(active["calls"][0])
            and work[0]["first_incomplete"] == "workspace-adoption"
            and work[1]["blocker"] == "adoption"
            and work[2]["execution"] == work[3]["execution"]
            and not actions(workspace, "workspace create")
            and all(
                c["output"]["state"] == "blocked" and read_only(c) for c in unrelated["calls"][:12]
            )
        )
    if name == "sandbox.lifecycle":
        _, broken, damaged, collision, timeout = cases
        (upload,) = actions(v, "sandbox upload")
        (download,) = actions(v, "sandbox download")
        previous = outputs(collision)[0]
        failed, recovered = outputs(timeout)
        return (
            owned(v, calls[0])
            and upload[4] == download[4]
            and bool(re.fullmatch(r"/sandbox/[a-f0-9]{32}\.json", resource(upload)))
            and faults(broken)
            == dict.fromkeys(
                (
                    "wrong-directory",
                    "stdin-dropped",
                    "exit-lost",
                    "missing-placeholder",
                    "plaintext",
                ),
                "worker",
            )
            and all(
                actions(c, "sandbox exec") and not actions(c, "sandbox upload")
                for c in broken["calls"]
            )
            and faults(damaged)
            == dict.fromkeys(("ignored-upload", "damaged-upload", "damaged-download"), "worker")
            and all(
                actions(c, "sandbox upload") and "codex" not in tools(c) for c in damaged["calls"]
            )
            and previous["blocker"] == "worker"
            and previous["cleanup"]["sandbox"] == "unused"
            and collision["final"]["sandboxes"] == [previous["proof"]["sandbox"]]
            and not any(
                actions(collision, "sandbox " + verb) for verb in ("exec", "create", "delete")
            )
            and failed["blocker"] == "worker"
            and failed["cleanup"]["sandbox"] == "removed"
            and not actions(timeout["calls"][0], "sandbox exec")
            and owned(timeout, recovered)
            and all(not case["final"]["sandboxes"] for case in (v, broken, damaged, timeout))
        )
    if name == "sandbox.policy":
        _, changed, canary = cases
        verbs = [op[1] for op in v["operations"] if op[0] == "openshell"]
        checks = verbs[verbs.index("sandbox create") : verbs.index("sandbox exec")]
        return (
            owned(v, calls[0])
            and "sandbox provider list" in checks
            and checks.count("policy get") == 2
            and {resource(op) for op in actions(v, "policy get")} == {"--base", "--full"}
            and faults(changed)
            == dict.fromkeys(
                (
                    "extra-provider",
                    "duplicate-provider",
                    "missing-provider-page",
                    "admission-drift",
                    "overridden-policy",
                    "invalid-policy-version",
                    "composed-policy-drift",
                ),
                "worker",
            )
            and all(actions(c, "sandbox create") and not tools(c) for c in changed["calls"])
            and attachment(canary)
        )
    if name == "worker.image":
        _, registry, rebuild, drift = cases
        worker = calls[1]["proof"]["worker"]
        return (
            calls[0]["steps"]["image"] == "build"
            and v["final"]["builds"] == 1
            and worker == calls[2]["proof"]["worker"]
            and worker["image"].split("@")[1] in v["digests"]
            and worker["tools"]
            == {
                "git": "2.47.3",
                "gh": "2.100.0",
                "python": "3.12.16",
                "node": "24.21.0",
                "jira": "0.3.0",
            }
            and worker["codex"] == "codex-cli 0.981.2"
            and inventory_digest(worker["skills"], worker["files"]) == v["expected_worker"]
            and worker["bindings"]["jira"]["command"] == "/opt/jira/bin/python"
            and worker["permissions"]["protected"] == "read"
            and worker["sandbox"] == "both"
            and worker["policy"] == calls[1]["proof"]["scope"]["policy"]
            and len(worker["policy"]) == 64
            and len(set(rebuild["digests"])) == 2
            and {
                "public-image": "registry",
                "push-grant": "pull",
                "digest-change": "registry",
            }.items()
            <= faults(registry).items()
            and dict.fromkeys(("wrong-tools", "wrong-codex", "files", "egress"), "worker").items()
            <= faults(drift).items()
            and all("codex" not in tools(c) for c in drift["calls"] if c["fault"] == "wrong-codex")
        )
    if name == "worker.services":
        _, mcp, failures = cases
        proof = calls[0]["proof"]
        return (
            owned(v, calls[0])
            and proof["project"] == "LAB"
            and proof["mcp"] == "jira.get_projects"
            and proof["shell"] == "verified"
            and calls[0]["capabilities"]["jira_write"] == "pending"
            and {
                "disabled-mcp": "registration",
                "expired": "jira-auth",
                "denied-project": "project",
                "gh-network": "network",
                "gh-expired": "authentication",
                "wrong-tools": "worker",
            }.items()
            <= faults(mcp).items()
            and faults(failures)
            == {
                "account": "identity",
                "destination": "destination",
                "prose": "evidence",
                "startup": "startup",
                "denied": "worker-account",
                "network": "network",
                "shared": "admission",
                "principal": "worker-account",
                "image": "worker",
            }
            and all(
                not actions(c, "sandbox create")
                for c in failures["calls"]
                if c["fault"] in ("denied", "network", "shared", "principal")
            )
            and all(
                not c["after"]["writes"] and not source_writes(c)
                for case in cases
                for c in case["calls"]
            )
        )
    if name == "jobs.policy":
        job = v["final"]["job"]
        rejected = {case["calls"][0]["fault"]: case["final"]["job"] for case in cases[1:]}
        return (
            owned(v, calls[0])
            and job["head_sha"] == calls[0]["proof"]["revision"]
            and job["actor"] == job["triggering_actor"] == dict(login="dev", id=11)
            and job["repository"]["id"] == 22
            and job["head_branch"] == "main"
            and job["event"] == "push"
            and job["path"] == ".github/workflows/agentworks.yml"
            and calls[0]["proof"]["attempt"] == f"{job['id']}/attempts/{job['run_attempt']}"
            and all(refused(case) for case in cases[1:])
            and rejected["stale"]["run_attempt"] == 2
            and rejected["wrong-actor"]["actor"]["id"] != 11
            and rejected["wrong-repo"]["repository"]["id"] != 22
            and rejected["wrong-ref"]["head_branch"] != "main"
            and rejected["wrong-workflow"]["path"] != job["path"]
            and rejected["event"]["event"] != "push"
            and rejected["revision"]["head_sha"] == "f" * 40
            and {"request", "snapshot"} <= rejected.keys()
        )
    if name == "jobs.retry":
        _, edited, writer, watch, recovery = cases
        return (
            all(refused(c) for c in (v, edited))
            and v["final"]["job"]["triggering_actor"]["id"] != 11
            and "writer" in writer["calls"][-1]["output"]
            and not writer["final"]["registrations"]
            and runs(watch)[0]["execution"] == "e" * 32
            and runs(watch)[0]["watch_due"] == 9999999999
            and runs(recovery)[0]["status"] == "running"
            and all(no_resumption(c) for c in (watch, recovery))
        )
    if name == "worker.roles":
        _, readers = cases
        stages = {"validate", "implement", "verify", "Spec", "Standards"}
        attempts = [e for e in v["events"] if e["operation"] == "denied"]
        routes = {op[4]: op[6] for op in actions(v, "sandbox create") if op[5]}
        tasks = {w["stage"]: w for w in readers["workers"]}
        workers = {p["stage"]: p["worker"] for p in v["pins"]}
        return (
            effects(v, push=1, create=1)
            and not v["writers"]
            and all(
                {e["action"] for e in attempts if e["stage"] == stage}
                == {"push", "jira", "network", "protected", "sibling", "provider"}
                and {
                    e["provider"]
                    for e in attempts
                    if e["stage"] == stage and e["action"] == "provider"
                }
                == {"github-write", "jira-write"}
                and set(tasks[stage]["jira_tools"])
                == {"get_issue", "get_projects", "search_issues"}
                and routes[workers[stage]["name"]]
                == sorted(workers[stage]["providers"])
                == ["github-read", "jira-read", "openai"]
                for stage in stages
            )
            and {"wrong-issue", "late-push", "wrong-branch"} <= {e["action"] for e in attempts}
        )
    if name == "worker.handoff":
        _, transfer, denied, unsigned, remote, recovered = cases
        (run,) = runs(v)
        (sent,) = [e for e in v["events"] if e["operation"] == "transfer"]
        draft = v["saved"]["draft.json"]
        return (
            sent["bare"]
            and sent["sandbox"] != run["sandbox"]
            and sent["tested"] == draft["head"] == run["verification"]["tested"]
            and draft["push_target"] == "dev/app"
            and draft["destination"] == "team/app"
            and effects(v, push=1, **{"draft-open": 1, "stop-source": 2})
            and all(
                not c["writers"] and runs(c)[0]["sandbox"] in c["retained"]
                for c in (transfer, denied)
            )
            and all(
                effects(c, push=0) and runs(c)[0]["status"] == "failed"
                for c in (transfer, denied, unsigned, remote)
            )
            and "verify-commit" in runs(unsigned)[0]["error"]
            and effects(recovered, draft=2, push=1, **{"draft-open": 1})
            and recovered["saved"]["draft.json"]["head"]
            == runs(recovered)[0]["verification"]["tested"]
        )
    if name == "readiness.drift":
        _, rotation, destination, unverified = cases
        initial, *invalid, stale, renewed = outputs(rotation)
        scope = initial["proof"]["scope"]
        return (
            calls[1]["capabilities"]["delivery"] == "blocked"
            and calls[1]["capabilities"]["validation"] == "available"
            and calls[1]["checks"]["publisher"]["status"] == "blocked"
            and all(
                result["checks"][key]["status"] == "stale"
                and result["capabilities"]["validation"] == "blocked"
                for key, result in zip(("gateway", "workflow", "read-only"), calls[2:], strict=True)
            )
            and faults(unverified)
            == dict.fromkeys(
                (
                    "stale-readback",
                    "missing-proof",
                    "proof-digest",
                    "wrong-readback",
                    "self-reviewed",
                ),
                "qualification",
            )
            and all(c["capabilities"]["validation"] == "blocked" for c in outputs(unverified))
            and not unverified["final"]["registrations"]
            and not unverified["final"]["requests"]
            and faults(rotation)
            == dict.fromkeys(
                (
                    "expired-account",
                    "other-image",
                    "stale-provider",
                    "network-denial",
                    "same-observer",
                ),
                "qualification",
            )
            and all(r["capabilities"]["delivery"] == "blocked" for r in invalid)
            and scope["target"] == "team/app"
            and scope["principal"] == "ci-dev"
            and scope["workspace_id"] == "inside"
            and scope["generation"] == 1
            and renewed["proof"]["scope"]["generation"] == 2
            and stale["reason"] == "stale"
            and initial["attempt"] != renewed["attempt"]
            and renewed["capabilities"]["delivery"] == "pending"
            and "grant" in status(destination)[0]["error"]
            and "jira.json" not in destination["calls"][-2]["after"]["writes"]
            and effects(destination, create=1, push=1)
            and runs(destination)[0]["stage"] == "checks"
        )
    if name == "readiness.cleanup":
        _, stopped, unknown, writer = cases
        prior, waiting, blocked, preview, replacement, replay = outputs(stopped)
        job = stopped["calls"][2]["before"]["job"]
        interrupted, ready = status(writer)
        return (
            all(
                c["output"]["blocker"] == "cleanup"
                and c["after"]["sandboxes"] == [calls[0]["proof"]["sandbox"]]
                for c in v["calls"][:3]
            )
            and calls[-1]["state"] == "observed"
            and v["final"]["registrations"] == 1
            and calls[-1]["cleanup"]
            == dict(access="removed", registration="removed", sandbox="removed")
            and not v["final"]["sandboxes"]
            and not v["final"]["remaining"]
            and waiting["state"] == "pending"
            and job["status"] == "completed"
            and job["conclusion"] == "cancelled"
            and blocked["blocker"] == "cleanup"
            and preview["action"] == "command"
            and prior["execution"] != replacement["execution"] == replay["execution"]
            and stopped["final"]["registrations"] == 2
            and not stopped["final"]["remaining"]
            and [c["blocker"] for c in outputs(unknown)[1:]] == ["cleanup", "cleanup"]
            and unknown["final"]["registrations"] == 1
            and "expired" in interrupted["error"]
            and ready["stage"] == "checks"
            and not writer["writers"]
            and effects(writer, create=1, push=1)
        )
    if name == "readiness.renewal":
        _, expired, rotation, retry, offline = cases
        report = calls[-1]
        first, second = report["jobs"]
        usage = [r for k, r in v["saved"].items() if k.startswith("checkout/usage/")]
        retained, failed, resumed, recovered = outputs(retry)
        progress = outputs(offline)
        observed = progress[-1]["offline_observation"]
        probe = progress[-1]["jobs"][1]
        return (
            first["attempt"].split("/")[0] != second["attempt"].split("/")[0]
            and first["expires"] < second["access"]
            and all(bound(v, report, job) for job in report["jobs"])
            and report["usage"]["probe_seconds"] == first["seconds"] + second["seconds"]
            and len(usage) == 3
            and all(r["event"] == "schedule" and r["seconds"] > 0 for r in usage)
            and second["attempt"] in {r["attempt"] for r in usage}
            and report["laptop_offline"] == "unobserved"
            and v["final"]["registrations"] == 2
            and outputs(expired)[0]["blocker"]
            == outputs(rotation)[1]["blocker"]
            == "worker-account"
            and all(outputs(c)[-1]["state"] == "observed" for c in (expired, rotation))
            and failed["blocker"] == "identity"
            and retained["jobs"] == resumed["jobs"]
            and recovered["state"] == "ready"
            and retry["final"]["registrations"] == 3
            and all(not c["final"]["remaining"] and not actions(c, "login") for c in cases)
            and [r["laptop_offline"] for r in progress[1:]] == ["unobserved"] * 5 + ["observed"]
            and observed["execution"] == progress[0]["execution"]
            and observed["attempt"] == probe["attempt"]
            and observed["start"]
            <= probe["access"]
            < probe["access"] + probe["seconds"]
            <= observed["end"]
            and bool(re.fullmatch("[a-f0-9]{64}", observed["readback"]))
        )
    if name == "validation.only":
        _, submission = cases
        (report,) = [
            r for k, r in submission["saved"].items() if k.startswith("checkout/validations/")
        ]
        (delivery,) = runs(submission)
        validate, replay = [c for c in submission["calls"] if c["args"][:1] == ["validate"]]
        rejected, approved, recovered, repeated = [
            c for c in submission["calls"] if c["args"][:1] == ["submit"]
        ]
        return (
            not runs(v)
            and not v["final"]["writes"]
            and not source_writes(v)
            and v["counts"] == {"authorized": 1}
            and v["events"][0]["stage"] == "validate"
            and report["validation"] != delivery["run"]
            and report["stage"] == "validated"
            and validate["output"] == replay["output"]
            and report["validation"] in validate["output"]
            and all(
                not c["after"]["writes"] and not source_writes(c)
                for c in (validate, replay, rejected)
            )
            and not rejected["success"]
            and approved["fault"] == "lost-dispatch"
            and "--yes" in approved["args"]
            and delivery["run"] in recovered["output"] == repeated["output"]
            and validate["selected"] == approved["selected"]
            and set(validate["selected"]) == {"spec.md", "plan.md"}
            and sorted(s["operation"] for s in submission["snapshots"]) == ["submit", "validate"]
            and all(
                s["plans"] == ["plan.md"] and s["files"] == validate["selected"]
                for s in submission["snapshots"]
            )
            and effects(submission, create=1, push=1, **{"draft-open": 1})
        )
    if name == "submission.target":
        _, manual, lost, retry = cases
        failures = {
            "signing": "protected signing",
            "access": "grant",
            "identity": "commit identity",
            "tools": "toolchain",
            "project": "Jira",
            "base": "base",
            "manual": "manual merge",
        }
        first, recovered, receipt = lost["calls"]
        return (
            not runs(v)
            and not runs(manual)
            and all(
                not c["success"] and c["before"]["requests"] == c["after"]["requests"]
                for case in (v, manual)
                for c in case["calls"]
            )
            and {c["fault"] for c in manual["calls"]}
            == {"stale-proof", "wrong-source-id", "auto-merge", "queue", "no-review", "bot"}
            and all("team/app" in c["output"] for c in manual["calls"])
            and {c["fault"] for c in v["calls"]} == {"team/site " + fault for fault in failures}
            and all(
                "team/site" in c["output"] and failures[c["fault"].split()[1]] in c["output"]
                for c in v["calls"]
            )
            and not first["success"]
            and first["args"] == recovered["args"]
            and len(lost["snapshots"]) == 1
            and len(runs(lost)) == 1
            and runs(lost)[0]["run"] in recovered["output"]
            and receipt["output"]["status"] == "queued"
            and recovered["before"]["requests"] == recovered["after"]["requests"]
            and effects(retry, draft=2, push=1, create=1, link=1, **{"draft-open": 1})
        )


def bound(case: JsonObject, report: JsonObject, job: JsonObject) -> bool:
    receipt = case["saved"]["checkout/setup/" + job["link"].split("/")[-1]]
    proof = receipt["proof"]
    scope = proof["scope"]
    return (
        scope == report["proof"]["scope"]
        and scope["release"] == report["release"]
        and scope["image"] == proof["worker"]["image"]
        and scope["target"] == proof["repository"]
        and scope["workspace_id"] == report["resources"]["workspace_id"]
        and scope["principal"] == report["observed"]["worker"]
        and scope["version"] == report["cli_version"]
        and all(re.fullmatch("[a-f0-9]{64}", scope[k]) for k in ("providers", "cli"))
        and all(proof[k] == job[k] for k in ("attempt", "access", "expires", "seconds"))
        and job["cleanup"]
        == receipt["cleanup"]
        == dict(access="removed", registration="removed", sandbox="removed")
        and job["seconds"] > 0
        and 0 < job["access"] < job["expires"]
    )
