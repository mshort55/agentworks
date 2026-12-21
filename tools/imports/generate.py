"""Reproduce the reviewed public files from local, immutable upstream objects."""

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

from . import (
    CALLS,
    ENGINEERING,
    PRODUCTIVITY,
    REVISION,
    SETUP_REFERENCES,
    SKILLS,
    TEMPLATES,
    WORKER,
)

ROOT = Path(__file__).resolve().parents[2]
NOTICE = Path(__file__).with_name("HumanLayer-LICENSE")
NOTICE_HASH = "5f13c18ea00ea5c1384f41745feeca774079164f7f59a92e4ac0899ad217b26f"
SETUP = "skills/engineering/setup-matt-pocock-skills"


def read_upstream(repo: Path) -> dict[str, bytes]:
    def git(*args: str) -> bytes:
        result = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), *args],
            capture_output=True,
            check=False,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
        )
        if result.returncode:
            raise ValueError("Missing local upstream objects. Check the pinned revision.")
        return result.stdout

    manifest = json.loads(git("cat-file", "blob", f"{REVISION}:.claude-plugin/plugin.json"))
    paths = [f"skills/engineering/{name}" for name in ENGINEERING]
    paths.extend(f"skills/productivity/{name}" for name in PRODUCTIVITY)
    if manifest["version"] != "1.3.2" or any(
        manifest["skills"].count("./" + path) != 1 for path in paths
    ):
        raise ValueError("Expected the reviewed public plugin selection")

    entries = git("ls-tree", "-rz", REVISION, "--", *paths, SETUP, "LICENSE")
    files: dict[str, bytes] = {}
    for record in entries.rstrip(b"\0").split(b"\0"):
        meta, src = record.decode().split("\t", 1)
        mode, kind, oid = meta.split()
        if (mode, kind) != ("100644", "blob"):
            raise ValueError("Unexpected upstream file type")
        if src == "LICENSE":
            target = "tools/imports/templates/LICENSE"
        else:
            folder, name, suffix = src.split("/", 3)[1:]
            if f"skills/{folder}/{name}" == SETUP:
                if suffix not in TEMPLATES:
                    continue
                target = "tools/imports/templates/" + suffix
            else:
                target = f"skills/{name}/{suffix}"
        data = git("cat-file", "blob", oid)
        if hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest() != oid:
            raise ValueError("Corrupt upstream blob")
        files[target] = data
    notice = files["tools/imports/templates/LICENSE"]
    for name in SKILLS:
        files[f"skills/{name}/LICENSE"] = notice
    return files


def validate(files: dict[str, bytes]) -> None:
    """Validate dependency closure and the reviewed upstream layout."""
    for names in (SKILLS, WORKER):
        for name in names:
            if set(CALLS.get(name, ())) - set(names):
                raise ValueError(f"Unresolved skill dependency in {name}")
            if not files.get(f"skills/{name}/SKILL.md", b"").startswith(
                f"---\nname: {name}\n".encode()
            ):
                raise ValueError(f"Missing or unexpected skill {name}")
    if len(files) != 87 or any(not files.get("tools/imports/templates/" + t) for t in TEMPLATES):
        raise ValueError("Incomplete skill or template inputs")


def route_calls(name: str, text: str) -> str:
    """Qualify named calls in this distribution without changing standalone installations."""
    if name in SETUP_REFERENCES:
        setup = "`$agentworks:agentworks-setup`"
        if name == "code-review":
            setup += " locally (a Worker must report the gap and stop)"
        text = text.replace("`/setup-matt-pocock-skills`", setup)
    if name in CALLS:
        text = text.replace(
            'the Skill tool twice, for "grilling" and "domain-modeling"',
            "`$agentworks:grilling` and `$agentworks:domain-modeling`",
        )
        for target in CALLS[name]:
            call = f"`$agentworks:{target}`"
            if name == "tdd":
                call += " (in an isolated Worker, use only the pinned `codebase-design` skill)"
            for quote in ('"', "`"):
                text = text.replace(f"the Skill tool with {quote}{target}{quote}", call)
        text = text.replace("`/codebase-design`", "`$agentworks:codebase-design`")
        text = text.replace(
            "call the Skill tool for whichever skills the `## Notes` block names",
            "resolve named methods from this plugin and confirm any ambiguous source",
        )
    return text


def adapt(files: dict[str, bytes]) -> dict[str, bytes]:
    """Keep the comparison source intact and return distribution changes."""
    notice = NOTICE.read_bytes()
    if hashlib.sha256(notice).hexdigest() != NOTICE_HASH:
        raise ValueError("HumanLayer notice missing or changed")
    result = files.copy()
    result["skills/pr/LICENSE"] += b"\n" + notice
    for name in CALLS.keys() | set(SETUP_REFERENCES):
        path = f"skills/{name}/SKILL.md"
        result[path] = route_calls(name, files[path].decode()).encode()
    return result


def generate(repo: Path, *, pristine: bool = False) -> dict[str, bytes]:
    files = read_upstream(repo)
    validate(files)
    return files if pristine else adapt(files)


def compare(files: dict[str, bytes]) -> None:
    roots = [ROOT / "skills" / name for name in SKILLS] + [ROOT / "tools/imports/templates"]
    installed: dict[str, bytes] = {}
    for root in roots:
        if root.is_symlink() or root.resolve() != root:
            raise ValueError("Unexpected link in public import directory")
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ValueError("Unexpected link in public import")
            if path.is_file():
                installed[str(path.relative_to(ROOT))] = path.read_bytes()
    if installed != files:
        raise ValueError("Public imports differ. Regenerate into a fresh directory and review.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="Local mattpocock/skills Git checkout")
    parser.add_argument("--output", type=Path, help="Create a fresh directory instead of comparing")
    parser.add_argument("--pristine", action="store_true", help="Write upstream bytes only")
    args = parser.parse_args()
    if args.pristine and not args.output:
        parser.error("--pristine requires --output")
    try:
        files = generate(args.checkout, pristine=args.pristine)
        if args.output:
            args.output.mkdir()
            for name, data in files.items():
                path = args.output / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        else:
            compare(files)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"{len(files)} files across {len(SKILLS)} skills and setup templates")


if __name__ == "__main__":
    main()
