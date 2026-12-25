"""Verify local OpenShell 0.1.12 development inputs for Linux ARM64 offline."""

import argparse
import json
import re
from hashlib import file_digest, sha256
from pathlib import Path

from automation.agentworks.contracts import JsonObject

# Byte counts and SHA-256 from the GitHub v0.1.12 release and the linux/arm64
# descriptors of the two Quay 0.1.12 indexes. Never resolve tags at check time.
ARCHIVES = {
    "openshell-aarch64-unknown-linux-musl.tar.gz": (
        10531552,
        "8eb74835466f39ca82d053462441680704b858410eacc42a9d5d9b735ea9f6bd",
    ),
    "openshell-gateway-aarch64-unknown-linux-gnu.tar.gz": (
        46352520,
        "bff0f1361bcf15a30f87785aff6ae8882ed9a087662b0a57edb7fd008fdc1599",
    ),
    "openshell-driver-docker-aarch64-unknown-linux-gnu.tar.gz": (
        7104293,
        "4e9e7d5cf543296038d632f5d9b785417246a631b7d93c766fc61215632632de",
    ),
}
IMAGES = {
    "quay.io/ai-openshell/sandbox": (
        480,
        "922a8626cf226c9973151238a4970226b8b4e8fce43c56b9382b84d3864137cc",
    ),
    "quay.io/ai-openshell/supervisor": (
        3132,
        "9c49eee1202c158bbec5680f56167cd34a53eafb0883108622104ef811dd73ee",
    ),
}


def check(path: Path, size: int, digest: str, *, metadata: bool = False) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        raise ValueError(f"Missing, redirected or wrong size: {path}")
    with path.open("rb") as stream:
        data = stream.read() if metadata else b""
        actual = sha256(data) if metadata else file_digest(stream, "sha256")
        if actual.hexdigest() != digest:
            raise ValueError(f"Wrong SHA-256: {path}")
        return data


def verify(bundle: Path) -> list[str]:
    """Return immutable references only after both images and all archives match."""
    if bundle.is_symlink():
        raise ValueError("Redirected bundle directory")
    for name, (size, digest) in ARCHIVES.items():
        check(bundle / name, size, digest)

    blobs = bundle / "blobs" / "sha256"
    if blobs.parent.is_symlink() or blobs.is_symlink():
        raise ValueError("Redirected blob directory")

    def blob(descriptor: JsonObject, *, metadata: bool = False) -> bytes:
        match = re.fullmatch("sha256:([0-9a-f]{64})", descriptor["digest"])
        if not match:
            raise ValueError("Expected a SHA-256 blob digest")
        digest = match[1]
        return check(blobs / digest, descriptor["size"], digest, metadata=metadata)

    references: list[str] = []
    for name, (size, digest) in IMAGES.items():
        manifest = json.loads(check(blobs / digest, size, digest, metadata=True))
        config = json.loads(blob(manifest["config"], metadata=True))
        if (config["os"], config["architecture"]) != ("linux", "arm64"):
            raise ValueError(f"Expected linux/arm64: {name}")
        for layer in manifest["layers"]:
            blob(layer)
        references.append(f"{name}@sha256:{digest}")
    return references


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    try:
        for reference in verify(args.bundle):
            print(reference)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Cannot verify OpenShell inputs: {exc}\n")
