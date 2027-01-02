"""Generate disposable interruption clips for the opt-in signed native test."""

import asyncio
import os
import subprocess
import tempfile
from pathlib import Path

from .desktop_voice import spoken_clips


async def generate(directory):
    phrases = [
        "你好，给我一句简短的问候。",
        "嗯嗯，我在听，你继续说。",
        "小林，麻烦你关一下那边的门，我在跟同事说话。",
        "停一下，换成只回答三加四等于几。",
        "不用说了，停下。",
        "一周有几天？只回答数字。",
    ]
    for i, clip in enumerate(await spoken_clips(phrases)):
        await asyncio.to_thread(Path(directory, str(i)).write_bytes, clip)


def main():
    with tempfile.TemporaryDirectory(prefix="doppio-duplex-") as directory:
        asyncio.run(generate(directory))
        return subprocess.run(
            ["make", "live-ax-host"],
            env=dict(os.environ, DOPPIO_AX_LIVE="1", DOPPIO_DUPLEX_CLIPS=directory),
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
