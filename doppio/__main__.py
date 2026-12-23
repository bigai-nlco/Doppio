"""Composition root for the desktop helper and diagnostics."""

import argparse
import asyncio
import sys

from .adapters.doctor import doctor
from .adapters.stdio import serve, write
from .config import config_path, load
from .providers.desktop import DesktopModels
from .providers.gateway import Models


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command", choices=["serve", "doctor", "model-settings"], default="serve", nargs="?"
    )
    parser.add_argument(
        "--live", action="store_true", help="Send small live model probes (may incur charges)"
    )
    args = parser.parse_args()
    if args.command == "model-settings":
        from .adapters.model_settings import model_settings

        for response in model_settings():
            write(response)
        return 0
    try:
        config = load()
    except Exception as exc:
        message = f"Check {config_path()} ({type(exc).__name__})"
        if args.command == "serve":
            write({"event": "fatal", "message": message})
        else:
            print(message, file=sys.stderr)
        return 2
    provider = DesktopModels if args.command == "serve" else Models
    async with provider(config) as models:
        if args.command == "doctor":
            return await doctor(models, args.live)
        await serve(models)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
