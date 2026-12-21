"""Native Codex at both ends with scripted Responses in a private network namespace."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import threading
from pathlib import Path

import guided_codex
import test_hosted


class Native(test_hosted.Hosted):
    project = "LAB"
    invoke = guided_codex.Guided.invoke

    def setUp(self) -> None:
        self.codex = subprocess.check_output(["codex", "--version"], text=True).strip()
        super().setUp()

    def test_native(self) -> None:
        from acceptance.loopback import enable_loopback

        enable_loopback()
        self.root = self.home
        from jira_fixture import start

        history = start(self, self.home)
        (self.home / ".env").write_text("JIRA_SERVER_URL=https://untrusted.invalid")
        binary = shutil.which("codex")
        assert binary and self.project
        (self.home / "native").write_text(binary)
        src = test_hosted.ROOT / "skills/agentworks-automated"
        skill = Path(os.environ["CODEX_HOME"]) / "skills/agentworks-automated"
        shutil.copytree(src, skill)
        self.absent()
        preview = self.setup("--github-user", "dev", "--jira-project", self.project, "--plan")
        args = [
            "agentworks",
            "setup",
            "--github-user",
            "dev",
            "--jira-project",
            self.project,
            "--json",
        ]
        env = self.env | dict(PATH=f"{test_hosted.ROOT}/bin:{self.env['PATH']}")
        env = {k: v for k, v in env.items() if not k.endswith(("_SECRET", "_TOKEN"))}
        fixture = Path(__file__).resolve().with_name("openshell_fixture.py")
        command = shlex.join(
            ["env", "-i", *(k + "=" + v for k, v in env.items()), "python3", str(fixture), *args]
        )
        (observed,) = self.invoke(
            skill / "SKILL.md", "agentworks-automated", "Preview setup only.", [command + " --plan"]
        )
        self.assertEqual(preview, json.loads(observed))
        self.assertFalse((self.home / "repo.json").exists())
        command += " --apps-reviewed"
        # Dispatch outside the laptop agent, just as Actions runs on another host.
        request, reply = self.home / "request", self.home / "reply"
        os.mkfifo(request)
        os.mkfifo(reply)

        def runner() -> None:
            key = request.read_text()
            job = subprocess.run(
                [self.home / "gh", "dispatch", key],
                env=self.env,
                cwd=self.home,
                capture_output=True,
                text=True,
            )
            reply.write_text(job.stdout)

        thread = threading.Thread(target=runner, daemon=True)
        thread.start()
        (output,) = self.invoke(
            skill / "SKILL.md",
            "agentworks-automated",
            "App grants reviewed. Approved isolated setup. " + shlex.join(args),
            [command],
        )
        thread.join(10)
        request.unlink()
        reply.unlink()
        agent = json.loads(output)
        self.assertEqual(agent, self.setup("--github-user", "dev", "--plan"))
        (self.home / "advance").write_text("400")
        subprocess.run(
            [self.home / "gh", "dispatch", "schedule"], env=self.env, cwd=self.home, check=True
        )
        cli = self.setup("--github-user", "dev")
        for result in (cli, agent):
            self.assertEqual("observed" if result is agent else "ready", result["state"])
            self.assertEqual("dev", result["proof"]["login"])
            self.assertEqual("team/app", result["proof"]["repository"])
            self.assertEqual("removed", result["cleanup"]["access"])
        events = [json.loads(row) for row in (self.home / "native-events").read_text().splitlines()]
        self.assertEqual(6, len(events))
        self.assertEqual(2, history.count("project"))
        self.assertIn("myself", history)
        self.assertEqual("LAB", cli["proof"]["project"])
        self.assertEqual(cli["execution"], agent["execution"])
        self.assertEqual(2, len(cli["jobs"]))
        jira = "pinned source" if "JIRA_FIXTURE_SOURCE" in os.environ else "scripted MCP"
        print(
            json.dumps(
                dict(
                    preview=preview,
                    terminal=cli,
                    skill=agent,
                    jira=jira,
                    events=[e["item"]["type"] for e in events],
                ),
                indent=2,
            )
        )
