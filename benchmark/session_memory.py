"""Opt-in continuous AppKit document tests with generated speech and real ASR."""

import asyncio
import os
import subprocess
import tempfile
from pathlib import Path

from .desktop_voice import spoken_clips

SPOKEN = (
    "请在光标处输入，今天阳光很好。",
    "接着在末尾追加一句，明天一起去爬山。",
    "在这个空白文档里直接写一则六十字以内的中文会议通知，时间是周三下午三点，地点在青松会议室。不要发送。",
    "请在正文中输入今天下午开会。",
    "把刚刚输入的那句话改成明天上午开会。",
)


def generate(directory):
    for index, clip in enumerate(asyncio.run(spoken_clips(SPOKEN))):
        Path(directory, str(index)).write_bytes(clip)


def main():
    with tempfile.TemporaryDirectory(prefix="doppio-memory-") as directory:
        generate(directory)
        env = os.environ.copy()
        env.setdefault("DOPPIO_ROOT", str(Path.cwd()))
        env["DOPPIO_MEMORY_LIVE"] = directory
        return subprocess.run(
            ["swift", "test", "--package-path", "mac", "--filter", "SessionMemoryLiveTests"],
            env=env,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
