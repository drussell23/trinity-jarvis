import Foundation

/// The one memory verdict, `sovereign_state.v1` (Python twin:
/// `backend/core/sovereign_state.py`). One writer publishes it whole; every
/// judge reads it. Both languages are tested against the same fixture,
/// `tests/fixtures/sovereign_state/v1.json`, so neither can drift.
///
/// Times are nanoseconds of the clock named in `clock` (on macOS
/// `CLOCK_MONOTONIC`, which counts through sleep: read it with
/// `clock_gettime_nsec_np(CLOCK_MONOTONIC)`).
public struct SovereignState: Codable, Equatable, Sendable {
    public static let schemaVersion = 1

    public let schemaVersion: Int
    public let clock: String
    public let generationSeq: Int64
    public let writerPid: Int32
    public let writerBootSessionUUID: String
    public let publishedMonoNs: UInt64
    public let leaseTtlNs: UInt64
    public let pressureTier: String
    public let pressureVelocityMbS: Double
    public let wiredGpuMb: SovereignReading   // .value nil: the writer's OS cannot measure GPU memory
    public let swapUsedMb: Double
    public let availableHeadroomMb: Double
    public let reclaimDirectives: [[String: SovereignJSON]]

    enum CodingKeys: String, CodingKey, CaseIterable {
        case schemaVersion = "schema_version"
        case clock
        case generationSeq = "generation_seq"
        case writerPid = "writer_pid"
        case writerBootSessionUUID = "writer_boot_session_uuid"
        case publishedMonoNs = "published_mono_ns"
        case leaseTtlNs = "lease_ttl_ns"
        case pressureTier = "pressure_tier"
        case pressureVelocityMbS = "pressure_velocity_mb_s"
        case wiredGpuMb = "wired_gpu_mb"
        case swapUsedMb = "swap_used_mb"
        case availableHeadroomMb = "available_headroom_mb"
        case reclaimDirectives = "reclaim_directives"
    }

    /// The verdict in *data*, or nil when it is not this schema's version.
    /// Throws when the bytes are not the contract at all.
    public static func decode(_ data: Data) throws -> SovereignState? {
        let state = try JSONDecoder().decode(SovereignState.self, from: data)
        return state.schemaVersion == schemaVersion ? state : nil
    }
}

/// A reading the writer's OS may not offer: the key is always present (as in
/// the Python contract), its value a number or `null`. A plain `Optional`
/// would accept a missing key and drop the key when encoding nil.
public struct SovereignReading: Codable, Equatable, Sendable {
    public let value: Double?

    public init(_ value: Double?) { self.value = value }

    public init(from decoder: Decoder) throws {
        let one = try decoder.singleValueContainer()
        value = one.decodeNil() ? nil : try one.decode(Double.self)
    }

    public func encode(to encoder: Encoder) throws {
        var one = encoder.singleValueContainer()
        if let value { try one.encode(value) } else { try one.encodeNil() }
    }
}

/// A JSON value: the free-form fields of a reclaim directive.
public enum SovereignJSON: Codable, Equatable, Sendable {
    case string(String), number(Double), bool(Bool), null

    public init(from decoder: Decoder) throws {
        let one = try decoder.singleValueContainer()
        if one.decodeNil() { self = .null }
        else if let value = try? one.decode(Bool.self) { self = .bool(value) }
        else if let value = try? one.decode(Double.self) { self = .number(value) }
        else { self = .string(try one.decode(String.self)) }
    }

    public func encode(to encoder: Encoder) throws {
        var one = encoder.singleValueContainer()
        switch self {
        case .string(let value): try one.encode(value)
        case .number(let value): try one.encode(value)
        case .bool(let value): try one.encode(value)
        case .null: try one.encodeNil()
        }
    }
}
