import DeviceActivity
import Foundation

/// Offline, synchronous DeviceActivity monitor extension.
///
/// iOS isolates DeviceActivityMonitor extensions from the network and terminates
/// them immediately upon return. All state comes from App Group (`AgentStore`)
/// and is evaluated deterministically via `ShieldApplier.reconcileOffline()`.
final class SanctumMonitor: DeviceActivityMonitor {
    override func intervalDidStart(for activity: DeviceActivityName) {
        super.intervalDidStart(for: activity)
        let shielded = ShieldApplier.reconcileOffline()
        AgentStore.lastMonitorEvent = "start:\(activity.rawValue) shielded=\(shielded) at \(SanctumDateParser.shortClock(Date()))"
    }

    override func intervalDidEnd(for activity: DeviceActivityName) {
        super.intervalDidEnd(for: activity)
        let shielded = ShieldApplier.reconcileOffline()
        AgentStore.lastMonitorEvent = "end:\(activity.rawValue) shielded=\(shielded) at \(SanctumDateParser.shortClock(Date()))"
    }
}
