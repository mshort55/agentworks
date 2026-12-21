"""Exercise the installed laptop skill and all nine commands in a private network namespace."""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

import guided_codex
import pagination
import test_parallel
from acceptance import loopback
from test_factory import ROOT, FactoryFixture


class Automated(FactoryFixture):
    invoke = guided_codex.Guided.invoke

    def test_installed_commands_and_read_only_retrospective(self) -> None:
        self.root = self.home
        loopback.enable_loopback()
        with (Path(os.environ["CODEX_HOME"]) / "config.toml").open("a") as config:
            config.write("\n[sandbox_workspace_write]\nnetwork_access = true\n")
        (skill,) = Path(os.environ["CODEX_HOME"]).glob(
            "plugins/cache/*/*/*/skills/agentworks-automated/SKILL.md"
        )
        prefix = (
            'export PYTHONDONTWRITEBYTECODE=1 HOME="$PWD" PATH="$PWD:'
            + str(ROOT / "bin")
            + ':/usr/bin:/bin"; '
        )

        def call(*args: str, expect_failure: bool = False) -> str:
            command = shlex.join(["agentworks", *args])
            setup = ""
            if args[0] == "setup":
                public = {
                    k: v for k, v in self.env.items() if not k.endswith(("_SECRET", "_TOKEN"))
                }
                public["PATH"] = str(ROOT / "bin") + ":" + public["PATH"]
                fixture = Path(__file__).resolve().with_name("openshell_fixture.py")
                helper = shlex.join(
                    [
                        "env",
                        "-i",
                        *(k + "=" + v for k, v in public.items()),
                        "python3",
                        str(fixture),
                        "agentworks",
                    ]
                )
                setup = "agentworks() { " + helper + ' "$@"; }; '

            self.assertIn("agentworks " + args[0] + " ", skill.read_text())
            script = command + " 2>&1"
            if expect_failure:
                script += "; test $? -ne 0"
            (output,) = self.invoke(
                skill,
                guided_codex.PLUGIN + ":agentworks-automated",
                "Approved controlled request " + command,
                [prefix + setup + script],
            )
            return output.strip()

        self.assertIn("verified", call(*self.setup))
        self.assertIn("verified", self.cli(*self.setup))
        self.plan.write_text("Incomplete plan")
        args = [*self.selection, "--plan", "plan.txt"]
        report = call("validate", *args).splitlines()[-1]
        self.assertEqual(report, self.cli("validate", *args).strip())
        self.assertIn("/validations/", report)
        self.assertFalse((self.home / "issues.json").exists())
        self.assertFalse((self.checkout / "runs").exists())
        link = call("submit", *args)
        self.assertEqual(link, self.cli("submit", *args).strip())
        self.assertEqual(json.loads(self.cli("status", link)), json.loads(call("status", link)))
        self.assertEqual(link, call("resume", link, "--answer", "Keep original scope"))
        self.assertEqual(link, self.cli("resume", link, "--answer", "Keep original scope").strip())
        self.plan.write_text("Approved Bug ENG-42")
        pagination.seed(self.home)
        (self.home / "mode").write_text("")
        (self.home / "tickets.json").write_text(json.dumps([test_parallel.ticket("approved")]))
        complete = [
            "--file",
            "tickets.json",
            "--plan",
            "tickets.json",
            "--target",
            "team/app",
            "--yes",
        ]

        def revision() -> str:
            return json.loads(self.cli("status", link))["revision"]

        (self.home / "failure").write_text("twice")
        self.assertEqual(link, call("revise", link, "--revision", revision(), *args))
        self.assertEqual(link, self.cli("revise", link, "--revision", revision(), *args).strip())
        self.assertEqual("failed", json.loads(self.cli("status", link))["status"])
        (self.home / "failure").unlink()
        self.assertEqual(link, call("retry", link))
        self.assertEqual(link, self.cli("retry", link).strip())
        self.assertEqual(link, call("revise", link, "--revision", revision(), *complete))
        state = json.loads(self.cli("status", link))
        self.assertEqual("checks", state["issues"]["approved"]["stage"])
        for operation in ("check-pr", "review-pr"):
            request = [operation, "https://github.com/team/app/pull/22"]
            self.assertEqual(
                self.cli(*request, success=False).strip(), call(*request, expect_failure=True)
            )
        retro = skill.parent.parent / "retro/SKILL.md"
        before = {p: p.read_bytes() for p in self.checkout.rglob("*") if p.is_file()}
        command = (
            prefix
            + "agentworks status "
            + link
            + """ | python3 -c 'import json, sys
for event in json.load(sys.stdin)["history"]:
    if "error" in event: print(event["at"], event["error"])'"""
        )
        reports: list[str] = []

        def summarize(outputs: list[str]) -> str:
            attempts = [row for row in outputs[-1].splitlines() if "Worker stopped" in row]
            report = (
                "Check runner termination in automation/agentworks/gateway.py before expanding retries. "
                "Validation stopped twice on " + link + "\n" + "\n".join(attempts)
            )
            reports.append(report)
            return report

        (output,) = self.invoke(
            retro,
            guided_codex.PLUGIN + ":retro",
            "Read-only retrospective. Cite the interrupted validation attempts "
            "in " + link + " and suggest where a check belongs.",
            [command],
            summarize=summarize,
        )
        self.assertIn("automation/agentworks/gateway.py", reports[0])
        self.assertGreaterEqual(reports[0].count("Worker stopped"), 2)
        self.assertGreaterEqual(output.count("Worker stopped"), 2)
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.checkout.rglob("*") if p.is_file()}
        )
