"""Pinned, local-only SkyDive-Arena assets shared by setup and the browser runner."""

import hashlib
from pathlib import Path

REVISION = "ea8252910bd03098c0fe0563aabea74e0f2f65fd"
ARENA = Path(__file__).resolve().parents[2] / "var" / "skydive-arena"
TREE_SHA256 = "ccdbdc5005426f116d8f2f84efb872840c51546afe0035daba95148952ab9e60"
TREE_SIZE = 34_108_501


def verify_assets(root=ARENA):
    """Check the original page, scripts and voice tracks before opening index.html."""
    if not root.is_dir() or root.is_symlink():
        raise ValueError("Run scripts/skydive-arena-setup.py first")
    digest = hashlib.sha256()
    remaining = TREE_SIZE
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Unexpected Arena resource")
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix()
        remaining -= path.stat().st_size
        if remaining < 0:
            raise ValueError("Unexpected Arena size")
        with path.open("rb") as stream:
            digest.update(name.encode() + b"\0" + hashlib.file_digest(stream, "sha256").digest())
    if digest.hexdigest() != TREE_SHA256:
        raise ValueError("Missing or changed Arena assets. Check scripts/skydive-arena-setup.py")
