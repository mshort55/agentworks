"""All private repository access goes through the authenticated gh CLI."""

import base64
import json
import os
import subprocess

# Only gh and a separately verified restored coordinator receive these credentials.
TOKENS = {
    k: os.environ.pop(k)
    for k in ("GH_TOKEN", "AGENTWORKS_AUDIT_TOKEN")
    if os.getenv("GITHUB_EVENT_NAME") and k in os.environ
}


def api(path, method="GET", body=None, *, pages=False, optional=False, audit=False):
    env = os.environ.copy()
    if os.getenv("GITHUB_EVENT_NAME"):
        token = TOKENS.get("AGENTWORKS_AUDIT_TOKEN" if audit else "GH_TOKEN")
        if not token or (audit and method != "GET"):
            raise ValueError("Missing private workflow access")
        env["GH_TOKEN"] = token
    command = ["gh", "api", path, "-X", method]
    if body is not None:
        command += ["--input", "-"]
    if pages:
        command += ["--paginate", "--slurp"]
    p = subprocess.run(
        command,
        text=True,
        capture_output=True,
        env=env,
        input=json.dumps(body) if body is not None else "",
    )
    if p.returncode:
        if optional and "(HTTP 404)" in p.stderr:
            return None
        raise RuntimeError(f"{method} {path} failed: {p.stderr.strip()}")
    result = json.loads(p.stdout) if p.stdout else None
    if pages and (
        not isinstance(result, list)
        or not result
        or not all(isinstance(page, list) for page in result)
    ):
        raise ValueError("Incomplete GitHub result")
    return [item for page in result for item in page] if pages else result


class Repository:
    def __init__(self, owner):
        self.owner = owner
        self.name = owner + "/agentworks-actions"
        self.root = "repos/" + self.name

    def verify(self):
        info = api(self.root)
        if (
            info["owner"]["login"] != self.owner
            or info["owner"]["type"] != "User"
            or info["private"] is not True
            or info["fork"]
        ):
            raise ValueError("Expected a standalone private repository owned by the developer")
        self.branch = info["default_branch"]
        for user in api(self.root + "/collaborators", pages=True, audit=True):
            if user["login"] != self.owner and user["permissions"]["push"]:
                raise ValueError("Remove the additional writer and dispatch authority")
        return info

    def protected(self, name):
        try:
            item = api(self.root + "/environments/agentworks-worker/variables/" + name, audit=True)
            if item["name"] == name and isinstance(item["value"], str):
                return item["value"]
        except (RuntimeError, KeyError, TypeError):
            pass
        raise ValueError(f"Run setup to verify the protected {name} variable.")

    def read(self, path):
        file = api(self.root + "/contents/" + path, optional=True)
        if file is None:
            return None, None
        return base64.b64decode(file["content"]), file["sha"]

    def put(self, path, data, sha=None):
        body = dict(message="agentworks " + path, content=base64.b64encode(data).decode())
        if sha:
            body["sha"] = sha
        return api(self.root + "/contents/" + path, "PUT", body)["commit"]["sha"]

    def create_once(self, path, content):
        try:
            self.put(path, content)
        except RuntimeError as exc:
            # A simultaneous submit can win the same immutable path.
            if not any(code in str(exc) for code in ("HTTP 409", "HTTP 422")):
                raise
            if self.read(path)[0] != content:
                raise

    def link(self, run, *, collection="runs"):
        prefix = f"https://github.com/{self.name}/blob/{self.branch}/{collection}/"
        return prefix + (run + ".json" if run else "")
