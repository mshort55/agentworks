"""Internal entry point for the isolated Playground double."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from acceptance.playground.command import main

if __name__ == "__main__":
    os.umask(0o077)
    if not os.environ.get("PLAYGROUND_DOUBLE"):
        raise SystemExit("Only simulated service records are supported")
    main(sys.argv[1:])
