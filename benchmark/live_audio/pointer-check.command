#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
app=".build/Doppio Live.app"
if [[ ! -x "$app/Contents/MacOS/Doppio Live" ]]; then
    echo 'Build a signed Doppio Live app first with bash benchmark/live_audio/build.sh'
    exit 1
fi
codesign --verify --deep --strict "$app"
exec open -gn "$app" --args --pointer-check-ui
