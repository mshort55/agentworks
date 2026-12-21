"""Two isolated laptops sharing only simulated service state."""

import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from ..records import ROOT, now, read, write

REPO = "dev/agentworks-playground"


class Pull(TypedDict):
    html_url: str
    state: str
    number: int
    draft: bool
    auto_merge: None
    body: str
    head: dict[str, object]
    base: dict[str, object]


class Services(TypedDict):
    repo: dict[str, object]
    writes: list[str]
    tree: list[dict[str, str]]
    initial: dict[str, object]
    installed: bool
    refs: dict[str, str]
    jira: list[dict[str, object]]
    deliveries: NotRequired[dict[str, dict[str, object]]]
    prs: NotRequired[list[Pull]]


class Reservation(TypedDict):
    lead: str
    attempt: str
    run: str
    version: int
    base: str
    assignments: dict[str, dict[str, str]]


class Response(TypedDict):
    state: str
    reservation: NotRequired[Reservation]


def reservation(response: Response) -> Reservation:
    assert "reservation" in response, response
    return response["reservation"]


class Interruption(TypedDict):
    exit: int
    attempt: str
    reply: str
    writes: list[str]


class Takeover(TypedDict):
    race: list[Response]
    lost: Interruption
    no_proof: Response
    conflict: Response
    conflict_writes: list[str]
    wrong_scope: Response
    recovered: Response
    late: Response
    stale: Response
    lead: Response
    late_lead: Response
    retained: list[dict[str, object]]


class Resume(TypedDict):
    before: list[Pull]
    after: list[Pull]
    command: list[str]
    resume: dict[str, object]


class Journey(Resume):
    competition: Takeover
    tests: dict[str, dict[str, object]]
    takeover: Response
    stale: Response
    released: Response
    history: list[dict[str, object]]
    retained: Services


class Laptops:
    def __init__(self, root: Path) -> None:
        self.path = root / "services.json"
        write(
            self.path,
            dict(
                repo=dict(
                    full_name=REPO,
                    private=True,
                    fork=False,
                    id=2,
                    owner=dict(login="dev", id=11),
                    default_branch="main",
                    permissions=dict(admin=True),
                    allow_auto_merge=False,
                ),
                writes=[],
            ),
        )
        from .github import VERSION, files

        tree: list[dict[str, str]] = []
        for name, value in files().items():
            blob = value.encode()
            sha = hashlib.sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest()
            tree.append(dict(path=name, type="blob", mode="100644", sha=sha))
        db = self.services()
        db.update(
            tree=tree,
            initial=db["repo"],
            installed=True,
            refs={"refs/heads/main": "c" * 40, "refs/tags/" + VERSION: "c" * 40},
        )
        write(self.path, db)
        (root / "gh").symlink_to(Path(__file__).with_name("controlled.py").resolve())
        self.history: list[dict[str, object]] = []
        self.keys: dict[str, Path] = {}

    def services(self) -> Services:
        return cast(Services, read(self.path))

    def owner(self, name: str) -> str:
        if name not in self.keys:
            key = self.path.parent / ("key-" + name)
            key.write_bytes(hashlib.sha256(("synthetic " + name).encode()).digest())
            key.chmod(0o600)
            self.keys[hashlib.sha256(key.read_bytes()).hexdigest()] = key
            return hashlib.sha256(key.read_bytes()).hexdigest()
        return name

    def call(self, owner: str, operation: str, *flags: str, authorize: bool = True) -> Response:
        owner = self.owner(owner)
        args = list(flags)
        if "--writer" in args:
            i = args.index("--writer") + 1
            args[i] = self.owner(args[i])
        cwd = self.path.parent / owner
        cwd.mkdir(exist_ok=True)
        env = dict(
            PATH=f"{cwd.parent}:/usr/bin:/bin", HOME=str(cwd), PLAYGROUND_DOUBLE=str(self.path)
        )
        cmd = [
            sys.executable,
            "-B",
            str(Path(__file__).with_name("fixture_cli.py")),
            operation,
            "--session",
            str(self.keys[owner]),
            "--run-id",
            "trial",
            "--candidate",
            "a" * 40,
            "--json",
            *args,
        ]
        if authorize:
            cmd.extend(["--authorize", REPO, "--qualified"])
        result = subprocess.run(cmd, text=True, capture_output=True, env=env, cwd=cwd)
        if not result.stdout:
            raise ValueError(result.stderr)
        observation: Response = json.loads(result.stdout)
        safe = [Path(a).name if a.startswith("/") else a for a in cmd[3:]]
        self.history.append(
            dict(at=now(), command=safe, exit=result.returncode, response=observation)
        )
        return observation

    def race(self) -> list[Response]:
        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(self.call, ("one", "two"), ("acquire", "acquire")))


