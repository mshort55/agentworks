"""Verify disposable release archives and a synthetic OCI blob directory offline."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

from automation.agentworks.contracts import JsonObject
from tools import arm64_openshell


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "archive",
        "manifest",
        "config",
        "layer",
        "missing",
        "redirect",
        "blob-dir",
        "root",
        "amd64",
        "invalid-digest",
    ],
)
def test_development_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    blobs = tmp_path / "blobs" / "sha256"
    blobs.mkdir(parents=True)

    def store(data: bytes) -> JsonObject:
        digest = sha256(data).hexdigest()
        (blobs / digest).write_bytes(data)
        return dict(size=len(data), digest=f"sha256:{digest}")

    archive = tmp_path / "cli.tar.gz"
    archive.write_bytes(b"original")
    monkeypatch.setattr(
        arm64_openshell, "ARCHIVES", {archive.name: (8, sha256(b"original").hexdigest())}
    )
    images: dict[str, tuple[int, str]] = {}
    expected: list[str] = []
    paths = {"archive": archive}
    for name in ["sandbox", "supervisor"]:
        arch = "amd64" if fault == "amd64" and name == "supervisor" else "arm64"
        config = store(json.dumps(dict(os="linux", architecture=arch, name=name)).encode())
        layer = store(name.encode())
        if name == "supervisor" and fault == "invalid-digest":
            layer["digest"] += "-invalid"
        manifest = store(json.dumps(dict(config=config, layers=[store(b"base"), layer])).encode())
        images[name] = manifest["size"], manifest["digest"].split(":")[1]
        expected.append(f"{name}@{manifest['digest']}")
        if name == "supervisor":
            paths["manifest"] = blobs / images[name][1]
            paths["config"] = blobs / config["digest"].split(":")[1]
            paths["layer"] = blobs / layer["digest"].split(":")[1]
    monkeypatch.setattr(arm64_openshell, "IMAGES", images)

    if fault == "none":
        assert arm64_openshell.verify(tmp_path) == expected
        return

    if fault == "amd64":
        with pytest.raises(ValueError, match="linux/arm64"):
            arm64_openshell.verify(tmp_path)
        return

    if fault == "invalid-digest":
        with pytest.raises(ValueError, match="Expected a SHA-256 blob digest"):
            arm64_openshell.verify(tmp_path)
        return

    if fault in ("blob-dir", "root"):
        if fault == "root":
            root = tmp_path / "link"
            root.symlink_to(tmp_path)
        else:
            root = tmp_path
            blobs.symlink_to(blobs.rename(tmp_path / "elsewhere"))
        with pytest.raises(ValueError, match="Redirected"):
            arm64_openshell.verify(root)
        return

    target = paths.get(fault, paths["layer"])
    if fault == "missing":
        target.unlink()
    elif fault == "redirect":
        target.symlink_to(target.rename(tmp_path / "other"))
    else:
        target.write_bytes(b"!" * target.stat().st_size)
    with pytest.raises(ValueError, match=target.name):
        arm64_openshell.verify(tmp_path)
