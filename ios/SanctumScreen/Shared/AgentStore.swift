import FamilyControls
import Foundation

/// Repeating curfew entry received from `GET /screen/agent/policy`.
struct SanctumSchedule: Codable, Equatable, Identifiable {
    let id: String
    let startHour: Int
    let startMinute: Int
    let endHour: Int
    let endMinute: Int
    let repeats: Bool
    let action: String

    enum CodingKeys: String, CodingKey {
        case id
        case startHour = "start_hour"
        case startMinute = "start_minute"
        case endHour = "end_hour"
        case endMinute = "end_minute"
        case repeats
        case action
    }

    /// True if `date` falls inside this repeating daily window in `calendar`.
    func contains(_ date: Date, calendar: Calendar = .current) -> Bool {
        let comps = calendar.dateComponents([.hour, .minute], from: date)
        guard let h = comps.hour, let m = comps.minute else { return false }
        let nowMin = h * 60 + m
        let startMin = startHour * 60 + startMinute
        let endMin = endHour * 60 + endMinute
        if startMin == endMin {
            return false
        }
        if startMin < endMin {
            return nowMin >= startMin && nowMin < endMin
        }
        // Overnight window (e.g. 21:00 -> 07:00)
        return nowMin >= startMin || nowMin < endMin
    }
}

/// Parses ISO-8601 timestamps emitted by Python `datetime.isoformat()` (both
/// timezone-aware and local-naive variants).
enum SanctumDateParser {
    private static let isoFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let isoPlain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    private static let localFormats = [
        "yyyy-MM-dd'T'HH:mm:ss.SSSSSS",
        "yyyy-MM-dd'T'HH:mm:ss.SSS",
        "yyyy-MM-dd'T'HH:mm:ss",
        "yyyy-MM-dd'T'HH:mm",
    ]

    static func parse(_ raw: String?) -> Date? {
        guard let raw else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        if let d = isoFractional.date(from: trimmed) { return d }
        if let d = isoPlain.date(from: trimmed) { return d }
        for fmt in localFormats {
            let df = DateFormatter()
            df.locale = Locale(identifier: "en_US_POSIX")
            df.timeZone = .current
            df.dateFormat = fmt
            if let d = df.date(from: trimmed) { return d }
        }
        return nil
    }

    static func formatISO(_ date: Date) -> String {
        isoPlain.string(from: date)
    }

    static func shortClock(_ date: Date) -> String {
        let df = DateFormatter()
        df.timeStyle = .short
        df.dateStyle = .none
        return df.string(from: date)
    }
}

/// Compact Codable state stored in the hardware-encrypted Shared Keychain
/// (`$(AppIdentifierPrefix)fyi.sanctum.screen`, `account: "agent_state"`).
///
/// Separate from `agent_token` (`KeychainStore.readToken()`). Accessible
/// synchronously across the main app and all four extensions while locked.
private struct AgentState: Codable {
    var baseURL: String?
    var device: String?
    var selectionData: Data?
    var shielded: Bool = false
    var lastMode: String = "allow"
    var holdKind: String?
    var holdExpiresAt: TimeInterval?
    var grantUntil: TimeInterval?
    var reason: String?
    var schedules: [SanctumSchedule] = []
    var scheduleCount: Int = 0
    var apnsToken: String?
    var apnsEnv: String?
    var lastPushId: String?
    var lastPushAckedAt: TimeInterval?
    var lastPushError: String?
    var lastSyncAt: TimeInterval?
    var lastMonitorEvent: String?
}

/// Shared state store accessed by the main app and all four extensions.
/// Never stores `agentToken` (lives exclusively in `KeychainStore.tokenAccount`).
enum AgentStore {
    static let defaultBaseURL = "https://your-mac.your-tailnet.ts.net:4077"
    static let defaultDevice = "child-iphone"

    private static let stateAccount = "agent_state"
    private static let fallbackDefaultsKey = "sanctum.agent_state.v2"
    private static let lock = NSLock()

    private static func loadState() -> AgentState {
        if let data = KeychainStore.readBlob(account: stateAccount),
           let decoded = try? JSONDecoder().decode(AgentState.self, from: data) {
            return decoded
        }
        if let data = UserDefaults.standard.data(forKey: fallbackDefaultsKey),
           let decoded = try? JSONDecoder().decode(AgentState.self, from: data) {
            return decoded
        }
        return AgentState()
    }

    private static func saveState(_ state: AgentState) {
        guard let data = try? JSONEncoder().encode(state) else { return }
        if !KeychainStore.saveBlob(data, account: stateAccount) {
            UserDefaults.standard.set(data, forKey: fallbackDefaultsKey)
        }
    }

    private static func mutate(_ block: (inout AgentState) -> Void) {
        lock.lock()
        defer { lock.unlock() }
        var state = loadState()
        block(&state)
        saveState(state)
    }

