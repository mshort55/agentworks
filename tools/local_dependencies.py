"""Model developer merges only in the disposable bare repository."""

import subprocess
from copy import deepcopy

from agentworks import dependencies
from agentworks.contracts import JsonObject

from tools.local import Environment


class Pull:
    """Each approved primary has one synthetic PR in this run's namespace."""

    def __init__(self, env: Environment, run: str, tickets: list[JsonObject], ticket: str) -> None:
        self.env = env
        for number, item in enumerate(tickets, 1):
            if item["id"] == ticket and "parent" not in item:
                self.ref = f"refs/agentworks/{run}/pull/{number}/merge"
                break
        else:
            raise ValueError("Unknown prerequisite ticket")
        if item["target"] != "local/source" or item["base"] != "main":
            raise ValueError("Synthetic merges require local/source on main")
        self.draft = dict(
            pr=f"local://{run}/pull/{number}", destination=item["target"], base=item["base"]
        )

    def git(self, *args: str, data: str = "") -> str:
        return subprocess.run(
            ["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", *args],
            input=data,
            check=True,
            text=True,
            capture_output=True,
            timeout=5,
            cwd=self.env.remote,
            env=self.env.env,
            pass_fds=(self.env.lease,),
        ).stdout.strip()

    def read(self) -> str | None:
        sha = self.git("for-each-ref", "--format=%(objectname)", self.ref)
        if not sha:
            return None
        try:
            self.git("merge-base", "--is-ancestor", sha, "refs/heads/main")
            pr = self.git("show", "-s", "--format=%s", sha)
        except subprocess.CalledProcessError as exc:
            raise ValueError("Prerequisite merge missing from main") from exc
        return dependencies.merged(
            self.draft,
            dict(
                html_url=pr,
                state="closed",
                merged=True,
                merge_commit_sha=sha,
                base=dict(repo=dict(full_name="local/source"), ref="main"),
            ),
        )

    def merge(self) -> JsonObject:
        sha = self.read()
        if not sha:
            base = self.git("rev-parse", "refs/heads/main")
            tree = self.git("rev-parse", f"{base}^{{tree}}")
            head = self.git("commit-tree", tree, "-p", base, "-m", "Synthetic change")
            sha = self.git("commit-tree", tree, "-p", base, "-p", head, "-m", self.draft["pr"])
            self.git(
                "update-ref",
                "--stdin",
                data=f"create {self.ref} {sha}\nupdate refs/heads/main {sha} {base}\n",
            )
        return dict(**self.draft, merge=sha, ref=self.ref)


def reconcile(env: Environment, node: JsonObject, tickets: list[JsonObject]) -> JsonObject:
    updated = deepcopy(node)
    gates = updated.setdefault("gates", {})
    for edge in node["item"]["depends_on"]:
        condition, upstream = edge.split(":")
        pull = Pull(env, node["run"], tickets, upstream)
        merge = pull.read()
        gate = dict(condition=condition, target=pull.draft["destination"], base=pull.draft["base"])
        if merge:
            gate.update(pr=pull.draft["pr"], merge=merge)
        saved = gates.get(upstream, {})
        if saved.get("merge") and saved != gate:
            raise ValueError(f"Prerequisite evidence changed for {upstream}")
        gates[upstream] = gate
    stage = dependencies.next_stage(node["item"], gates)
    if (
        node.get("released")
        and stage == "implement"
        and node["stage"] in ("verify", "draft", "review")
    ):
        stage = node["stage"]
    updated.update(stage=stage, released=stage not in ("prerequisite", "release"))
    if node.get("released") and updated != node:
        raise ValueError("Prerequisite release changed")
    return updated


def require_current(env: Environment, node: JsonObject, tickets: list[JsonObject]) -> None:
    if node["item"]["depends_on"] and reconcile(env, node, tickets) != node:
        raise ValueError("Prerequisite evidence changed")
