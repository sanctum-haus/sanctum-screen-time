#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

CMD="${1:-sim}"
TEAM="${DEVELOPMENT_TEAM:-$(defaults read com.apple.dt.Xcode IDEProvisioningTeamManagerLastSelectedTeamID 2>/dev/null || true)}"
DERIVED="${DERIVED_DATA:-/tmp/SanctumScreen-DerivedData}"

gen() {
    command -v xcodegen >/dev/null || { echo "xcodegen not installed (brew install xcodegen)" >&2; exit 1; }
    xcodegen generate --spec project.yml
}

case "$CMD" in
    gen)
        gen
        ;;
    sim)
        gen
        xcodebuild \
            -project SanctumScreen.xcodeproj \
            -scheme SanctumScreen \
            -configuration Debug \
            -destination 'generic/platform=iOS Simulator' \
            -derivedDataPath "$DERIVED" \
            CODE_SIGNING_ALLOWED=NO \
            build
        ;;
    device-unsigned)
        gen
        xcodebuild \
            -project SanctumScreen.xcodeproj \
            -scheme SanctumScreen \
            -configuration Debug \
            -destination 'generic/platform=iOS' \
            -derivedDataPath "$DERIVED" \
            CODE_SIGNING_ALLOWED=NO \
            build
        ;;
    device)
        [ -n "$TEAM" ] || { echo "Set DEVELOPMENT_TEAM=<Apple Team ID> before building for device" >&2; exit 1; }
        gen
        xcodebuild \
            -project SanctumScreen.xcodeproj \
            -scheme SanctumScreen \
            -configuration Debug \
            -destination 'generic/platform=iOS' \
            -derivedDataPath "$DERIVED" \
            DEVELOPMENT_TEAM="$TEAM" \
            -allowProvisioningUpdates \
            -allowProvisioningDeviceRegistration \
            build
        ;;
    install)
        UDID="${2:-}"
        [ -n "$UDID" ] || { echo "Usage: $0 install <device-udid>" >&2; exit 1; }
        APP="$DERIVED/Build/Products/Debug-iphoneos/SanctumScreen.app"
        [ -d "$APP" ] || { echo "Build first: $0 device" >&2; exit 1; }
        xcrun devicectl device install app --device "$UDID" "$APP"
        ;;
    clean)
        rm -rf "$DERIVED" SanctumScreen.xcodeproj
        ;;
    *)
        echo "Usage: $0 [gen|sim|device-unsigned|device|install <udid>|clean]" >&2
        exit 1
        ;;
esac
