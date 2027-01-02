"""Source-only entry point for Bridge's python -m doppio, isolated from the shipped app."""

import asyncio
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    os.chdir(root)
    sys.path[0] = str(root)
    from benchmark.live_session import STATE, serve
    from doppio.__main__ import main
    from doppio.config import config_path

    if config_path() != STATE / "credentials.yaml":
        sys.exit(2)
    sys.exit(asyncio.run(main(desktop=serve)))
