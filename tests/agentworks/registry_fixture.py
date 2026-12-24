"""Disposable private registry. Only the Docker command sees tags and digests."""

import json
import time
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path


def publish(home: Path, version: str, digest: str) -> None:
    asset = dict(
        name="codex-package-x86_64-unknown-linux-musl.tar.gz",
        state="uploaded",
        digest="sha256:" + digest,
    )
    release = dict(tag_name="rust-v" + version, draft=False, prerelease=False, assets=[asset])
    (home / "latest.json").write_text(json.dumps(release))


def approve(
    home: Path, env: dict[str, str], config: Mapping[str, object], **changes: object
) -> None:
    path = home / "approved-registry.json"
    observed = int(time.time())
    evidence = dict(
        destination="registry.test/dev/worker",
        gateway_id=config["gateway_id"],
        owner_id=11,
        observed=observed,
        expires=observed + 3600,
        visibility="private",
        docker_push="allowed",
        gateway_pull="allowed",
        gateway_push="PermissionDenied",
        gateway_permissions=["pull"],
        builds=json.loads((home / "registry").read_bytes()),
    )
    path.write_text(json.dumps(evidence | changes))
    path.chmod(0o600)
    env.update(
        AGENTWORKS_REGISTRY_EVIDENCE=str(path),
        AGENTWORKS_REGISTRY_SHA256=sha256(path.read_bytes()).hexdigest(),
    )


def handle(root: Path, name: str, args: list[str], failure: str) -> None:
    if name != "docker" or args[:1] != ["buildx"]:
        return
    registry = root / "registry"
    records = json.loads(registry.read_bytes())
    if args[1:3] == ["imagetools", "inspect"]:
        ref = args[3]
        if failure == "registry-timeout":
            raise SystemExit("sensitive: network timeout")
        if "@" in ref:
            digest = ref.split("@")[1]
            assert digest in records.values()
            if failure == "digest-disagreement":
                digest = "sha256:" + "e" * 64
        else:
            digest = records.get(ref.rsplit(":", 1)[1])
            if failure in ("digest-change", "unknown-tag"):
                digest = "sha256:" + "b" * 64
        if digest is None:
            raise SystemExit(f"ERROR: {ref}: not found")
        print("Name:    " + ref)
        print("Digest:  " + digest)
        raise SystemExit()
    assert args[:5] == ["buildx", "build", "--platform", "linux/amd64", "--push"]
    context = Path(args[-1])
    assert sorted(p.name for p in context.iterdir()) == ["Dockerfile", "jira.lock"]
    recipe = (context / "Dockerfile").read_text()
    assert "--require-hashes" in recipe
    assert "ARG CODEX_VERSION\nARG CODEX_SHA256\n" in recipe
    assert not any(b"sensitive" in f.read_bytes() for f in context.iterdir())
    tag = args[args.index("--tag") + 1].split(":")[1]
    assert "AGENTWORKS_BUILD=" + tag in args
    assert any(
        arg.startswith("AGENTWORKS_BASE=registry.test/dev/base@sha256:")
        and len(arg.split(":")[-1]) == 64
        for arg in args
    )
    with (root / "builds").open("a") as out:
        print(tag, file=out)
    digest = "sha256:" + sha256(tag.encode()).hexdigest()
    registry.write_text(json.dumps(json.loads(registry.read_bytes()) | {tag: digest}))
    Path(args[args.index("--metadata-file") + 1]).write_text(
        json.dumps({"containerimage.digest": digest})
    )
    raise SystemExit()