def takeover(lab: Laptops) -> Takeover:
    race = lab.race()
    (winner,) = [r for r in race if r["state"] == "reserved"]
    current = reservation(winner)
    name = "guided-api"

    def send(
        who: str,
        operation: str,
        *extra: str,
        target: str = name,
        attempt: str | None = None,
        proof: object = None,
    ) -> Response:
        nonlocal current
        if proof:
            path = lab.path.with_name("observation.json")
            write(path, proof)
            extra = (*extra, "--readback", str(path))
        result = lab.call(
            who,
            operation,
            "--assignment",
            target,
            "--attempt",
            attempt or current["attempt"],
            *extra,
        )
        if result["state"] == "updated":
            current = reservation(result)
        return result

    lead = current["lead"]
    old = current["attempt"]
    send(lead, "assign", "--writer", lead, target="base")
    send(lead, "prepare", target="base", attempt=current["assignments"]["base"]["attempt"])
    send(lead, "assign", "--writer", "api")
    api = current["assignments"][name]
    subject = ("--subject", api["attempt"])
    decision = ("--checkpoint", "work", "--revision", "a" * 64)
    send(lead, "decision", *subject, *decision)
    send("api", "guard", *decision, attempt=api["attempt"])
    # The first writer exits after creation and before reporting the key.
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            Path(__file__).with_name("interrupted.py"),
            lab.path,
            api["attempt"],
        ],
        capture_output=True,
    )
    db = lab.services()
    assert child.returncode == 75 and not child.stdout
    issues = db["jira"]
    proof: dict[str, object] = dict(
        run=current["run"],
        assignment=name,
        version=current["version"],
        attempt=api["attempt"],
        owner=lab.owner("api"),
        verified_by="observer",
        source="Jira MCP",
        result="stopped",
        evidence="subprocess exited",
        complete=True,
        issues=issues,
    )
    takeover = (*subject, "--writer", "next")
    lost = Interruption(
        exit=child.returncode,
        attempt=api["attempt"],
        reply=child.stdout.decode(),
        writes=db["writes"][-1:],
    )
    no_proof = send(lead, "recover", *takeover)
    conflict = send(lead, "recover", *takeover, proof=dict(proof, issues=issues * 2))
    conflict_writes = lab.services()["writes"][len(db["writes"]) :]
    wrong_scope = send(
        lead, "recover", *takeover, proof=dict(proof, issues=[dict(db["jira"][0], run="other")])
    )
    recovered = send(lead, "recover", *takeover, proof=proof)
    late = send("api", "guard", *decision, attempt=api["attempt"])
    successor = current["assignments"][name]["attempt"]
    stale = send("next", "guard", "--checkpoint", "work", "--revision", "b" * 64, attempt=successor)
    new_lead = send(
        "replacement",
        "recover",
        target="lead",
        proof=dict(proof, owner=lead, attempt=old, assignment="lead", version=current["version"]),
    )
    late_lead = send(lead, "assign", "--writer", lead, target="setup", attempt=old)
    return Takeover(
        race=race,
        lost=lost,
        no_proof=no_proof,
        conflict=conflict,
        conflict_writes=conflict_writes,
        wrong_scope=wrong_scope,
        recovered=recovered,
        late=late,
        stale=stale,
        lead=new_lead,
        late_lead=late_lead,
        retained=lab.services()["jira"],
    )


def resume(lab: Laptops, item: dict[str, str], base: str, issue: str) -> Resume:
    from urllib.parse import quote

    branch = item["branch"]
    root = lab.path.parent
    env = dict(PATH=f"{root}:/usr/bin:/bin", HOME=str(root), PLAYGROUND_DOUBLE=str(lab.path))
    url = item["pr"]
    context = dict(
        source=REPO,
        target=REPO,
        base=base,
        issue=issue,
        branch=branch,
        approved={"ui.mjs": hashlib.sha256((root / "guided-ui/ui.mjs").read_bytes()).hexdigest()},
    )

    def matches() -> list[Pull]:
        rows = subprocess.check_output(
            [
                "gh",
                "api",
                "repos/" + REPO + "/pulls?state=all&head=" + quote("dev:" + branch, safe=""),
                "--paginate",
                "--slurp",
            ],
            env=env,
        )
        return [p for page in json.loads(rows) for p in page]

    before = matches()
    command = ["skills/agentworks-guided/resume.py", url]
    result = subprocess.run(
        [sys.executable, "-B", ROOT / command[0], url],
        env=env,
        cwd=root / "guided-ui",
        text=True,
        input=json.dumps(context),
        capture_output=True,
        check=True,
    )
    return Resume(before=before, command=command, resume=json.loads(result.stdout), after=matches())


