import FamilyControls
import SwiftUI

struct ContentView: View {
    @State private var baseURL: String = AgentStore.baseURL
    @State private var deviceKey: String = AgentStore.device
    @State private var pairingCode: String = ""
    @State private var isPaired: Bool = KeychainStore.readToken() != nil
    @State private var selection: FamilyActivitySelection = AgentStore.alwaysAllowedSelection
    @State private var showPicker: Bool = false
    @State private var showUnpairConfirm: Bool = false
    @State private var busy: Bool = false
    @State private var statusBanner: String?

    // Snapshot fields refreshed from App Group / FamilyControls
    @State private var authState: String = AgentStore.authorizationString
    @State private var shielded: Bool = AgentStore.shielded
    @State private var reason: String = AgentStore.reason ?? "open"
    @State private var holdExpiresAt: Date? = AgentStore.holdExpiresAt
    @State private var grantUntil: Date? = AgentStore.grantUntil
    @State private var scheduleCount: Int = AgentStore.scheduleCount
    @State private var apnsReady: Bool = AgentStore.apnsToken != nil
    @State private var apnsEnv: String = AgentStore.apnsEnv
    @State private var lastSyncAt: Date? = AgentStore.lastSyncAt
    @State private var lastPushId: String? = AgentStore.lastPushId
    @State private var lastPushAckedAt: Date? = AgentStore.lastPushAckedAt
    @State private var lastPushError: String? = AgentStore.lastPushError
    @State private var lastMonitorEvent: String? = AgentStore.lastMonitorEvent

    var body: some View {
        NavigationStack {
            Form {
                statusSection
                setupSection
                if isPaired {
                    actionsSection
                }
                diagnosticsSection
            }
            .navigationTitle("Sanctum Screen")
            .familyActivityPicker(isPresented: $showPicker, selection: $selection)
            .onChange(of: selection) { _, updated in
                AgentStore.alwaysAllowedSelection = updated
                if AgentStore.shielded {
                    ShieldApplier.reconcileOffline()
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: .sanctumStateDidChange)) { _ in
                refreshSnapshot()
            }
            .onAppear {
                refreshSnapshot()
            }
            .alert("Unpair this iPhone?", isPresented: $showUnpairConfirm) {
                Button("Unpair", role: .destructive) { unpair() }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("Removes the Keychain token, clears shields, and stops schedules.")
            }
        }
    }

