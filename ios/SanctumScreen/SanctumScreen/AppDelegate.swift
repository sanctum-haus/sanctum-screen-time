import BackgroundTasks
import UIKit
import UserNotifications

extension Notification.Name {
    static let sanctumStateDidChange = Notification.Name("fyi.sanctum.screen.stateDidChange")
}

final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    static let refreshTaskId = "fyi.sanctum.screen.refresh"

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        BGTaskScheduler.shared.register(
            forTaskWithIdentifier: Self.refreshTaskId,
            using: nil
        ) { task in
            self.handleAppRefresh(task: task as? BGAppRefreshTask)
        }
        Self.scheduleBackgroundRefresh()
        if KeychainStore.readToken() != nil {
            Self.requestPushRegistration()
        }
        return true
    }

    static func requestPushRegistration() {
        UNUserNotificationCenter.current().requestAuthorization(
            options: [.alert, .sound, .badge]
        ) { granted, _ in
            guard granted else { return }
            DispatchQueue.main.async {
                UIApplication.shared.registerForRemoteNotifications()
            }
        }
    }

    static func scheduleBackgroundRefresh() {
        let req = BGAppRefreshTaskRequest(identifier: refreshTaskId)
        req.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(req)
    }

    private func handleAppRefresh(task: BGAppRefreshTask?) {
        Self.scheduleBackgroundRefresh()
        guard let task else { return }
        let work = Task {
            ShieldApplier.reconcileOffline()
            ScheduleKeeper.syncFromStore()
            if KeychainStore.readToken() != nil {
                _ = try? await PolicyClient.syncPolicyAndReport(source: "bg_refresh")
            }
            NotificationCenter.default.post(name: .sanctumStateDidChange, object: nil)
            task.setTaskCompleted(success: true)
        }
        task.expirationHandler = {
            work.cancel()
        }
    }

    func application(
        _ application: UIApplication,
        didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data
    ) {
        let hex = deviceToken.map { String(format: "%02x", $0) }.joined()
        AgentStore.apnsToken = hex
        AgentStore.apnsEnv = AgentStore.defaultApnsEnv
        NotificationCenter.default.post(name: .sanctumStateDidChange, object: nil)
        if KeychainStore.readToken() != nil {
            Task {
                _ = try? await PolicyClient.sendBeat(source: "app", pushId: nil, timeout: 8)
                NotificationCenter.default.post(name: .sanctumStateDidChange, object: nil)
            }
        }
    }

    func application(
        _ application: UIApplication,
        didFailToRegisterForRemoteNotificationsWithError error: Error
    ) {
        AgentStore.lastPushError = "apns_reg: \(error.localizedDescription)"
        NotificationCenter.default.post(name: .sanctumStateDidChange, object: nil)
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        NotificationCenter.default.post(name: .sanctumStateDidChange, object: nil)
        return [.banner, .sound]
    }
}
