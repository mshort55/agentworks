# Modified for agentworks distribution. See NOTICE.
"""Executed by the pinned workflow in an isolated interpreter before loading the release."""
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import sys

paths = [Path(name) for name in ("factory.json", "worker.json", "bootstrap.py")]
for folder in ("agentworks", ".github"):
    for path in Path(folder).rglob("*"):
        if path.is_symlink():
            sys.exit("Unexpected release symlink")
        if path.is_file():
            paths.append(path)
manifest = {str(p): sha256(p.read_bytes()).hexdigest() for p in paths}
pin = sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
if pin != os.environ["AGENTWORKS_RELEASE_SHA256"] or any(p.is_symlink() for p in paths):
    sys.exit("Unexpected agentworks release")
sys.path.append(str(Path.cwd()))
runpy.run_module("agentworks.actions", run_name="__main__")
