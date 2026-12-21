import Foundation
import Security

/// Shared Keychain storage accessed by the main app and all four extensions.
///
/// Uses `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly` and the shared
/// access group `$(AppIdentifierPrefix)fyi.sanctum.screen` so `SanctumPush`,
/// `SanctumMonitor`, `SanctumShield`, and `SanctumShieldAction` share both the
/// bearer token and policy state hardware-encrypted while locked, without
/// requiring manual Apple Developer Portal App Group provisioning.
enum KeychainStore {
    private static let service = "fyi.sanctum.screen.agent"
    private static let tokenAccount = "agent_token"
    private static let groupSuffix = "fyi.sanctum.screen"

    private static var accessGroup: String? {
        guard
            let prefix = Bundle.main.object(forInfoDictionaryKey: "SanctumAppIdentifierPrefix") as? String,
            !prefix.isEmpty,
            !prefix.contains("$(")
        else {
            return nil
        }
        return "\(prefix)\(groupSuffix)"
    }

    private static func baseQuery(account: String, includeGroup: Bool) -> [String: Any] {
        var query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        if includeGroup, let group = accessGroup {
            query[kSecAttrAccessGroup as String] = group
        }
        return query
    }

    @discardableResult
    static func saveBlob(_ data: Data, account: String) -> Bool {
        if save(data: data, account: account, includeGroup: true) {
            return true
        }
        // Fallback without explicit access group for unsigned Simulator runs.
        return save(data: data, account: account, includeGroup: false)
    }

    private static func save(data: Data, account: String, includeGroup: Bool) -> Bool {
        let query = baseQuery(account: account, includeGroup: includeGroup)
        let updateStatus = SecItemUpdate(
            query as CFDictionary,
            [kSecValueData as String: data] as CFDictionary
        )
        if updateStatus == errSecSuccess {
            return true
        }
        if updateStatus != errSecItemNotFound {
            SecItemDelete(query as CFDictionary)
        }
        var addQuery = query
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        return SecItemAdd(addQuery as CFDictionary, nil) == errSecSuccess
    }

    static func readBlob(account: String) -> Data? {
        if let data = read(account: account, includeGroup: true) {
            return data
        }
        return read(account: account, includeGroup: false)
    }

    private static func read(account: String, includeGroup: Bool) -> Data? {
        var query = baseQuery(account: account, includeGroup: includeGroup)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne

        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else {
            return nil
        }
        return data
    }

    static func deleteBlob(account: String) {
        SecItemDelete(baseQuery(account: account, includeGroup: true) as CFDictionary)
        SecItemDelete(baseQuery(account: account, includeGroup: false) as CFDictionary)
    }

    @discardableResult
    static func saveToken(_ token: String) -> Bool {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let data = trimmed.data(using: .utf8) else {
            return false
        }
        return saveBlob(data, account: tokenAccount)
    }

    static func readToken() -> String? {
        guard let data = readBlob(account: tokenAccount) else { return nil }
        return String(data: data, encoding: .utf8)
    }

    static func deleteToken() {
        deleteBlob(account: tokenAccount)
    }
}
