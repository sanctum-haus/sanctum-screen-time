import FamilyControls
import Foundation
import ManagedSettings

/// Synchronous, 100% offline ManagedSettings shield controller.
///
/// Safe to invoke from the main app, `SanctumPush`, `SanctumMonitor`, and
/// `SanctumShieldAction` without touching the network.
enum ShieldApplier {
    static let storeName = ManagedSettingsStore.Name("sanctum.policy")
    /// Safety cap: a pushed lock without a parseable end time never
    /// traps the child indefinitely.
    static let fallbackLockCapSeconds: TimeInterval = 4 * 3600

    private static var store: ManagedSettingsStore {
        ManagedSettingsStore(named: storeName)
    }

    /// Apply the on-device shield for everything outside the parent's always-allowed list.
    static func applyShield(reason: String, holdKind: String? = nil, expiresAt: Date? = nil) {
        let allowed = AgentStore.alwaysAllowedSelection
        let s = store
        s.shield.applicationCategories = .all(except: allowed.applicationTokens)
        s.shield.webDomainCategories = .all(except: allowed.webDomainTokens)
        s.shield.applications = nil
        s.shield.webDomains = nil

        AgentStore.shielded = true
        AgentStore.lastMode = "lock"
        AgentStore.reason = reason
        if let holdKind {
            AgentStore.holdKind = holdKind
        }
        if let expiresAt {
            AgentStore.holdExpiresAt = expiresAt
        }
    }

    /// Remove all shields managed by SanctumScreen.
    static func clearShield(reason: String = "open") {
        let s = store
        s.clearAllSettings()
        AgentStore.shielded = false
        AgentStore.lastMode = "allow"
        AgentStore.reason = reason
    }

    /// Deterministic offline state machine evaluated on every schedule boundary,
    /// push event, foreground resume, and shield button press.
    ///
    /// Precedence matches `screen_time.py:_compute_agent_policy`:
    /// 1. Active explicit hold (`holdExpiresAt > now`) -> LOCK (even over grant).
    /// 2. Expired hold -> cleared automatically offline (fail-safe expiry invariant).
    /// 3. Active repeating curfew schedule -> LOCK unless `grantUntil > now`.
    /// 4. Otherwise -> OPEN.
    @discardableResult
    static func reconcileOffline(now: Date = Date(), calendar: Calendar = .current) -> Bool {
        // 1. Check active hold first.
        if let holdExp = AgentStore.holdExpiresAt {
            if holdExp > now {
                let reason = AgentStore.holdKind ?? AgentStore.reason ?? "hold"
                applyShield(reason: reason, holdKind: AgentStore.holdKind, expiresAt: holdExp)
                return true
            }
            // Hold expired offline -> drop it cleanly.
            AgentStore.holdKind = nil
            AgentStore.holdExpiresAt = nil
        }

        // 2. Drop expired grant.
        if let grantExp = AgentStore.grantUntil, grantExp <= now {
            AgentStore.grantUntil = nil
        }

        // 3. Evaluate repeating curfew schedules.
        let curfewActive = AgentStore.schedules.contains { sched in
            sched.action == "lock" && sched.contains(now, calendar: calendar)
        }

        if curfewActive {
            if let grantExp = AgentStore.grantUntil, grantExp > now {
                clearShield(reason: "override")
                return false
            }
            applyShield(reason: "curfew")
            return true
        }

        clearShield(reason: "open")
        return false
    }
}
