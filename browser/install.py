"""Register the Doppio native host in a Chrome user data root, without editing preferences."""

import argparse
import base64
import hashlib
import json
import os
import shlex
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "dev.doppio.browser"
SUPPORT = Path.home() / "Library/Application Support"


def extension_id():
    public = json.loads((ROOT / "extension/manifest.json").read_text())["key"]
    digest = hashlib.sha256(base64.b64decode(public, validate=True)).hexdigest()[:32]
    return "".join(chr(97 + int(c, 16)) for c in digest)


def private(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Native service requires a private directory")


def save(path, body, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(body.encode())
        os.fchmod(file.fileno(), mode)
    os.replace(file.name, path)


def install(profile, client, state):
    private(state)
    if not client.is_file() or len(os.fsencode(state / "commands.sock")) >= 104:
        raise ValueError("Check the application executable or service directory length")
    endpoint = state / "native-host"
    origin = "chrome-extension://" + extension_id() + "/"
    command = [
        str(Path(sys.executable).resolve()),
        "-I",
        str(ROOT / "native_host.py"),
        str(state),
        str(client.resolve()),
        origin,
    ]
    save(endpoint, "#!/bin/sh\nexec " + shlex.join(command) + ' "$@"\n', 0o700)
    directory = profile / "NativeMessagingHosts"
    directory.mkdir(parents=True, exist_ok=True)
    config = dict(
        name=NAME,
        description="Doppio local browser actions",
        path=str(endpoint),
        type="stdio",
        allowed_origins=[origin],
    )
    save(directory / (NAME + ".json"), json.dumps(config, indent=2) + "\n", 0o600)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile-root", type=Path, default=SUPPORT / "Google/Chrome")
    parser.add_argument("--state", type=Path, default=SUPPORT / "Doppio/browser")
    parser.add_argument(
        "--client", type=Path, default=ROOT.parent / ".build/Doppio Live.app/Contents/MacOS/Doppio Live"
    )
    opt = parser.parse_args()
    install(opt.profile_root.absolute(), opt.client, opt.state.absolute())
    print("Registered Doppio native messaging host for extension", extension_id())
