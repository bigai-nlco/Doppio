#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
state="$PWD/var/live-audio"
runner="$state/session-run"
executable="$PWD/.build/Doppio Live.app/Contents/MacOS/Doppio Live"
if [[ "${1:-}" == --app-only ]]; then
    if [[ ! -S "$state/trace.sock" || ! -S "$state/native.sock" ]]; then
        echo "No running Live relay found. Run start.command without --app-only." >&2
        exit 1
    fi
    if ps -axo comm= | grep -Fx -- "$executable" >/dev/null; then
        echo "Quit the existing Doppio Live app before relaunching with the session log." >&2
        exit 1
    fi
fi
if [[ ! -x "$executable" ]]; then
    bash benchmark/live_audio/build.sh
fi
mkdir -p -m 700 "$runner"
[[ -L "$runner/.venv" ]] || ln -s "$PWD/.venv" "$runner/.venv"
[[ -L "$runner/doppio.py" ]] || ln -s "$PWD/benchmark/live_audio/runner.py" "$runner/doppio.py"
open --env "DOPPIO_ROOT=$runner" --env "DOPPIO_METRICS_PATH=$state/session.jsonl" ".build/Doppio Live.app"
if [[ "${1:-}" == --app-only ]]; then
    exit 0
fi
exec .venv/bin/python -m benchmark.live_audio "$@"
