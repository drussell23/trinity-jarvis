//  Requests.swift
//  JARVISSight
//
//  What the kernel sends, read strictly: every field is required, and one that
//  is missing or unusable is named. Nothing is filled in here.

import CoreFoundation
import Foundation

public struct FieldRefused: Error, Equatable, CustomStringConvertible {
    public let field: String
    public init(_ field: String) { self.field = field }
    public var description: String { "\(field) is missing or unusable" }
}

enum Field {
    static func whole(_ given: [String: Any], _ key: String, _ range: ClosedRange<Double>) throws -> Double {
        guard let n = given[key] as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID(),
              range.contains(n.doubleValue), n.doubleValue == n.doubleValue.rounded() else { throw FieldRefused(key) }
        return n.doubleValue
    }

    static func rate(_ given: [String: Any]) throws -> Int { Int(try whole(given, "fps", 1...Double(Int32.max))) }

    static func flag(_ given: [String: Any], _ key: String) throws -> Bool {
        guard let n = given[key] as? NSNumber, CFGetTypeID(n) == CFBooleanGetTypeID() else { throw FieldRefused(key) }
        return n.boolValue
    }

    static func name(_ given: [String: Any], _ key: String) throws -> String {
        guard let s = given[key] as? String, !s.isEmpty else { throw FieldRefused(key) }
        return s
    }
}

extension CaptureScope {
    /// The scope inside *body*'s "scope".
    public init(in body: [String: Any]) throws {
        guard let scope = body["scope"] as? [String: Any] else { throw FieldRefused("scope") }
        try self.init(scope)
    }

    static let windowIds: ClosedRange<Double> = 1...Double(UInt32.max)

    public init(_ given: [String: Any]) throws {
        guard let names = given["applications"] as? [String], !names.contains(where: \.isEmpty) else {
            throw FieldRefused("applications")
        }
        guard let windows = given["except_windows"] as? [Any] else { throw FieldRefused("except_windows") }
        self.init(applications: Set(names.map { $0.lowercased() }), exceptWindows: Set(try windows.map {
            UInt32(try Field.whole(["except_windows": $0], "except_windows", Self.windowIds))
        }))
    }
}

/// A scope and the number the kernel gave it.
struct ScopeChange {
    let number: UInt64
    let scope: CaptureScope

    init(_ body: [String: Any]) throws {
        number = UInt64(try Field.whole(body, "change", 1...Double(Int64(1) << 53)))
        scope = try CaptureScope(in: body)
    }
}

extension CapturePlan {
    /// Said either way: null asks for none.
    private static func events(_ given: Any?) throws -> EventSettings? {
        if given is NSNull { return nil }
        guard let settings = given as? [String: Any] else { throw FieldRefused("events") }
        do { return try EventSettings(settings) } catch let wrong as FieldRefused { throw FieldRefused("events.\(wrong.field)") }
    }

    public init(_ given: [String: Any]) throws {
        self.init(ring: try Field.name(given, "ring"),
                  window: UInt32(try Field.whole(given, "window", 0...Double(UInt32.max))),
                  display: UInt32(try Field.whole(given, "display", 0...Double(UInt32.max))),
                  framesPerSecond: try Field.rate(given),
                  skipIdleFrames: try Field.flag(given, "skip_idle_frames"),
                  listTimeoutMs: UInt32(try Field.whole(given, "list_timeout_ms", 1...Double(UInt32.max))),
                  changeTimeoutMs: UInt32(try Field.whole(given, "change_timeout_ms", 1...Double(UInt32.max))),
                  events: try Self.events(given["events"]))
    }
}
