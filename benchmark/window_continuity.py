"""Opt-in model and AppKit test using disposable windows and synthesized speech."""

import asyncio
import os
import subprocess
import tempfile
from pathlib import Path

from .desktop_voice import spoken_clips


def main():
    prompts = ("请看前台邮件窗口，收件箱旁边的数字是多少？只回复数字，不要操作。", "现在把它关掉。")
    with tempfile.TemporaryDirectory(prefix="doppio-clips-") as directory:
        for index, clip in enumerate(asyncio.run(spoken_clips(prompts))):
            Path(directory, str(index)).write_bytes(clip)
        env = os.environ.copy()
        env.setdefault("DOPPIO_ROOT", str(Path.cwd()))
        env.update(DOPPIO_WINDOW_LIVE="1", DOPPIO_SYNTHETIC_CLIPS=directory)
        return subprocess.run(
            ["swift", "test", "--package-path", "mac", "--filter", "WindowContinuityLiveTests"],
            env=env,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
