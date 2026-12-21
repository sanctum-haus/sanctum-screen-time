import CryptoKit
import Foundation

/// Verified push directive extracted from a visible `mutable-content: 1` APNs payload.
struct VerifiedPushDirective: Equatable {
    let pushId: String
    let action: String  // "lock" or "allow"
    let expiresAtRaw: String?
    let expiresAt: Date?
    let timestamp: Int
    let reason: String
}

enum PushVerifyError: Error, LocalizedError {
    case missingPayload
    case missingFields
    case unsupportedAction
    case staleTimestamp
    case invalidSignature

    var errorDescription: String? {
        switch self {
        case .missingPayload: return "missing sanctum push dictionary"
        case .missingFields: return "missing required directive fields"
        case .unsupportedAction: return "unsupported directive action"
        case .staleTimestamp: return "push timestamp outside replay window"
        case .invalidSignature: return "HMAC signature verification failed"
        }
    }
}

/// Cryptographic verifier matching `apple_screen.sign_push_directive` byte-for-byte.
///
/// Server signs `"{push_id}|{action}|{expires_at or ''}|{ts}|{reason or ''}"` using
/// HMAC-SHA256 keyed by the UTF-8 bytes of lowercase `SHA256(agent_token).hex`.
enum PushVerifier {
    static let maxSkewSeconds = 600

    static func canonicalMessage(
        pushId: String,
        action: String,
        expiresAt: String?,
        ts: Int,
        reason: String?
    ) -> String {
        "\(pushId)|\(action)|\(expiresAt ?? "")|\(ts)|\(reason ?? "")"
    }

    static func tokenSha256Hex(for agentToken: String) -> String {
        let digest = SHA256.hash(data: Data(agentToken.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    static func computeHMAC(
        agentToken: String,
        pushId: String,
        action: String,
        expiresAt: String?,
        ts: Int,
        reason: String?
    ) -> String {
        let keyHex = tokenSha256Hex(for: agentToken)
        let key = SymmetricKey(data: Data(keyHex.utf8))
        let message = canonicalMessage(
            pushId: pushId,
            action: action,
            expiresAt: expiresAt,
            ts: ts,
            reason: reason
        )
        let mac = HMAC<SHA256>.authenticationCode(for: Data(message.utf8), using: key)
        return mac.map { String(format: "%02x", $0) }.joined()
    }

    static func verify(
        userInfo: [AnyHashable: Any],
        agentToken: String,
        now: Date = Date()
    ) -> Result<VerifiedPushDirective, PushVerifyError> {
        guard let sanctum = userInfo["sanctum"] as? [String: Any] else {
            return .failure(.missingPayload)
        }
        guard
            let pushId = sanctum["push_id"] as? String, !pushId.isEmpty,
            let action = sanctum["action"] as? String,
            let sigHex = sanctum["hmac"] as? String, !sigHex.isEmpty
        else {
            return .failure(.missingFields)
        }
        guard action == "lock" || action == "allow" else {
            return .failure(.unsupportedAction)
        }

        let ts: Int
        if let i = sanctum["ts"] as? Int {
            ts = i
        } else if let n = sanctum["ts"] as? NSNumber {
            ts = n.intValue
        } else {
            return .failure(.missingFields)
        }

        let nowSec = Int(now.timeIntervalSince1970)
        if abs(nowSec - ts) > maxSkewSeconds {
            return .failure(.staleTimestamp)
        }

        let expiresRaw: String?
        if let s = sanctum["expires_at"] as? String, !s.isEmpty {
            expiresRaw = s
        } else {
            expiresRaw = nil
        }

        let reason = (sanctum["reason"] as? String) ?? action

        guard let sigBytes = Data(hexString: sigHex) else {
            return .failure(.invalidSignature)
        }

        let keyHex = tokenSha256Hex(for: agentToken)
        let key = SymmetricKey(data: Data(keyHex.utf8))
        let canonical = canonicalMessage(
            pushId: pushId,
            action: action,
            expiresAt: expiresRaw,
            ts: ts,
            reason: reason
        )

        guard HMAC<SHA256>.isValidAuthenticationCode(
            sigBytes,
            authenticating: Data(canonical.utf8),
            using: key
        ) else {
            return .failure(.invalidSignature)
        }

        return .success(
            VerifiedPushDirective(
                pushId: pushId,
                action: action,
                expiresAtRaw: expiresRaw,
                expiresAt: SanctumDateParser.parse(expiresRaw),
                timestamp: ts,
                reason: reason
            )
        )
    }
}

private extension Data {
    init?(hexString: String) {
        let cleaned = hexString.trimmingCharacters(in: .whitespacesAndNewlines)
        guard cleaned.count % 2 == 0, !cleaned.isEmpty else { return nil }
        var data = Data(capacity: cleaned.count / 2)
        var idx = cleaned.startIndex
        while idx < cleaned.endIndex {
            let nextIdx = cleaned.index(idx, offsetBy: 2)
            guard let byte = UInt8(cleaned[idx..<nextIdx], radix: 16) else { return nil }
            data.append(byte)
            idx = nextIdx
        }
        self = data
    }
}
