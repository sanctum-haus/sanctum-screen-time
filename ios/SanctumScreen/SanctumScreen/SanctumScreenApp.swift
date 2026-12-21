import SwiftUI

@main
struct SanctumScreenApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            ContentView()
        }
        .onChange(of: scenePhase) { _, newPhase in
            if newPhase == .active {
                ShieldApplier.reconcileOffline()
                ScheduleKeeper.syncFromStore()
                if KeychainStore.readToken() != nil {
                    Task {
                        _ = try? await PolicyClient.syncPolicyAndReport(source: "app")
                        NotificationCenter.default.post(name: .sanctumStateDidChange, object: nil)
                    }
                }
            } else if newPhase == .background {
                AppDelegate.scheduleBackgroundRefresh()
            }
        }
    }
}
