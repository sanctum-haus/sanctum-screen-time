import DeviceActivity
import Foundation

extension DeviceActivityName {
    static let sanctumCurfew = Self("sanctum.curfew")
    static let sanctumHold = Self("sanctum.hold")
    static let sanctumGrant = Self("sanctum.grant")
}

/// Manages local `DeviceActivityCenter` schedules so curfews, timed pauses, and
/// curfew overrides fire offline even when the app is terminated or on LTE.
enum ScheduleKeeper {
    /// Apple rejects `DeviceActivitySchedule` intervals shorter than 15 minutes.
    private static let minimumIntervalSeconds: TimeInterval = 15 * 60
    /// Keep one-shot intervals under 23 hours so start/end stay unambiguous.
    private static let maximumWindowSeconds: TimeInterval = 23 * 3600

    /// Reconcile registered `DeviceActivityCenter` schedules with `AgentStore`.
    /// Returns the number of active schedules installed.
    @discardableResult
    static func syncFromStore(now: Date = Date(), calendar: Calendar = .current) -> Int {
        let center = DeviceActivityCenter()
        var installed = 0

        // 1. Repeating curfew schedule (first lock schedule from policy).
        if let curfew = AgentStore.schedules.first(where: { $0.action == "lock" }) {
            let start = DateComponents(hour: curfew.startHour, minute: curfew.startMinute)
            let end = DateComponents(hour: curfew.endHour, minute: curfew.endMinute)
            let schedule = DeviceActivitySchedule(
                intervalStart: start,
                intervalEnd: end,
                repeats: curfew.repeats
            )
            center.stopMonitoring([.sanctumCurfew])
            do {
                try center.startMonitoring(.sanctumCurfew, during: schedule)
                installed += 1
            } catch {
                AgentStore.lastMonitorEvent = "curfew_schedule_err: \(error.localizedDescription)"
            }
        } else {
            center.stopMonitoring([.sanctumCurfew])
        }

        // 2. One-shot hold expiry schedule (fail-safe expiry invariant: always lifts
        //    offline at holdExpiresAt even if the Mac is unreachable).
        if let holdExp = AgentStore.holdExpiresAt, holdExp > now {
            if installOneShot(
                name: .sanctumHold,
                endDate: holdExp,
                now: now,
                calendar: calendar,
                center: center
            ) {
                installed += 1
            }
        } else {
            center.stopMonitoring([.sanctumHold])
        }

        // 3. One-shot override expiry schedule (re-arms curfew offline when grant ends).
        if let grantExp = AgentStore.grantUntil, grantExp > now {
            if installOneShot(
                name: .sanctumGrant,
                endDate: grantExp,
                now: now,
                calendar: calendar,
                center: center
            ) {
                installed += 1
            }
        } else {
            center.stopMonitoring([.sanctumGrant])
        }

        AgentStore.scheduleCount = installed
        return installed
    }

    static func stopAll() {
        DeviceActivityCenter().stopMonitoring([.sanctumCurfew, .sanctumHold, .sanctumGrant])
        AgentStore.scheduleCount = 0
    }

    private static func installOneShot(
        name: DeviceActivityName,
        endDate: Date,
        now: Date,
        calendar: Calendar,
        center: DeviceActivityCenter
    ) -> Bool {
        // Guarantee at least a 15-minute interval ending at exact `endDate`
        // (start may sit slightly before `now`, so iOS considers the interval
        // active and fires `intervalDidEnd` right at `endDate`).
        let duration = endDate.timeIntervalSince(now)
        let startDate: Date
        if duration < minimumIntervalSeconds {
            startDate = endDate.addingTimeInterval(-minimumIntervalSeconds)
        } else if duration > maximumWindowSeconds {
            startDate = endDate.addingTimeInterval(-maximumWindowSeconds)
        } else {
            startDate = now
        }

        let units: Set<Calendar.Component> = [.year, .month, .day, .hour, .minute, .second]
        let startComps = calendar.dateComponents(units, from: startDate)
        let endComps = calendar.dateComponents(units, from: endDate)
        let schedule = DeviceActivitySchedule(
            intervalStart: startComps,
            intervalEnd: endComps,
            repeats: false
        )
        center.stopMonitoring([name])
        do {
            try center.startMonitoring(name, during: schedule)
            return true
        } catch {
            AgentStore.lastMonitorEvent = "\(name.rawValue)_err: \(error.localizedDescription)"
            return false
        }
    }
}
