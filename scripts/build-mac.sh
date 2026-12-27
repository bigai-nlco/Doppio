#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mode=publish
case "${1:-}" in
    --candidate) mode=candidate; set -- --standalone ;;
    --standalone|"") ;;
    *) echo "usage: build-mac.sh [--standalone|--candidate]" >&2; exit 2 ;;
esac
swift build --package-path mac -c release
out="$PWD/.build"
mkdir -p "$out"
stage="$(mktemp -d "$out/assemble-XXXXXX")"
app="$stage/Doppio.app"
preserve_rollback() {
    # Only the live output should be discoverable as an application by Launch Services.
    if [ -d "$app" ]; then mv "$app" "$stage/incomplete-bundle"; fi
    if [ ! -e "$out/Doppio.app" ] && [ -d "$stage/rollback-bundle" ]; then
        mv "$stage/rollback-bundle" "$out/Doppio.app"
    fi
}
trap preserve_rollback EXIT
resources="$app/Contents/Resources"
mkdir -p "$app/Contents/MacOS" "$resources"
cp mac/Info.plist "$app/Contents/"
cp mac/.build/release/Doppio "$app/Contents/MacOS/"
cp mac/Resources/{clock.jsx,editor.js,Freefall-LICENSE.txt} "$resources/"
cp LICENSE "$resources/LICENSE.txt"
cp config/credentials.example.yaml "$resources/"
icons="$stage/AppIcon.iconset"
mkdir -p "$icons"
# Execute the unbundled renderer so Launch Services never learns a transient app path.
mac/.build/release/Doppio --render-icon "$stage/mascot.png"
for scale in 16 32 128 256 512; do
    sips -z "$scale" "$scale" "$stage/mascot.png" --out "$icons/icon_${scale}x${scale}.png" >/dev/null
    double=$((scale * 2))
    sips -z "$double" "$double" "$stage/mascot.png" --out "$icons/icon_${scale}x${scale}@2x.png" >/dev/null
done
iconutil -c icns "$icons" -o "$resources/AppIcon.icns"
identity="${DOPPIO_SIGN_IDENTITY:-$(python3 scripts/mac_session.py identity)}"
if [ "${1:-}" = "--standalone" ]; then
    # Drop the linker's local object paths before applying the final bundle signature.
    /usr/bin/strip -S "$app/Contents/MacOS/Doppio"
    uv sync --frozen --group packaging --python 3.13
    .venv/bin/python scripts/inventory.py "$resources"
    args=()
    if [ "$identity" != "-" ]; then args+=(--codesign-identity "$identity"); fi
    .venv/bin/pyinstaller --noconfirm --log-level WARN --onefile --exclude-module benchmark --exclude-module tests --name doppio-service \
        --paths "$PWD" --distpath "$app/Contents/Helpers" --workpath "$stage/work" \
        --specpath "$stage" ${args[@]+"${args[@]}"} scripts/service.py
    helper="$app/Contents/Helpers/doppio-service"
    codesign --verify --strict "$helper"
    DOPPIO_CONFIG="$PWD/config/credentials.example.yaml" DOPPIO_ENV=/dev/null \
        "$helper" serve </dev/null | grep '"event":"ready"' >/dev/null
fi
codesign --force --options runtime --entitlements mac/Doppio.entitlements --sign "$identity" "$app"
codesign --verify --deep --strict "$app"
if [ "${1:-}" = "--standalone" ]; then
    ditto -c -k --norsrc --noextattr --keepParent "$app" "$stage/Doppio-mac.zip"
    .venv/bin/python scripts/audit_release.py "$stage/Doppio-mac.zip"
fi
python3 scripts/mac_session.py "$mode" "$stage"
