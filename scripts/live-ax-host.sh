#!/bin/bash
# Standalone identity so macOS grants the test only its disposable target.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
base="$PWD/var/ax-test"
developer="$(xcode-select -p)/Platforms/MacOSX.platform/Developer"
identity="${DOPPIO_SIGN_IDENTITY:-$(python3 scripts/mac_session.py identity)}"
host="$base/Doppio AX Tests.app"
contents="$host/Contents"
test="$contents/PlugIns/DoppioTests.xctest"
fixture="$contents/Helpers/Doppio AX Fixture.app"
mkdir -p "$contents/MacOS" "$contents/PlugIns" "$contents/Helpers"
cp mac/Fixtures/AXHost/Info.plist "$contents/Info.plist"
swift build --package-path mac --build-tests
ditto mac/.build/debug/DoppioTests.xctest "$test"
ditto "$base/Doppio AX Fixture.app" "$fixture"
xcrun swiftc -F "$developer/Library/Frameworks" -L "$developer/usr/lib" \
    -Xlinker -rpath -Xlinker "$developer/Library/Frameworks" \
    -Xlinker -rpath -Xlinker "$developer/usr/lib" \
    mac/Fixtures/AXHost/main.swift -o "$contents/MacOS/AXHost"
launch=()
if [[ ${DOPPIO_AX_FORM:-0} == 1 || ${DOPPIO_AX_FORM:-0} == pointer ]]; then
    launch+=(--env "DOPPIO_AX_FORM=$DOPPIO_AX_FORM")
fi
if [[ ${DOPPIO_AX_LIVE:-0} == 1 ]]; then
    app="${DOPPIO_AX_APP:-$PWD/.build/Doppio.app}"
    codesign --verify --deep --strict "$app"
    cp "$app/Contents/Helpers/doppio-service" "$contents/Helpers/doppio-service"
    codesign --verify --strict "$contents/Helpers/doppio-service"
    if [[ -n ${DOPPIO_DUPLEX_CLIPS:-} ]]; then
        launch+=(--env "DOPPIO_DUPLEX_CLIPS=$DOPPIO_DUPLEX_CLIPS")
    fi
    if [[ -n ${DOPPIO_AX_SPOKEN:-} ]]; then
        launch+=(--env "DOPPIO_AX_SPOKEN=$DOPPIO_AX_SPOKEN")
    fi
    if [[ -n ${DOPPIO_METRICS_PATH:-} ]]; then
        launch+=(--env "DOPPIO_METRICS_PATH=$DOPPIO_METRICS_PATH")
    fi
    launch+=(--env DOPPIO_AX_LIVE=1 --env "DOPPIO_ROOT=$PWD"
        --env "DOPPIO_CONFIG=${DOPPIO_CONFIG:-$PWD/config/credentials.yaml}"
        --env "DOPPIO_ENV=${DOPPIO_ENV:-$PWD/.env}")
fi
for bundle in "$test" "$fixture" "$host"; do
    codesign --force --sign "$identity" "$bundle"
done
codesign --verify --deep --strict "$host"
log="$(mktemp "$base/validation.XXXXXX")"
args=()
if [[ ${DOPPIO_AX_PROMPT:-0} == 1 ]]; then args+=(--args --request-fixture-access); fi
open -n -W --stdout "$log" --stderr "$log.err" ${launch[@]+"${launch[@]}"} "$host" ${args[@]+"${args[@]}"}
cat "$log"
if ! grep -qx 'AX fixture verified' "$log"; then
    echo "AX verification incomplete. Check the fixture permission and $log.err" >&2
    exit 1
fi
