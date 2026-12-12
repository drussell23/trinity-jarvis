// NativeAuth: what the Mac's own authentication layer can do right now.
//
// JARVIS never unlocks the screen itself (backend/voice_unlock/screen_unlock.py:
// no password is stored, typed or set). When the operator asks it to, it reads
// this state and hands over to what macOS provides -- Touch ID, Apple Watch
// Auto Unlock, the password at the lock screen -- saying which applies.
//
// Read-only. Nothing here evaluates a policy (no prompt is shown), writes the
// authorization database, or touches the lock screen.
#if os(macOS)
import CoreGraphics
import Foundation
import LocalAuthentication

public struct NativeAuthState: Codable, Sendable {
    /// The console session's lock state (CGSessionCopyCurrentDictionary).
    public var screenLocked: Bool?
    public var onConsole: Bool?
    /// "touchID", "opticID", "faceID", "none", or "unknown".
    public var biometry: String
    /// Each LocalAuthentication policy this Mac can evaluate now, and why not
    /// when it cannot (LAError code name).
    public var policies: [String: Policy]

    public struct Policy: Codable, Sendable {
        public var available: Bool
        public var reason: String?
    }
}

public enum NativeAuth {
    /// The policies whose availability the operator's choice depends on.
    /// macOS 15 renamed the Watch policies "companion" (a paired Apple Watch,
    /// or other companion device); the names reported stay "watch".
    static var watched: [(String, LAPolicy)] {
        if #available(macOS 15.0, *) {
            return [("biometrics", .deviceOwnerAuthenticationWithBiometrics),
                    ("watch", .deviceOwnerAuthenticationWithCompanion),
                    ("biometrics_or_watch", .deviceOwnerAuthenticationWithBiometricsOrCompanion),
                    ("device_owner", .deviceOwnerAuthentication)]
        }
        return [("biometrics", .deviceOwnerAuthenticationWithBiometrics),
                ("watch", .deviceOwnerAuthenticationWithWatch),
                ("biometrics_or_watch", .deviceOwnerAuthenticationWithBiometricsOrWatch),
                ("device_owner", .deviceOwnerAuthentication)]
    }

    public static func state() -> NativeAuthState {
        var locked: Bool?
        var console: Bool?
        if let d = CGSessionCopyCurrentDictionary() as? [String: Any] {
            locked = (d["CGSSessionScreenIsLocked"] as? Bool) ?? ((d["CGSSessionScreenIsLocked"] as? Int).map { $0 != 0 } ?? false)
            console = d[kCGSessionOnConsoleKey as String] as? Bool
        }
        var policies: [String: NativeAuthState.Policy] = [:]
        var biometry = "unknown"
        for (name, policy) in watched {
            let ctx = LAContext()
            var err: NSError?
            let ok = ctx.canEvaluatePolicy(policy, error: &err)
            policies[name] = .init(available: ok, reason: ok ? nil : err.map(laReason))
            if name == "biometrics" {
                switch ctx.biometryType {
                case .touchID: biometry = "touchID"
                case .faceID: biometry = "faceID"
                case .opticID: biometry = "opticID"
                case .none: biometry = "none"
                @unknown default: biometry = "unknown"
                }
            }
        }
        return NativeAuthState(screenLocked: locked, onConsole: console, biometry: biometry, policies: policies)
    }

    static func laReason(_ e: NSError) -> String {
        guard e.domain == LAError.errorDomain, let code = LAError.Code(rawValue: e.code) else {
            return "\(e.domain):\(e.code)"
        }
        switch code {
        case .biometryNotAvailable: return "biometry_not_available"
        case .biometryNotEnrolled: return "biometry_not_enrolled"
        case .biometryLockout: return "biometry_lockout"
        case .passcodeNotSet: return "passcode_not_set"
        case .watchNotAvailable: return "watch_not_available"      // == companionNotAvailable
        case .biometryNotPaired: return "biometry_not_paired"
        case .biometryDisconnected: return "biometry_disconnected"
        case .invalidContext: return "invalid_context"
        case .notInteractive: return "not_interactive"
        default: return "la_error_\(e.code)"
        }
    }
}
#endif
