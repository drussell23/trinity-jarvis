import Foundation
import Security

/// The parts of a paired device's credentials, each one Keychain item (its
/// account) under the one service. The Python brainstem reads the same
/// accounts (`brainstem/credentials.py`); a test holds the two lists equal.
public enum DeviceCredentialKey: String, CaseIterable, Sendable {
    case deviceId = "device_id"
    case deviceSecret = "device_secret"
    case vercelURL = "vercel_url"
}

/// Where a device's credentials are read from: the Keychain in an app, memory
/// in a test or a headless CI run (no Keychain, no prompt).
public protocol CredentialStore: Sendable {
    func load(_ key: DeviceCredentialKey) -> String?
}

/// Credentials held in memory only, for tests and CI.
public struct InMemoryCredentialStore: CredentialStore {
    private let values: [DeviceCredentialKey: String]

    public init(_ values: [DeviceCredentialKey: String] = [:]) {
        self.values = values
    }

    public func load(_ key: DeviceCredentialKey) -> String? { values[key] }
}

/// The device's credentials in the Keychain, read and written at run time --
/// never built into a scheme, an Info.plist value or the binary.
///
/// The service is named once, in `brain_selection_policy.yaml`
/// (`security.device_secret_keychain_service`); project.yml carries it into
/// each app's Info.plist as `JARVISKeychainService`. A bundle that names no
/// service reads and writes nothing (fail closed), so a missing setting can
/// never fall back to some other item.
public enum KeychainStore {
    public static let serviceInfoKey = "JARVISKeychainService"

    /// The Keychain, under the service the running app's bundle names.
    public static let shared: CredentialStore = Keychain()

    struct Keychain: CredentialStore {
        func load(_ key: DeviceCredentialKey) -> String? { KeychainStore.load(key: key) }
    }

    /// The service the app's Info.plist names; nil when it names none.
    public static var service: String? {
        guard let named = Bundle.main.object(forInfoDictionaryKey: serviceInfoKey) as? String else { return nil }
        let trimmed = named.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty || trimmed.hasPrefix("$(") ? nil : trimmed
    }

    private static func query(_ key: DeviceCredentialKey, service: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key.rawValue,
        ]
    }

    /// Store *value*, readable only on this device once it has been unlocked.
    @discardableResult
    public static func save(key: DeviceCredentialKey, value: String) -> Bool {
        guard let service, let data = value.data(using: .utf8) else { return false }
        let existing = query(key, service: service)
        SecItemDelete(existing as CFDictionary)
        var add = existing
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        return SecItemAdd(add as CFDictionary, nil) == errSecSuccess
    }

    public static func load(key: DeviceCredentialKey) -> String? {
        guard let service else { return nil }
        var lookup = query(key, service: service)
        lookup[kSecReturnData as String] = true
        lookup[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: AnyObject?
        guard SecItemCopyMatching(lookup as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    @discardableResult
    public static func delete(key: DeviceCredentialKey) -> Bool {
        guard let service else { return false }
        return SecItemDelete(query(key, service: service) as CFDictionary) == errSecSuccess
    }
}
