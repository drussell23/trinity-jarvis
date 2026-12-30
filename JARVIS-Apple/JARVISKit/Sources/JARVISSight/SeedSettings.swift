//  SeedSettings.swift
//  JARVISSight
//
//  The policy's limits on a first picture (`vision_loop.capture`), sent by the
//  kernel with the request to start. There are no values here: a limit that is
//  missing or unusable is named, and the stream does not start.

import CoreFoundation
import Foundation

public struct SettingRefused: Error, Equatable, CustomStringConvertible {
    public let key: String
    public init(_ key: String) { self.key = key }
    public var description: String { "vision_loop.capture.\(key) is missing or unusable" }
}

public struct SeedSettings: Equatable, Sendable {
    /// The longest a stream or a new filter may go without its first picture.
    public let frameTimeoutMs: Double
    /// How long a picture of its own is waited for before a seed is asked for.
    public let delayMs: Double

    init(frameTimeoutMs: Double, delayMs: Double) {
        self.frameTimeoutMs = frameTimeoutMs
        self.delayMs = delayMs
    }

    public init(_ given: [String: Any]) throws {
        frameTimeoutMs = try Self.milliseconds(given, "seed_frame_timeout_ms")
        delayMs = try Self.milliseconds(given, "post_filter_seed_delay_ms")
        guard delayMs < frameTimeoutMs else { throw SettingRefused("post_filter_seed_delay_ms") }
    }

    private static func milliseconds(_ given: [String: Any], _ key: String) throws -> Double {
        guard let number = given[key] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
              number.doubleValue.isFinite, number.doubleValue >= 0 else { throw SettingRefused(key) }
        return number.doubleValue
    }
}
