//  DaemonOptions.swift
//  JARVISSight
//
//  What `jarvis-sightd run` is told. The kernel decides every one of these
//  (its policy, its folders); the daemon has no value of its own, and one that
//  is missing or unusable is named.

import Foundation

public struct DaemonOptions: Equatable, Sendable {
    public let directory: URL
    /// The process this daemon ends with. Required: nothing watches a screen for nobody.
    public let parent: Int32
    /// A controller silent for longer than this is presumed gone.
    public let staleAfterMs: Double
    /// The longest an ordered stop may take once the parent is gone.
    public let exitDeadlineMs: Double
    public let maxFrameBytes: Int
    /// How many streams may be open at once.
    public let maxStreams: Int
    /// Serve the channel, capture nothing (OfflineSource).
    public let offline: Bool

    public var socket: URL { directory.appendingPathComponent("sightd.sock") }
    public var key: URL { directory.appendingPathComponent("channel.key") }

    public init(_ arguments: [String]) throws {
        var given: [String: String] = [:], rest = arguments[...], offline = false
        while let name = rest.popFirst() {
            if name == "--offline" { offline = true; continue }
            guard Self.names.contains(name), given[name] == nil, let value = rest.popFirst() else { throw FieldRefused(name) }
            given[name] = value
        }
        guard let path = given["--dir"], path.hasPrefix("/") else { throw FieldRefused("--dir") }
        directory = URL(fileURLWithPath: path, isDirectory: true)
        parent = Int32(try Self.whole(given, "--parent", 2...Double(Int32.max)))
        staleAfterMs = try Self.whole(given, "--stale-after-ms", 1...Self.dayMs)
        exitDeadlineMs = try Self.whole(given, "--exit-deadline-ms", 1...Self.dayMs)
        maxFrameBytes = Int(try Self.whole(given, "--max-frame-bytes", 1...Double(Int32.max)))
        maxStreams = Int(try Self.whole(given, "--max-streams", 1...Double(Int32.max)))
        self.offline = offline
    }

    private static let names: Set<String> = ["--dir", "--parent", "--stale-after-ms", "--exit-deadline-ms",
                                             "--max-frame-bytes", "--max-streams"]
    private static let dayMs = 86_400_000.0            // anything longer is a mistake, not a limit

    private static func whole(_ given: [String: String], _ name: String, _ range: ClosedRange<Double>) throws -> Double {
        guard let text = given[name], let number = Int64(text), range.contains(Double(number)) else { throw FieldRefused(name) }
        return Double(number)
    }
}
