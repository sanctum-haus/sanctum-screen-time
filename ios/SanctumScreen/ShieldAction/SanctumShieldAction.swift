import Foundation
import ManagedSettings

/// Handles button taps on the Sanctum shield screen.
///
/// Runs a synchronous offline reconciliation first: if a timed pause already
/// expired while the device was asleep or offline, tapping OK clears the shield
/// immediately (self-healing expiry invariant).
final class SanctumShieldAction: ShieldActionDelegate {
    private func handleTap(completionHandler: @escaping (ShieldActionResponse) -> Void) {
        let stillShielded = ShieldApplier.reconcileOffline()
        if !stillShielded {
            ScheduleKeeper.syncFromStore()
            completionHandler(.none)
            return
        }
        completionHandler(.close)
    }

    override func handle(
        action: ShieldAction,
        for application: ApplicationToken,
        completionHandler: @escaping (ShieldActionResponse) -> Void
    ) {
        handleTap(completionHandler: completionHandler)
    }

    override func handle(
        action: ShieldAction,
        for webDomain: WebDomainToken,
        completionHandler: @escaping (ShieldActionResponse) -> Void
    ) {
        handleTap(completionHandler: completionHandler)
    }

    override func handle(
        action: ShieldAction,
        for category: ActivityCategoryToken,
        completionHandler: @escaping (ShieldActionResponse) -> Void
    ) {
        handleTap(completionHandler: completionHandler)
    }
}