    private static func read<T>(_ block: (AgentState) -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return block(loadState())
    }

    static var baseURL: String {
        get {
            read { s in
                let v = s.baseURL ?? defaultBaseURL
                return v.isEmpty ? defaultBaseURL : v
            }
        }
        set {
            let trimmed = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
            mutate { $0.baseURL = trimmed }
        }
    }

    static var device: String {
        get {
            read { s in
                let v = s.device ?? defaultDevice
                return v.isEmpty ? defaultDevice : v
            }
        }
        set {
            let trimmed = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
            mutate { $0.device = trimmed }
        }
    }

    static var alwaysAllowedSelection: FamilyActivitySelection {
        get {
            read { s in
                guard let data = s.selectionData else { return FamilyActivitySelection() }
                return (try? JSONDecoder().decode(FamilyActivitySelection.self, from: data))
                    ?? FamilyActivitySelection()
            }
        }
        set {
            let data = try? JSONEncoder().encode(newValue)
            mutate { $0.selectionData = data }
        }
    }

    static var shielded: Bool {
        get { read { $0.shielded } }
        set { mutate { $0.shielded = newValue } }
    }

    static var lastMode: String {
        get { read { $0.lastMode } }
        set { mutate { $0.lastMode = newValue } }
    }

    static var holdKind: String? {
        get { read { $0.holdKind } }
        set { mutate { $0.holdKind = newValue } }
    }

    static var holdExpiresAt: Date? {
        get {
            read { s in
                guard let ts = s.holdExpiresAt, ts > 0 else { return nil }
                return Date(timeIntervalSince1970: ts)
            }
        }
        set { mutate { $0.holdExpiresAt = newValue?.timeIntervalSince1970 } }
    }

    static var grantUntil: Date? {
        get {
            read { s in
                guard let ts = s.grantUntil, ts > 0 else { return nil }
                return Date(timeIntervalSince1970: ts)
            }
        }
        set { mutate { $0.grantUntil = newValue?.timeIntervalSince1970 } }
    }

    static var reason: String? {
        get { read { $0.reason } }
        set { mutate { $0.reason = newValue } }
    }

    static var schedules: [SanctumSchedule] {
        get { read { $0.schedules } }
        set { mutate { $0.schedules = newValue } }
    }

    static var scheduleCount: Int {
        get { read { $0.scheduleCount } }
        set { mutate { $0.scheduleCount = newValue } }
    }

    static var apnsToken: String? {
        get { read { $0.apnsToken } }
        set { mutate { $0.apnsToken = newValue } }
    }

    static var apnsEnv: String {
        get { read { $0.apnsEnv ?? defaultApnsEnv } }
        set { mutate { $0.apnsEnv = newValue } }
    }

    static var defaultApnsEnv: String {
        #if DEBUG
        return "development"
        #else
        return "production"
        #endif
    }

    static var lastPushId: String? {
        get { read { $0.lastPushId } }
        set { mutate { $0.lastPushId = newValue } }
    }

    static var lastPushAckedAt: Date? {
        get {
            read { s in
                guard let ts = s.lastPushAckedAt, ts > 0 else { return nil }
                return Date(timeIntervalSince1970: ts)
            }
        }
        set { mutate { $0.lastPushAckedAt = newValue?.timeIntervalSince1970 } }
    }

    static var lastPushError: String? {
        get { read { $0.lastPushError } }
        set { mutate { $0.lastPushError = newValue } }
    }

    static var lastSyncAt: Date? {
        get {
            read { s in
                guard let ts = s.lastSyncAt, ts > 0 else { return nil }
                return Date(timeIntervalSince1970: ts)
            }
        }
        set { mutate { $0.lastSyncAt = newValue?.timeIntervalSince1970 } }
    }

    static var lastMonitorEvent: String? {
        get { read { $0.lastMonitorEvent } }
        set { mutate { $0.lastMonitorEvent = newValue } }
    }

    static var authorizationString: String {
        switch AuthorizationCenter.shared.authorizationStatus {
        case .approved:
            return "authorized"
        case .denied:
            return "denied"
        case .notDetermined:
            return "unknown"
        default:
            return "unknown"
        }
    }

    static var appVersionString: String {
        let short = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "2.0.0"
        let build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "1"
        return "\(short)-\(build)"
    }

    static func clearPolicyState() {
        mutate { s in
            s.holdKind = nil
            s.holdExpiresAt = nil
            s.grantUntil = nil
            s.reason = nil
            s.lastMode = "allow"
            s.shielded = false
            s.schedules = []
            s.scheduleCount = 0
            s.lastPushId = nil
            s.lastPushAckedAt = nil
            s.lastPushError = nil
        }
    }
}