def journey(lab: Laptops) -> Journey:
    """Exercise ownership and fixture changes. Service responses here are synthetic."""
    from .change import repair
    from .github import files

    result = takeover(lab)
    current = reservation(result["lead"])
    lead = current["lead"]
    tests: dict[str, dict[str, object]] = {}
    resumed = stale = takeover_check = None

    def send(
        name: str, operation: str, *flags: str, proof: dict[str, object] | None = None
    ) -> Response:
        nonlocal current
        lead_op = operation in ("assign", "decision", "release")
        actor = (
            dict(owner=lead, attempt=current["attempt"])
            if lead_op
            else current["assignments"][name]
        )
        if proof:
            path = lab.path.with_name("readback.json")
            write(
                path,
                dict(
                    proof,
                    run="trial",
                    assignment=name,
                    version=current["version"],
                    owner=actor["owner"],
                    attempt=actor["attempt"],
                    verified_by="observer",
                ),
            )
            flags = (*flags, "--readback", str(path))
        response = lab.call(
            actor["owner"], operation, "--assignment", name, "--attempt", actor["attempt"], *flags
        )
        if response["state"] == "updated":
            current = reservation(response)
        return response

    def decision(name: str, step: str, revision: str) -> None:
        flags = ("--checkpoint", step, "--revision", revision)
        send(name, "decision", "--subject", current["assignments"][name]["attempt"], *flags)
        send(name, "guard", *flags)

    for number, name in enumerate(
        ("guided-api", "setup", "notification", "automated-api", "guided-ui", "automated-ui"), 1
    ):
        if name != "guided-api":
            send(name, "assign", "--writer", lead if name == "setup" else name)
        digest = hashlib.sha256(name.encode()).hexdigest()
        if name in ("setup", "notification"):
            decision(name, "setup" if name == "setup" else "mention", digest)
            send(name, "finish", proof=dict(services_reconciled=True))
            continue
        root = lab.path.parent / name
        root.mkdir(exist_ok=True)
        for filename, contents in files().items():
            path = root / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents)
        automated = name.startswith("automated-")
        if name != "guided-api":
            decision(name, "submit" if automated else "work", digest)
        item = current["assignments"][name]
        tests[name] = repair(root, name)
        head = hashlib.sha1(
            (root / ("tasks.py" if name.endswith("-api") else "ui.mjs")).read_bytes()
        ).hexdigest()
        if not automated:
            decision(name, "publish", head)
        db = lab.services()
        key = "LAB-7" if name == "guided-api" else "LAB-" + str(number + 7)
        reference = item.get("reference", "agentworks-" + digest[:32])
        if automated:
            db.setdefault("deliveries", {})[digest] = dict(
                run=digest,
                reference=reference,
                issue=dict(key=key),
                playground=dict(run="trial", scenario=name, base=current["base"]),
            )
        if name != "guided-api":
            db["jira"].append(
                dict(
                    project="LAB",
                    key=key,
                    run="trial",
                    scenario=name,
                    reference=reference,
                    title="[agentworks Playground] " + name,
                    labels=["agentworks-playground"],
                )
            )
        prs = db.setdefault("prs", [])
        num = len(prs) + 1
        url = f"https://github.com/{REPO}/pull/{num}"
        repo = dict(full_name=REPO)
        prs.append(
            Pull(
                html_url=url,
                state="open",
                number=num,
                draft=True,
                auto_merge=None,
                body="Co-authored with agentworks AI agents.\n\nhttps://jira.invalid/browse/" + key,
                head=dict(repo=repo, sha=head, ref=item["branch"]),
                base=dict(repo=repo, ref=current["base"]),
            )
        )
        write(lab.path, db)
        proof: dict[str, object] = dict(
            source="Jira MCP",
            complete=True,
            handoff=url,
            draft_observed=True,
            issues=[db["jira"][-1]],
            spec=head,
            standards=head,
            tested=head,
        )
        send(name, "sync", proof=proof)
        if name == "guided-ui":
            resumed = resume(lab, current["assignments"][name], current["base"], key)
        if automated:
            takeover_check = send(name, "guard", "--checkpoint", "submit", "--revision", digest)
        db = lab.services()
        assert "prs" in db
        db["prs"][-1]["draft"] = False
        if automated:
            assert "deliveries" in db
            db["deliveries"][digest].update(
                status="complete", stage="handoff", handoff=dict(pr=url, tested=head)
            )
        if name == "guided-api":
            db["prs"][-1]["head"]["sha"] = "e" * 40
            write(lab.path, db)
            stale = send(name, "finish", proof=proof)
            db["prs"][-1]["head"]["sha"] = head
        write(lab.path, db)
        send(name, "finish", proof=proof)
    assert resumed is not None and stale is not None and takeover_check is not None
    return Journey(
        **resumed,
        competition=result,
        tests=tests,
        takeover=takeover_check,
        stale=stale,
        released=send("lead", "release"),
        history=lab.history,
        retained=lab.services(),
    )
