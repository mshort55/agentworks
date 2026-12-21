"""Keep each primary's delivery state independent inside the private run."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import checks, delivery, dependencies, gateway, integration, review, watchers


class Superseded(RuntimeError):
    """A different execution advanced this issue first."""


def validate_keys(issues, previous, updated):
    """Reserve every primary and child key against the same run snapshot."""
    claimed = {
        row["issue"]["key"]
        for primary in issues.values()
        for row in [primary, *primary.get("children", {}).values()]
        if "issue" in row
    }

    def reserve(prior, node):
        if "issue" not in node or "issue" in prior:
            return
        key = node["issue"]["key"]
        if key in claimed:
            node.clear()
            node.update(
                prior,
                status="failed",
                saved_key=key,
                error="Jira key already assigned in this plan. Inspect before Retry.",
            )
        claimed.add(key)

    reserve(previous, updated)
    for identity, child in updated.get("children", {}).items():
        reserve(previous.get("children", {}).get(identity, {}), child)


class IssueRepository:
    """Expose one issue to the regular stage drivers. CAS retries only sibling edits."""

    def __init__(self, repo, path, identity, revision=None):
        self.revision = revision
        self.repo, self.path, self.identity = repo, path, identity
        self.collection = "children" if isinstance(repo, IssueRepository) else "issues"

    def __getattr__(self, name):
        return getattr(self.repo, name)

    def current(self, root, *, completing_review=False):
        node = root[self.collection].get(self.identity)
        if not node or (self.revision and node["revision"] != self.revision):
            raise Superseded("Superseded issue revision")
        # The read-only pair may return its reports. No assessment or write can start.
        if (
            self.collection == "issues"
            and root.get("stage") != "delivery"
            and not (
                completing_review and node["stage"] == "review" and node["status"] == "running"
            )
        ):
            raise Superseded("Replacement validation has fenced the prior delivery")
        return node

    def read(self, path):
        if path != self.path:
            return self.repo.read(path)
        data, _ = self.repo.read(path)
        node = self.current(json.loads(data), completing_review=True)
        self.revision = node["revision"]
        value = json.dumps(node).encode()
        return value, value

    def saver(self, node, token):
        def save():
            nonlocal token
            data = json.dumps(node).encode()
            self.put(self.path, data, token)
            if self.read(self.path)[0] != data:
                raise Superseded("Issue changed after saving the claim")
            token = data

        return save

    def put(self, path, data, sha=None):
        if path != self.path:
            return self.repo.put(path, data, sha)
        while True:
            raw, previous = self.repo.read(path)
            root = json.loads(raw)
            node = json.loads(data)
            previous_node = self.current(root, completing_review=node["stage"] == "assess")
            if json.dumps(previous_node).encode() != sha:
                raise Superseded("Superseded issue execution")
            if self.collection == "issues":
                validate_keys(root["issues"], previous_node, node)
            root[self.collection][self.identity] = node
            try:
                return self.repo.put(path, json.dumps(root).encode(), previous)
            except RuntimeError as error:
                if "HTTP 409" not in str(error):
                    raise


def planned(root):
    shared = {
        k: root[k]
        for k in (
            "run",
            "url",
            "revision",
            "release",
            "runtime",
            "matt",
            "delivery_enabled",
            "files",
            "plans",
            "targets",
        )
    }
    for k in ("origin", "snapshot", "digest", "clarifications", "destinations", "playground"):
        if k in root:
            shared[k] = root[k]
    issues = {}
    for item in root["plan"]:
        if "parent" not in item:
            item = dict(item)
            item.setdefault("branch", "agentworks/" + root["run"][:12] + "-" + item["id"])
            issues[item["id"]] = dict(
                shared,
                stage="validated",
                status="stopped",
                history=[],
                plan=[item],
                item=item,
                children={},
            )
    for item in root["plan"]:
        if "parent" in item:
            issues[item["parent"]]["children"][item["id"]] = dict(
                shared, item=item, stage="planned", status="queued", history=[]
            )
    return issues


def initialize(repo, path, root, sha):
    root.update(stage="delivery", status="active", issues=planned(root))
    repo.put(path, json.dumps(root).encode(), sha)


def advance(repo, path, config, files, *, retry=False, target=None, selected=None):
    data, sha = repo.read(path)
    root = json.loads(data)
    if root["stage"] == "validated" and len(root["plan"]) > 1:
        initialize(repo, path, root, sha)
    if "issues" not in root:
        return False

    def view_for(identity):
        return IssueRepository(repo, path, identity, root["issues"][identity]["revision"])

    def progress(identity):
        view = view_for(identity)
        data, sha = view.read(path)
        primary = json.loads(data)
        if "issue" not in primary:
            return
        if not dependencies.eligible(view, path, config, files):
            return
        data, sha = view.read(path)
        primary = json.loads(data)
        if primary.get("children") and primary["stage"] == "implement":
            for child in primary["children"].values():
                if child["stage"] == "planned":
                    child.update(
                        parent_key=primary["issue"]["key"],
                        stage="jira",
                        github=primary["github"],
                        jira=primary["jira"],
                        sandbox=primary["sandbox"],
                        recovery=child.get("recovery", False),
                    )
                    if "key" not in child["item"] and "reference" not in child:
                        child["reference"] = "agentworks-" + uuid.uuid4().hex
            view.put(path, json.dumps(primary).encode(), sha)
            for child in primary["children"]:
                delivery.advance(
                    IssueRepository(view, path, child),
                    path,
                    config,
                    files,
                    retry=retry,
                    jira_only=True,
                )
            integration.combine(view, path, config, files)
            if json.loads(view.read(path)[0])["stage"] == "implement":
                return
        delivery.advance(view, path, config, files, retry=retry)
        review.advance(view, path, config, files, retry=retry)
        checks.advance(view, path, config, files, retry=retry)

    try:
        with ThreadPoolExecutor() as pool:
            identities = (
                selected if selected is not None else [target] if target else list(root["issues"])
            )

            def create(identity):
                delivery.advance(
                    view_for(identity), path, config, files, retry=retry, jira_only=True
                )

            for task in (create, progress):
                jobs = [pool.submit(task, identity) for identity in identities]
                for job in jobs:
                    try:
                        job.result()
                    except Superseded:
                        continue
                if task is create and target and "issue" not in root["issues"][target]:
                    # A targeted Resume or Retry may have supplied the last missing endpoint.
                    # Link only waiting consumers, using their own approved files.
                    from . import controls

                    latest = json.loads(repo.read(path)[0])["issues"]
                    for name, node in latest.items():
                        if (
                            node["stage"] == "prerequisite"
                            and node["status"] == "queued"
                            and not node.get("linked")
                            and target in node["gates"]
                            and all("issue" in latest[k] for k in node["gates"])
                        ):
                            dependencies.eligible(
                                view_for(name), path, config, controls.snapshot(repo, node)
                            )
    finally:
        watchers.schedule(repo)
    return True


def check_watch(repo, path, config, record, files):
    from . import controls

    root = json.loads(repo.read(path)[0])
    if root["issues"][record["portfolio_id"]]["revision"] != record["revision"]:
        return

    def view(identity):
        return IssueRepository(repo, path, identity, root["issues"][identity]["revision"])

    try:
        released = dependencies.observe(repo, path, config, record, files, view)
    except Superseded:
        # A competing monitor won the same issue. Keep checking other PRs.
        return
    if released is not False:
        for identity in released:
            advance(
                repo,
                path,
                config,
                controls.snapshot(repo, root["issues"][identity]),
                target=identity,
            )
    elif watchers.eligible(record) and not record.get("replacement_watch"):
        checks.advance(view(record["portfolio_id"]), path, config, files)


def resume(repo, path, config, files, target):
    """Manual recheck only. Repeat requests never reopen a satisfied gate."""
    view = IssueRepository(repo, path, target)
    data, token = view.read(path)
    node = json.loads(data)
    if node["stage"] not in ("release", "closed-dependency") or node["status"] != "waiting":
        return False
    save = view.saver(node, token)

    workspace = gateway.connect(config)
    node.update(status="queued", recovery=False)
    if node["stage"] == "closed-dependency":
        integration.run_step(workspace, node, node, "decision", files, save)
    else:
        for identity, requirement in node["gates"].items():
            if requirement["condition"] == "release" and "release" not in requirement:
                node["upstream"] = identity
                integration.run_step(workspace, node, node, "release", files, save)
                if node["status"] != "queued":
                    return True
        node.update(stage="prerequisite")
    if node["status"] in ("queued", "complete"):
        node.pop("blocker", None)
        save()
        advance(repo, path, config, files, target=target)
    return True
