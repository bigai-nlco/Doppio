"""Install pinned detector assets without importing downloaded model code."""

import hashlib
import importlib.machinery
import json
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent / "var/turns"
MANIFEST = json.loads((HERE / "manifest.json").read_text())


def matches(path, digest):
    if not path.is_file() or path.is_symlink():
        return False
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() == digest


def verified(name):
    path = ASSETS / name
    if not matches(path, MANIFEST[name]["hash"]):
        raise ValueError(f"Missing or unverified asset: {name}")
    return path


def verified_package():
    # Relative imports may resolve to bytecode or native modules ahead of source.
    # Ignore non-executable files such as license notices left by older releases.
    package = ASSETS / "doppioturn/eot"
    files = {verified(name) for name in MANIFEST if name.startswith("doppioturn/eot/")}
    suffixes = tuple(importlib.machinery.all_suffixes())
    if package.is_symlink() or any(
        path.is_dir() or path.name.endswith(suffixes) for path in set(package.iterdir()) - files
    ):
        raise ValueError("Unexpected DoppioTurn package contents")
    return package


def install(name):
    record = MANIFEST[name]
    path = ASSETS / name
    if matches(path, record["hash"]):
        return
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        partial = Path(stage) / path.name
        subprocess.run(
            [
                "curl",
                "--disable",
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--proto",
                "=https",
                "--retry",
                "3",
                "--connect-timeout",
                "20",
                "--max-time",
                "1800",
                "--output",
                str(partial),
                record["url"],
            ],
            check=True,
        )
        if not matches(partial, record["hash"]):
            raise ValueError(f"Unverified asset: {name}")
        partial.replace(path)


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(install, MANIFEST))
    verified_package()
    print("Silero and DoppioTurn verified. See var/turns/doppioturn/LICENSE for terms.")
