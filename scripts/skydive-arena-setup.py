"""Install the pinned, unmodified SkyDive-Arena subtree under ignored var/."""

import argparse
import hashlib
import io
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark.skydive_arena import ARENA, REVISION, verify_assets  # noqa: E402

URL = f"https://codeload.github.com/MiG-NJU/MiniSkydive/zip/{REVISION}"
SIZE = 39_740_754
SHA256 = "e21ab0bf3b8a50298400cc6f0c47cde21cb388fa73f98c290505cf39a042552a"


def install(archive=None, destination=ARENA):
    if destination.exists():
        verify_assets(destination)
        return
    with archive.open("rb") if archive else urllib.request.urlopen(URL, timeout=90) as stream:
        data = stream.read(SIZE + 1)
    if len(data) != SIZE or hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Unexpected MiniSkydive archive")
    prefix = f"MiniSkydive-{REVISION}/skydive-arena/"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=destination.parent) as temp,
        zipfile.ZipFile(io.BytesIO(data)) as zip_,
    ):
        root = Path(temp) / "arena"
        for entry in zip_.infolist():
            if not entry.filename.startswith(prefix) or entry.is_dir():
                continue
            path = root / entry.filename.removeprefix(prefix)
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError("Invalid Arena path")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(zip_.read(entry))
        verify_assets(root)
        root.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Use a local copy of the pinned GitHub ZIP")
    args = parser.parse_args()
    try:
        install(args.archive)
    except (ValueError, OSError, zipfile.BadZipFile):
        parser.exit(1, "Arena setup failed. Check the pinned ZIP and existing var/skydive-arena/.\n")
    print(f"Verified SkyDive-Arena {REVISION} in var/skydive-arena/")


if __name__ == "__main__":
    main()
