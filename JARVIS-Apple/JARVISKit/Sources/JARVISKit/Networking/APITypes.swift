import Foundation

// MARK: - Device Types

public enum DeviceType: String, Codable, Sendable {
    case watch, iphone, mac, browser
}

public enum Priority: String, Codable, Sendable {
    case realtime, background, deferred
}

public enum ResponseMode: String, Codable, Sendable {
    case stream, notify
}

// MARK: - Command Payload

public struct CommandPayload: Codable, Sendable {
    public let commandId: String
    public let deviceId: String
    public let deviceType: DeviceType
    public let text: String
    public var intentHint: String?
    public var context: CommandContext?
    public let priority: Priority
    public let responseMode: ResponseMode
    public let timestamp: String
    public var signature: String

    public init(
        commandId: String = UUID().uuidString,
        deviceId: String,
        deviceType: DeviceType,
        text: String,
        intentHint: String? = nil,
        context: CommandContext? = nil,
        priority: Priority = .realtime,
        responseMode: ResponseMode = .stream,
        timestamp: String = ISO8601DateFormatter().string(from: Date()),
        signature: String = ""
    ) {
        self.commandId = commandId
        self.deviceId = deviceId
        self.deviceType = deviceType
        self.text = text
        self.intentHint = intentHint
        self.context = context
        self.priority = priority
        self.responseMode = responseMode
        self.timestamp = timestamp
        self.signature = signature
    }

    enum CodingKeys: String, CodingKey {
        case commandId = "command_id"
        case deviceId = "device_id"
        case deviceType = "device_type"
        case text
        case intentHint = "intent_hint"
        case context
        case priority
        case responseMode = "response_mode"
        case timestamp
        case signature
    }
}

public struct CommandContext: Codable, Sendable {
    public var activeApp: String?
    public var activeFile: String?
    public var screenSummary: String?
    public var location: String?
    public var batteryLevel: Double?
    /// Base64-encoded JPEG screenshot of the main display for VLA (Vision Language Agent).
    public var screenshot: String?

    public init(
        activeApp: String? = nil,
        activeFile: String? = nil,
        screenSummary: String? = nil,
        location: String? = nil,
        batteryLevel: Double? = nil,
        screenshot: String? = nil
    ) {
        self.activeApp = activeApp
        self.activeFile = activeFile
        self.screenSummary = screenSummary
        self.location = location
        self.batteryLevel = batteryLevel
        self.screenshot = screenshot
    }

    enum CodingKeys: String, CodingKey {
        case activeApp = "active_app"
        case activeFile = "active_file"
        case screenSummary = "screen_summary"
        case location
        case batteryLevel = "battery_level"
        case screenshot
    }
}

// MARK: - SSE Events

public enum SSEEventType: String, Sendable {
    case token, action, daemon, status, complete, heartbeat, disconnect, power
}

public struct TokenEvent: Codable, Sendable {
    public let commandId: String
    public let token: String
    public let sourceBrain: String
    public let sequence: Int

    enum CodingKeys: String, CodingKey {
        case commandId = "command_id"
        case token
        case sourceBrain = "source_brain"
        case sequence
    }
}

public struct DaemonEvent: Codable, Sendable {
    public let commandId: String
    public let narrationText: String
    public let narrationPriority: String
    public let sourceBrain: String
    /// Slice F — the backend lifecycle discriminator (``SYSTEM_HYDRATING`` /
    /// ``SYSTEM_READY`` / ``SYSTEM_DEGRADED`` / ``OUROBOROS_FAULT``) forwarded
    /// by the SSE bridge. Optional: ordinary daemon narrations omit it, so
    /// this is fully backward-compatible with existing frames.
    public let lifecycle: String?

    public init(commandId: String, narrationText: String,
                narrationPriority: String, sourceBrain: String,
                lifecycle: String? = nil) {
        self.commandId = commandId
        self.narrationText = narrationText
        self.narrationPriority = narrationPriority
        self.sourceBrain = sourceBrain
        self.lifecycle = lifecycle
    }

    enum CodingKeys: String, CodingKey {
        case commandId = "command_id"
        case narrationText = "narration_text"
        case narrationPriority = "narration_priority"
        case sourceBrain = "source_brain"
        case lifecycle
    }
}

public struct StatusEvent: Codable, Sendable {
    public let commandId: String
    public let phase: String
    public let progress: Int?
    public let message: String

    enum CodingKeys: String, CodingKey {
        case commandId = "command_id"
        case phase, progress, message
    }
}