    private var statusSection: some View {
        Section("Status") {
            LabeledContent("Shield") {
                Text(shielded ? "LOCKED (\(reason))" : "OPEN")
                    .fontWeight(.semibold)
                    .foregroundStyle(shielded ? .red : .green)
            }
            LabeledContent("FamilyControls") {
                Text(authState)
                    .foregroundStyle(authState == "authorized" ? .green : .orange)
            }
            LabeledContent("Push (APNs)") {
                Text(apnsReady ? "Ready (\(apnsEnv))" : "Not registered")
                    .foregroundStyle(apnsReady ? .green : .secondary)
            }
            LabeledContent("Schedules") {
                Text("\(scheduleCount) installed")
            }
            if let holdEnd = holdExpiresAt, holdEnd > Date() {
                LabeledContent("Pause Ends") {
                    Text(SanctumDateParser.shortClock(holdEnd))
                }
            }
            if let grantEnd = grantUntil, grantEnd > Date() {
                LabeledContent("Override Until") {
                    Text(SanctumDateParser.shortClock(grantEnd))
                }
            }
            if let banner = statusBanner {
                Text(banner)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private var setupSection: some View {
        Section("Setup") {
            Button("1. Authorize Screen Time (Child)") {
                Task { await authorizeChild() }
            }
            .disabled(busy)

            Button("2. Always-Allowed Apps (\(selection.applicationTokens.count) apps)") {
                showPicker = true
            }

            TextField("Server URL", text: $baseURL)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .keyboardType(.URL)
                .onChange(of: baseURL) { _, v in AgentStore.baseURL = v }

            TextField("Device Key", text: $deviceKey)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .onChange(of: deviceKey) { _, v in AgentStore.device = v }

            if !isPaired {
                HStack {
                    TextField("Pairing Code", text: $pairingCode)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    Button("Pair") {
                        Task { await pairDevice() }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(busy || pairingCode.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            } else {
                LabeledContent("Pairing") {
                    Text("Paired in Keychain")
                        .foregroundStyle(.green)
                }
            }
        }
    }

    private var actionsSection: some View {
        Section("Controls & Self-Test") {
            Button("Sync Policy Now") {
                Task { await syncNow() }
            }
            .disabled(busy)

            Button("Refresh Push Registration") {
                AppDelegate.requestPushRegistration()
                statusBanner = "Requested APNs token from Apple."
            }

            Button("Test 60s Local Shield") {
                testLocalShield()
            }
            .disabled(busy || authState != "authorized")

            Button("Unpair Device", role: .destructive) {
                showUnpairConfirm = true
            }
            .disabled(busy)
        }
    }

    private var diagnosticsSection: some View {
        Section("Diagnostics") {
            LabeledContent("App Version", value: AgentStore.appVersionString)
            if let sync = lastSyncAt {
                LabeledContent("Last Sync", value: SanctumDateParser.shortClock(sync))
            }
            if let pid = lastPushId {
                LabeledContent("Last Push ID", value: pid)
            }
            if let acked = lastPushAckedAt {
                LabeledContent("Last Push Ack", value: SanctumDateParser.shortClock(acked))
            }
            if let mon = lastMonitorEvent {
                LabeledContent("Monitor", value: mon)
            }
            if let err = lastPushError {
                LabeledContent("Last Error") {
                    Text(err)
                        .foregroundStyle(.red)
                        .font(.footnote)
                }
            }
        }
    }

    private func refreshSnapshot() {
        isPaired = KeychainStore.readToken() != nil
        authState = AgentStore.authorizationString
        shielded = AgentStore.shielded
        reason = AgentStore.reason ?? "open"
        holdExpiresAt = AgentStore.holdExpiresAt
        grantUntil = AgentStore.grantUntil
        scheduleCount = AgentStore.scheduleCount
        apnsReady = AgentStore.apnsToken != nil
        apnsEnv = AgentStore.apnsEnv
        lastSyncAt = AgentStore.lastSyncAt
        lastPushId = AgentStore.lastPushId
        lastPushAckedAt = AgentStore.lastPushAckedAt
        lastPushError = AgentStore.lastPushError
        lastMonitorEvent = AgentStore.lastMonitorEvent
    }

    private func authorizeChild() async {
        busy = true
        defer { busy = false }
        do {
            try await AuthorizationCenter.shared.requestAuthorization(for: .child)
            statusBanner = "FamilyControls child authorization approved."
        } catch {
            statusBanner = "Authorization failed: \(error.localizedDescription)"
        }
        refreshSnapshot()
        if KeychainStore.readToken() != nil {
            _ = try? await PolicyClient.sendBeat(source: "app")
        }
    }

    private func pairDevice() async {
        busy = true
        defer { busy = false }
        AgentStore.baseURL = baseURL
        AgentStore.device = deviceKey
        do {
            let reg = try await PolicyClient.register(
                baseURL: baseURL,
                device: deviceKey,
                code: pairingCode
            )
            guard KeychainStore.saveToken(reg.agentToken) else {
                statusBanner = "Failed to store token in Keychain."
                return
            }
            pairingCode = ""
            isPaired = true
            AppDelegate.requestPushRegistration()
            _ = try? await PolicyClient.syncPolicyAndReport(source: "app")
            statusBanner = "Paired \(reg.device). Push registration requested."
        } catch {
            statusBanner = "Pairing failed: \(error.localizedDescription)"
        }
        refreshSnapshot()
    }

    private func syncNow() async {
        busy = true
        defer { busy = false }
        do {
            let policy = try await PolicyClient.syncPolicyAndReport(source: "app")
            statusBanner = "Synced: mode=\(policy.mode), schedules=\(AgentStore.scheduleCount)."
        } catch {
            statusBanner = "Sync failed: \(error.localizedDescription)"
        }
        refreshSnapshot()
    }

    private func testLocalShield() {
        let end = Date().addingTimeInterval(60)
        AgentStore.holdKind = "self_test"
        AgentStore.holdExpiresAt = end
        ShieldApplier.applyShield(reason: "self_test", holdKind: "self_test", expiresAt: end)
        ScheduleKeeper.syncFromStore()
        statusBanner = "60s local shield active until \(SanctumDateParser.shortClock(end))."
        refreshSnapshot()
    }

    private func unpair() {
        KeychainStore.deleteToken()
        ShieldApplier.clearShield(reason: "unpaired")
        ScheduleKeeper.stopAll()
        AgentStore.clearPolicyState()
        statusBanner = "Device unpaired and shields cleared."
        refreshSnapshot()
    }
}
