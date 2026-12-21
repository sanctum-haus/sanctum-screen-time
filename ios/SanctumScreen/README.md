# SanctumScreen (iOS 17+)

Apple-native on-device Screen Time enforcement agent for Sanctum Force Flow.

## Architecture

Five targets generated from `project.yml` via XcodeGen:

1. `SanctumScreen` (`fyi.sanctum.screen`): pairing, `.child` FamilyControls authorization, always-allowed app picker, APNs registration, foreground and background policy sync.
2. `SanctumMonitor` (`fyi.sanctum.screen.monitor`): offline synchronous `DeviceActivityMonitor` applying and lifting `ManagedSettingsStore` shields on curfew, hold, and grant boundaries with zero network calls.
3. `SanctumPush` (`fyi.sanctum.screen.push`): `UNNotificationServiceExtension` verifying HMAC-SHA256 directives from visible `mutable-content: 1` APNs alerts, applying/lifting shields on LTE, scheduling an explicit on-device unlock time, and posting a confirmation beat (`source: "push_ext"`).
4. `SanctumShield` (`fyi.sanctum.screen.shield`): custom `ShieldConfigurationDataSource` showing the active reason and unlock clock.
5. `SanctumShieldAction` (`fyi.sanctum.screen.shieldaction`): `ShieldActionDelegate` that runs offline self-healing reconciliation before closing.

## Shared State (Zero-Portal Signing)

All five targets share compact state (`AgentState` JSON + agent bearer token) via the hardware-encrypted Shared Keychain access group `$(AppIdentifierPrefix)fyi.sanctum.screen` (`kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`). Because Apple automatically grants `keychain-access-groups: [<TEAM>.*]`, `xcodebuild -allowProvisioningUpdates` provisions all five targets with `FamilyControls` and `APNs` without manual Apple Developer Portal App Group clicks.

## Build and Install

```bash
# Recommended: via sanctum-cli (builds in clean scratch copy, verifies codesign)
sanctum apple screen-time build --mode device
sanctum apple screen-time install --device <slug>

# Direct script usage
chmod +x build.sh
./build.sh device-unsigned              # Compile-verify all 5 arm64 iOS targets
./build.sh device                       # Signed device build (auto-detects Xcode team)
./build.sh install <udid>               # Install onto USB-connected iPhone
```
