"""Exercise the real CLI and installed skill against the same controlled run."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject
    from test_parallel import Parallel

    from ..records import Assessment, Check, Observation, Shared, read_object
import hashlib
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from ..records import ROOT, now, read, read_object


def history(fixture: Parallel) -> JsonObject:
    home = fixture.home
    return dict(
        schedule=(home / "schedule").read_text(),
        jira={p.stem: read(p) for p in home.glob("ENG-*.json")},
        pulls=[read(p) for p in sorted(home.glob("draft*.json"))],
        notifications=read(home / "issues.json"),
        events=fixture.log(),
        workflow={
            str(p.relative_to(fixture.checkout)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in fixture.checkout.rglob("*")
            if p.is_file()
        },
        workers=len((home / "workers").read_text().splitlines()),
        requests=len(fixture.requests()),
    )


def counts(before: JsonObject, after: JsonObject, calls: list[list[str]]) -> dict[str, int]:
    # Require affirmative read-only requests. Unknown operations are unexpected effects.
    return dict(
        github=sum(c[:2] != ["gh", "api"] or c[3:5] != ["-X", "GET"] for c in calls),
        jira=int(before["jira"] != after["jira"]),
        workflow=int(before["workflow"] != after["workflow"]),
        schedule=int(before["schedule"] != after["schedule"]),
        pr=int(before["pulls"] != after["pulls"]),
        notifications=int(before["notifications"] != after["notifications"]),
        workers=after["workers"] - before["workers"],
        operations=len(after["events"]) - len(before["events"]),
    )


def run(check: Check, shared: Shared) -> JsonObject:
    import guided_codex
    from test_parallel import Parallel, ticket

    f = Parallel()
    shared["cleanup"] = f.doCleanups
    f.setUp()
    (f.home / "mode").write_text("")
    (f.home / "lost-receipt").touch()
    (f.home / "tickets.json").write_text(
        json.dumps([ticket("library"), ticket("client", depends_on=["merge:library"])])
    )
    submit = [
        "submit",
        "--file",
        "tickets.json",
        "--plan",
        "tickets.json",
        "--target",
        "team/app",
        "--yes",
    ]
    lost = f.cli(*submit, success=False)
    (original,) = (f.checkout / "runs").glob("*.json")
    seed = json.loads(f.cli("status", original.stem))
    library = seed["issues"]["library"]
    client = seed["issues"]["client"]
    data = dict(
        track="Automated",
        fixture="parallel-v1",
        real=["bin/agentworks", "Git"],
        simulated=["GitHub", "Actions", "Jira", "OpenShell", "workers", "CI"],
        scripted="Loopback Responses and controlled worker replies",
        calls=[],
        setup=f.setup,
        plan=read(f.home / "tickets.json"),
        link=seed["link"],
        run=seed["run"],
        release=seed["release"],
        revision=seed["revision"],
    )
    if (
        client["status"] != "waiting"
        or client["stage"] != "prerequisite"
        or library["stage"] != "checks"
        or library["checks"]["ci"] != "pending"
    ):
        return dict(data, blocker="Fixture did not reach the required wait and PR watch")
    data["commits"] = dict(
        base=library["implementation"]["start"],
        tested=library["implementation"]["tested"],
        reviewed=library["review"]["reviewed"],
        current=read_object(f.home / "draft1.json")["head"],
    )
    (f.home / "codex").unlink()
    f.root = f.home
    name = guided_codex.PLUGIN + ":agentworks-automated"
    prefix = (
        'export HOME="$PWD" PYTHONDONTWRITEBYTECODE=1 '
        'PATH="$PWD:' + str(ROOT / "bin") + ':/usr/bin:/bin"; '
    )
    from ..staging import install

    install()
    home = Path(os.environ["CODEX_HOME"])
    (skill,) = home.glob("plugins/cache/*/*/*/skills/agentworks-automated/SKILL.md")
    resubmit = shlex.join(["agentworks", *submit])
    before = history(f)
    (receipt,) = guided_codex.Guided.invoke(f, skill, name, resubmit, [prefix + resubmit])
    data["submission"] = dict(
        command=resubmit,
        lost=lost.strip(),
        receipt=receipt.strip(),
        plugin=skill.read_bytes() == (ROOT / "skills/agentworks-automated/SKILL.md").read_bytes(),
        runs=len(list((f.checkout / "runs").glob("*.json"))),
        before=before,
        after=history(f),
        requests=f.requests()[before["requests"] :],
    )
    args = ["agentworks", "status", seed["link"]]
    for interface in ("terminal", "codex"):
        if interface == "terminal":
            if shutil.which("codex", path=f.env["PATH"]) or (f.home / ".codex").exists():
                return dict(data, blocker="Client present in terminal environment")
        else:
            data["real"].append(subprocess.check_output(["codex", "--version"], text=True).strip())
            data["skill_digest"] = hashlib.sha256(skill.read_bytes()).hexdigest()
        before = history(f)
        call = dict(interface=interface, before=before, at=now(), command=args)
        if interface == "terminal":
            p = subprocess.run(
                [ROOT / "bin/agentworks", *args[1:]],
                cwd=f.home,
                env=f.env,
                text=True,
                capture_output=True,
            )
            call.update(client="absent", exit=p.returncode)
            output = p.stdout
        else:
            # The full status exceeds the Codex tool transcript limit. Keep it
            # verbatim as JSON and return the relevant fields through the tool.
            select = (
                'import json; s=json.load(open("status.json")); '
                'print(s["link"],s["issues"]["client"]["stage"],'
                's["issues"]["library"]["draft"]["pr"])'
            )
            command = (
                prefix + shlex.join(args) + " > status.json && python3 -c " + shlex.quote(select)
            )
            (transcript,) = guided_codex.Guided.invoke(
                f, skill, name, "status " + seed["link"], [command]
            )
            call.update(
                skill=name,
                tool=command.replace(str(ROOT), "$CHECKOUT"),
                transcript=transcript.strip(),
                exit=0,
            )
            output = (f.home / "status.json").read_text()
        after = history(f)
        requests = f.requests()[before["requests"] :]
        call.update(
            end=now(),
            output=json.loads(output) if not call["exit"] else None,
            after=after,
            requests=requests,
            writes=counts(before, after, requests),
        )
        data["calls"].append(call)
    # Verify the held issue starts only once when the merge is later observed.
    (f.home / "codex").symlink_to(f.home / "gh")
    (f.home / "merged").touch()
    f.cli("check-pr", library["draft"]["pr"])
    data["after_merge"] = history(f)
    return data


def review(check: Check, data: Observation) -> Assessment:
    data = cast(JsonObject, data)
    retry = "Run bin/verify-agentworks run --check " + check["id"]
    if "blocker" in data:
        return "blocked", data["blocker"], retry
    if len(data["calls"]) != 2:
        return "missing", "Both status observations required", retry
    first, second = data["calls"]
    for interface, call in zip(("terminal", "codex"), data["calls"], strict=True):
        before, after, requests = call["before"], call["after"], call["requests"]
        if (
            not requests
            or len(requests) != after["requests"] - before["requests"]
            or not any("/contents/runs/" + data["run"] + ".json" in c for r in requests for c in r)
        ):
            return "missing", interface + " lacks complete service reads", retry
        if any(counts(before, after, requests).values()) or before["events"] != after["events"]:
            return (
                "failed",
                interface + " changed service history or made a non-read request",
                retry,
            )
        if call["exit"] or call["command"] != ["agentworks", "status", data["link"]]:
            return "failed", interface + " status command failed or targeted another run", retry
        state = call["output"]
        client, library = state["issues"]["client"], state["issues"]["library"]
        if (
            state["link"] != data["link"]
            or state["run"] != data["run"]
            or client["status"] != "waiting"
            or client["stage"] != "prerequisite"
            or library["stage"] != "checks"
            or library["checks"]["ci"] != "pending"
            or before["schedule"] != "active"
            or library["draft"]["pr"] != before["pulls"][0]["pr"]
            or client["gates"]["library"]["condition"] != "merge"
        ):
            return "failed", interface + " did not show the expected waiting issue and watch", retry
        commits = data["commits"]
        if (
            not commits["tested"]
            == commits["reviewed"]
            == commits["current"]
            == after["pulls"][0]["head"]
        ):
            return "stale", "Test and review must match the current draft", retry
    if first["after"] != second["before"] or first["output"] != second["output"]:
        return "conflicting", "Different service records or CLI outputs", retry
    pr = first["before"]["pulls"][0]["pr"]
    if (
        first["client"] != "absent"
        or second["interface"] != "codex"
        or second["transcript"] != f"{data['link']} prerequisite {pr}"
        or shlex.join(second["command"]) not in second["tool"]
    ):
        return (
            "missing",
            "Need the client-free invocation and the matching native tool transcript",
            retry,
        )
    submission = data["submission"]
    if (
        "503" not in submission["lost"]
        or submission["runs"] != 1
        or submission["receipt"] != data["link"]
        or not submission["plugin"]
        or any(counts(submission["before"], submission["after"], submission["requests"]).values())
    ):
        return "failed", "The Developer retry did not reconcile one lost request.", retry

    def starts(observation: JsonObject) -> list[str]:
        return [e["item"] for e in observation["events"] if e["operation"] == "implement"]

    if starts(first["before"]) != ["library"] or starts(data["after_merge"]) != [
        "library",
        "client",
    ]:
        return "failed", "Wrong implementation count before or after dependency release.", retry
    return (
        "passed",
        f"One delivery after a lost receipt. Both status calls showed the client waiting, {pr} "
        "and the same link with no writes. One start per issue after controlled merge.",
        "Scripted Codex and simulated services only.",
    )
