#!/bin/bash
# Compile a separate development app. Keep the normal SwiftPM target and signed app untouched.
set -euo pipefail
cd "$(dirname "$0")/../.."
out="$PWD/.build/Doppio Live.app"
if [[ "${1:-}" == --candidate ]]; then
    out="$PWD/.build/Doppio Live.candidate"
fi
if [[ "${2:-}" == --browser-check ]]; then
    out="$PWD/.build/browser-check/Doppio Live.app"
    mkdir -p "$PWD/.build/browser-check"
fi
if [[ -e "$out" ]]; then
    echo "Already built: $out. Move it aside before rebuilding." >&2
    exit 1
fi
# Keep the Live bundle's designated requirement stable between test builds.
# An explicit identity may select a different installed certificate. Never
# substitute an ad-hoc signature when the keychain is locked or ambiguous.
identity="${DOPPIO_SIGN_IDENTITY:-}"
if [[ -z "$identity" ]]; then
    identity="$(security find-identity -v -p codesigning |
        awk '/"Apple Development:/ && length($2) == 40 { print $2 }')"
fi
if [[ -z "$identity" || "$identity" == "-" || "$identity" == *$'\n'* ]]; then
    echo "Set DOPPIO_SIGN_IDENTITY to one installed code signing identity." >&2
    exit 1
fi
mkdir -p .build
mkdir -p -m 700 var/live-audio
if [[ ! -f var/live-audio/credentials.yaml ]]; then
    (umask 077; cp -n config/credentials.yaml var/live-audio/credentials.yaml)
fi
stage="$(mktemp -d "$PWD/.build/live-audio-XXXXXX")/Doppio Live.app"
app="$stage/Contents"
mkdir -p "$app/MacOS" "$app/Resources"
cp mac/Info.plist "$app/"
plutil -replace CFBundleIdentifier -string dev.doppio.liveaudio "$app/Info.plist"
plutil -replace CFBundleName -string "Doppio Live" "$app/Info.plist"
plutil -replace CFBundleExecutable -string "Doppio Live" "$app/Info.plist"
cp mac/Resources/{clock.jsx,editor.js,Freefall-LICENSE.txt} LICENSE "$app/Resources/"
if [[ -f .build/Doppio.app/Contents/Resources/AppIcon.icns ]]; then
    cp .build/Doppio.app/Contents/Resources/AppIcon.icns "$app/Resources/"
fi
extra=()
if [[ "${2:-}" == "--browser-check" ]]; then
  extra=(-D BROWSER_CHECK benchmark/browser_use/BrowserCheck.swift)
fi
if [[ "${2:-}" == "--scene-check" ]]; then
  extra=(-D SCENE_CHECK benchmark/live_audio/SceneCheck.swift)
  cp benchmark/app_interaction/blender_window.py "$app/Resources/scene-observer.py"
fi
sources=()
while IFS= read -r -d '' file; do sources+=("$file"); done < <(find mac/Sources/Doppio -name '*.swift' -print0)
xcrun swiftc -swift-version 5 -module-name Doppio -whole-module-optimization \
    "${sources[@]}" benchmark/live_audio/{LiveAudio,PointerCheck,FolderCheck,WindowCheck}.swift ${extra[@]+"${extra[@]}"} -o "$app/MacOS/Doppio Live"
codesign --force --sign "$identity" --options runtime --entitlements mac/Doppio.entitlements "$stage"
codesign --verify --deep --strict "$stage"
codesign --display --verbose=2 "$stage" 2>&1 | grep '^Authority=' >/dev/null
mv "$stage" "$out"
echo "Built $out"
