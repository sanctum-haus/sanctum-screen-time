import Foundation

struct RegisterResponse: Decodable {
    let device: String
    let agentToken: String

    enum CodingKeys: String, CodingKey {
        case device
        case agentToken = "agent_token"
    }
}

struct AgentPolicyResponse: Decodable {
    let device: String
    let mode: String
    let shield: String?
    let grantUntil: String?
    let holdKind: String?
    let holdExpiresAt: String?
    let nextTransitionAt: String?
    let reason: String?
    let policyVersion: Int?
    let schedules: [SanctumSchedule]?
    let pollSeconds: Int?

    enum CodingKeys: String, CodingKey {
        case device
        case mode
        case shield
        case grantUntil = "grant_until"
        case holdKind = "hold_kind"
        case holdExpiresAt = "hold_expires_at"
        case nextTransitionAt = "next_transition_at"
        case reason
        case policyVersion = "policy_version"
        case schedules
        case pollSeconds = "poll_seconds"
    }
}

enum PolicyClientError: Error, LocalizedError {
    case invalidBaseURL
    case insecureBaseURL
    case notPaired
    case httpError(Int, String)

    var errorDescription: String? {
        switch self {
        case .invalidBaseURL:
            return "Invalid server URL."
        case .insecureBaseURL:
            return "Server URL must use https:// (except localhost for testing)."
        case .notPaired:
            return "Device is not paired yet."
        case .httpError(let code, let body):
            return "Server returned HTTP \(code): \(body)"
        }
    }
}

/// HTTPS client for Sanctum Force Flow `/screen/agent/*` endpoints.
/// Shared by the main app and `SanctumPush` (never linked into `SanctumMonitor`).
enum PolicyClient {
    private static func validatedBaseURL(_ raw: String) throws -> URL {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let url = URL(string: trimmed), let scheme = url.scheme?.lowercased(), let host = url.host?.lowercased() else {
            throw PolicyClientError.invalidBaseURL
        }
        if scheme == "https" {
            return url
        }
        if scheme == "http" && (host == "127.0.0.1" || host == "localhost") {
            return url
        }
        throw PolicyClientError.insecureBaseURL
    }

    private static func makeSession(timeout: TimeInterval) -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = timeout
        config.timeoutIntervalForResource = timeout
        config.waitsForConnectivity = false
        return URLSession(configuration: config)
    }

    static func register(baseURL: String, device: String, code: String) async throws -> RegisterResponse {
        let base = try validatedBaseURL(baseURL)
        let url = base.appendingPathComponent("screen/agent/register")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let body: [String: String] = [
            "device": device,
            "pairing_code": code.trimmingCharacters(in: .whitespacesAndNewlines),
            "platform": "ios",
        ]
        req.httpBody = try JSONSerialization.data(withJSONObject: body)

        let (data, resp) = try await makeSession(timeout: 12).data(for: req)
        let http = resp as? HTTPURLResponse
        let status = http?.statusCode ?? 0
        guard status == 200 else {
            let text = String(data: data, encoding: .utf8) ?? ""
            throw PolicyClientError.httpError(status, String(text.prefix(160)))
        }
        return try JSONDecoder().decode(RegisterResponse.self, from: data)
    }

    static func fetchPolicy(timeout: TimeInterval = 10) async throws -> AgentPolicyResponse {
        guard let token = KeychainStore.readToken(), !token.isEmpty else {
            throw PolicyClientError.notPaired
        }
        let base = try validatedBaseURL(AgentStore.baseURL)
        var comps = URLComponents(url: base.appendingPathComponent("screen/agent/policy"), resolvingAgainstBaseURL: false)
        comps?.queryItems = [URLQueryItem(name: "device", value: AgentStore.device)]
        guard let url = comps?.url else {
            throw PolicyClientError.invalidBaseURL
        }

        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")

        let (data, resp) = try await makeSession(timeout: timeout).data(for: req)
        let http = resp as? HTTPURLResponse
        let status = http?.statusCode ?? 0
        guard status == 200 else {
            let text = String(data: data, encoding: .utf8) ?? ""
            throw PolicyClientError.httpError(status, String(text.prefix(160)))
        }
        return try JSONDecoder().decode(AgentPolicyResponse.self, from: data)
    }

    /// Pull policy from the Mac, persist schedules/hold/grant, apply ManagedSettings,
    /// register DeviceActivity schedules, and report ground truth via beat.
    @discardableResult
    static func syncPolicyAndReport(source: String = "app") async throws -> AgentPolicyResponse {
        let policy = try await fetchPolicy()
        applyPolicy(policy)
        _ = try? await sendBeat(source: source, pushId: nil, timeout: 8)
        return policy
    }

    /// Persist server directive to App Group, apply shield, and refresh DeviceActivity schedules.
    static func applyPolicy(_ policy: AgentPolicyResponse) {
        if let schedules = policy.schedules {
            AgentStore.schedules = schedules
        }
        AgentStore.holdKind = policy.holdKind
        AgentStore.holdExpiresAt = SanctumDateParser.parse(policy.holdExpiresAt)
        AgentStore.grantUntil = SanctumDateParser.parse(policy.grantUntil)
        AgentStore.lastSyncAt = Date()

        let mode = policy.mode
        if mode == "lock" {
            let exp = AgentStore.holdExpiresAt
            ShieldApplier.applyShield(
                reason: policy.reason ?? policy.holdKind ?? "curfew",
                holdKind: policy.holdKind,
                expiresAt: exp
            )
        } else {
            ShieldApplier.clearShield(reason: policy.reason ?? "open")
        }
        ScheduleKeeper.syncFromStore()
    }

    /// Report ground-truth shield state, authorization, APNs token, and push ack.
    @discardableResult
    static func sendBeat(
        source: String,
        pushId: String? = nil,
        timeout: TimeInterval = 6
    ) async throws -> Bool {
        guard let token = KeychainStore.readToken(), !token.isEmpty else {
            throw PolicyClientError.notPaired
        }
        let base = try validatedBaseURL(AgentStore.baseURL)
        let url = base.appendingPathComponent("screen/agent/beat")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")

        var payload: [String: Any] = [
            "device": AgentStore.device,
            "state": AgentStore.shielded ? "locked" : "open",
            "shielded": AgentStore.shielded,
            "authorization": AgentStore.authorizationString,
            "schedule_count": AgentStore.scheduleCount,
            "source": source,
            "app_version": AgentStore.appVersionString,
        ]
        if let apns = AgentStore.apnsToken, !apns.isEmpty {
            payload["apns_token"] = apns
            payload["apns_env"] = AgentStore.apnsEnv
        }
        if let pushId, !pushId.isEmpty {
            payload["push_id"] = pushId
        }
        req.httpBody = try JSONSerialization.data(withJSONObject: payload)

        let (data, resp) = try await makeSession(timeout: timeout).data(for: req)
        let http = resp as? HTTPURLResponse
        let status = http?.statusCode ?? 0
        guard status == 200 else {
            let text = String(data: data, encoding: .utf8) ?? ""
            throw PolicyClientError.httpError(status, String(text.prefix(160)))
        }
        if pushId != nil {
            AgentStore.lastPushAckedAt = Date()
        }
        return true
    }
}
