import Foundation
import UserNotifications

/// Thread-safe one-shot wrapper so `contentHandler` is invoked exactly once
/// even when `serviceExtensionTimeWillExpire()` races with the confirmation beat.
private final class DeliveryBox: @unchecked Sendable {
    private let lock = NSLock()
    private var delivered = false
    private let handler: (UNNotificationContent) -> Void
    private var content: UNMutableNotificationContent

    init(content: UNMutableNotificationContent, handler: @escaping (UNNotificationContent) -> Void) {
        self.content = content
        self.handler = handler
    }

    func updateBody(_ body: String, title: String? = nil) {
        lock.lock()
        if let title { content.title = title }
        content.body = body
        lock.unlock()
    }

    func deliverOnce() {
        lock.lock()
        guard !delivered else {
            lock.unlock()
            return
        }
        delivered = true
        let finalContent = content
        lock.unlock()
        handler(finalContent)
    }
}

/// Visible `mutable-content: 1` push extension (`SanctumPush`).
///
/// Runs even when the phone is on LTE or backgrounded:
/// 1. Verifies HMAC-SHA256 using the Keychain `agentToken` (rejects forged/stale pushes).
/// 2. Immediately applies or clears `ManagedSettingsStore` shields.
/// 3. Installs a local `DeviceActivityCenter` expiry schedule (fail-safe expiry invariant:
///    never an indefinite lockout if the Mac goes dark).
/// 4. Posts a bounded confirmation beat with `push_id` and `source: "push_ext"`
///    so `GET /screen/apple` reaches `confirmed` (closed-loop canary invariant).
final class NotificationService: UNNotificationServiceExtension {
    private var deliveryBox: DeliveryBox?

    override func didReceive(
        _ request: UNNotificationRequest,
        withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void
    ) {
        let mutable = (request.content.mutableCopy() as? UNMutableNotificationContent)
            ?? UNMutableNotificationContent()
        let box = DeliveryBox(content: mutable, handler: contentHandler)
        self.deliveryBox = box

        guard let token = KeychainStore.readToken(), !token.isEmpty else {
            AgentStore.lastPushError = "not_paired"
            box.updateBody("Open Sanctum Screen to pair this device.")
            box.deliverOnce()
            return
        }

        let now = Date()
        switch PushVerifier.verify(userInfo: request.content.userInfo, agentToken: token, now: now) {
        case .failure(let err):
            AgentStore.lastPushError = err.localizedDescription
            box.deliverOnce()
            return

        case .success(let directive):
            AgentStore.lastPushError = nil
            AgentStore.lastPushId = directive.pushId

            if directive.action == "lock" {
                let rawEnd = directive.expiresAt ?? now.addingTimeInterval(ShieldApplier.fallbackLockCapSeconds)
                let cappedEnd = min(rawEnd, now.addingTimeInterval(24 * 3600))
                let effectiveEnd = cappedEnd > now ? cappedEnd : now.addingTimeInterval(300)
                AgentStore.holdKind = directive.reason
                AgentStore.holdExpiresAt = effectiveEnd
                ShieldApplier.applyShield(
                    reason: directive.reason,
                    holdKind: directive.reason,
                    expiresAt: effectiveEnd
                )
                ScheduleKeeper.syncFromStore(now: now)
                box.updateBody(
                    "Screens paused until \(SanctumDateParser.shortClock(effectiveEnd)).",
                    title: "Sanctum Pause"
                )
            } else {
                AgentStore.holdKind = nil
                AgentStore.holdExpiresAt = nil
                if let grantEnd = directive.expiresAt, grantEnd > now {
                    AgentStore.grantUntil = grantEnd
                }
                let stillShielded = ShieldApplier.reconcileOffline(now: now)
                ScheduleKeeper.syncFromStore(now: now)
                if stillShielded {
                    box.updateBody("Curfew remains active.", title: "Sanctum Screen")
                } else if let grantEnd = directive.expiresAt, grantEnd > now {
                    box.updateBody(
                        "Screens open until \(SanctumDateParser.shortClock(grantEnd)).",
                        title: "Sanctum Open"
                    )
                } else {
                    box.updateBody("Screens are open.", title: "Sanctum Open")
                }
            }

            Task {
                _ = try? await PolicyClient.sendBeat(
                    source: "push_ext",
                    pushId: directive.pushId,
                    timeout: 6
                )
                box.deliverOnce()
            }
        }
    }

    override func serviceExtensionTimeWillExpire() {
        deliveryBox?.deliverOnce()
    }
}