/// Whether JARVIS is keeping the Mac awake (`backend/core/power_leases.py`,
/// `PowerState.record()`): sent on every change and replayed to a face
/// that connects. `badge` is the one-line summary ("AC · Awake (the
/// microphone is listening)"); the rest is what it is made of.
public struct PowerEvent: Codable, Sendable, Equatable {
    public let badge: String
    public let systemAwake: Bool
    public let displayAwake: Bool
    public let yielded: String
    public let holders: [String]
    public let why: String
    public let source: String
    public let batteryPct: Int?

    public init(badge: String, systemAwake: Bool, displayAwake: Bool, yielded: String,
                holders: [String], why: String, source: String, batteryPct: Int?) {
        self.badge = badge
        self.systemAwake = systemAwake
        self.displayAwake = displayAwake
        self.yielded = yielded
        self.holders = holders
        self.why = why
        self.source = source
        self.batteryPct = batteryPct
    }

    /// What the menu-bar mark shows: nothing while sleep is allowed.
    public enum Mark: Equatable, Sendable { case none, awake, yielded }

    public var mark: Mark {
        if !yielded.isEmpty { return .yielded }
        return systemAwake ? .awake : .none
    }

    enum CodingKeys: String, CodingKey {
        case badge, yielded, holders, why, source
        case systemAwake = "system_awake"
        case displayAwake = "display_awake"
        case batteryPct = "battery_pct"
    }
}

/// Whether JARVIS is watching the screen, and who is sending pictures of it out
/// (`backend/core/sight_indicator.py`): sent on every change, renewed while
/// JARVIS watches or sends, replayed to a face that connects. One state for
/// every face, so the HUD and the O+V cockpit never disagree.
public struct SightEvent: Codable, Sendable, Equatable {
    public struct Send: Codable, Sendable, Equatable {
        public let caller: String
        public let destination: String
        public let provenance: String
        public let count: Int
    }

    public let stateSeq: Int
    public let watching: Bool
    public let sending: Bool
    public let activeSends: [Send]
    public let hudConnected: Bool?
    public let degraded: String
    public let pid: Int
    public let expiresAt: Double?

    public init(stateSeq: Int, watching: Bool, sending: Bool, activeSends: [Send], hudConnected: Bool?,
                degraded: String, pid: Int, expiresAt: Double?) {
        self.stateSeq = stateSeq
        self.watching = watching
        self.sending = sending
        self.activeSends = activeSends
        self.hudConnected = hudConnected
        self.degraded = degraded
        self.pid = pid
        self.expiresAt = expiresAt
    }

    /// Whether this state may replace `older`: a later state of the same
    /// process, or another process's (a restarted kernel numbers from 1).
    public func supersedes(_ older: SightEvent?) -> Bool {
        guard let older else { return true }
        return pid != older.pid || stateSeq > older.stateSeq
    }

    /// Whether the state was not renewed in time (its process stopped saying).
    public func expired(at now: Date) -> Bool {
        guard let expiresAt else { return false }
        return now.timeIntervalSince1970 > expiresAt
    }

    /// The menu's words ("Watching the screen · Sending: computer_use → cloud_paid"); "" when idle.
    public var line: String {
        var words: [String] = []
        if watching { words.append("Watching the screen") }
        if sending {
            let who = activeSends.map { "\($0.caller) → \($0.destination)" }.joined(separator: ", ")
            words.append(who.isEmpty ? "Sending pictures" : "Sending: \(who)")
        }
        return words.joined(separator: " · ")
    }

    enum CodingKeys: String, CodingKey {
        case watching, sending, degraded, pid
        case stateSeq = "state_seq"
        case activeSends = "active_sends"
        case hudConnected = "hud_connected"
        case expiresAt = "expires_at"
    }
}

public struct CompleteEvent: Codable, Sendable {
    public let commandId: String
    public let sourceBrain: String
    public let tokenCount: Int?
    public let latencyMs: Int

    enum CodingKeys: String, CodingKey {
        case commandId = "command_id"
        case sourceBrain = "source_brain"
        case tokenCount = "token_count"
        case latencyMs = "latency_ms"
    }
}

// MARK: - Parsed SSE Event

public enum JARVISEvent: Sendable {
    case token(TokenEvent)
    case daemon(DaemonEvent)
    case status(StatusEvent)
    case complete(CompleteEvent)
    case action(commandId: String, actionType: String, payload: [String: String])
    case heartbeat
    case power(PowerEvent)
    case sight(SightEvent)
}
