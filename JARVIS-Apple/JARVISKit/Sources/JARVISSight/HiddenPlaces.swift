//  HiddenPlaces.swift
//  JARVISSight
//
//  The places whose content is held back, as the kernel read them: password
//  fields, protected apps' windows, windows nothing is known of. A picture is
//  judged by what was hidden when it was shown. When that is not known, or was
//  read too long ago, everything is held back.

import Foundation

/// Why a place is held back. The kernel's own words (`ax_mask.Why`): never a title, a name or a text.
public enum Withheld: String, CaseIterable, Sendable {
    case secureInput = "secure_input"
    case protectedApp = "protected_app"
    case passwordField = "password_field"
    case notKnown = "not_known"
    case outOfDate = "out_of_date"
}

/// What was hidden at one reading, in the points of the stream's pictures.
public struct HiddenSet: Equatable, Sendable {
    public struct Place: Equatable, Sendable {
        public let box: Box, why: Withheld
    }

    /// The same number is the same places; a greater one is newer.
    public let number: UInt64
    /// When the reading began, on the pictures' clock.
    public let readNs: UInt64
    /// Something is typed in secret, or that cannot be told: every place is held back.
    public let secureInput: Bool
    public let places: [Place]

    public init(number: UInt64, readNs: UInt64, secureInput: Bool, places: [Place]) {
        (self.number, self.readNs, self.secureInput, self.places) = (number, readNs, secureInput, places)
    }

    func why(_ box: Box) -> Withheld? { secureInput ? .secureInput : places.first { $0.box.touches(box) }?.why }
}

/// The newest reading, and the one before it: a picture shown between them is judged by both.
struct HiddenPlaces {
    private struct Known { var set: HiddenSet; let sinceNs: UInt64 }

    private let maxAgeNs: UInt64
    private var now: Known?
    private var before: Known?

    init(maxAgeMs: Double) { maxAgeNs = UInt64(maxAgeMs * 1_000_000) }

    /// False: an older word than what is known; nothing is taken of it.
    mutating func took(_ set: HiddenSet) -> Bool {
        guard let known = now else { now = Known(set: set, sinceNs: set.readNs); return true }
        guard set.number >= known.set.number, set.readNs >= known.set.readNs else { return false }
        if set.number == known.set.number {
            now?.set = HiddenSet(number: set.number, readNs: set.readNs, secureInput: known.set.secureInput, places: known.set.places)
        } else {
            (before, now) = (known, Known(set: set, sinceNs: set.readNs))
        }
        return true
    }

    /// Whether what is known still speaks for a picture shown then.
    func isFresh(_ shownNs: UInt64) -> Bool {
        now.map { shownNs <= $0.set.readNs || shownNs - $0.set.readNs <= maxAgeNs } ?? false
    }

    /// Why the place is held back in a picture shown then; nil: it is not.
    func why(_ box: Box, at shownNs: UInt64) -> Withheld? {
        guard let now, isFresh(shownNs) else { return .outOfDate }
        if shownNs >= now.sinceNs { return now.set.why(box) }
        guard let before, shownNs >= before.sinceNs else { return .outOfDate }
        return now.set.why(box) ?? before.set.why(box)
    }

    /// Why it is held back by what is known now, old or not: such a place is not even looked at.
    func known(_ box: Box) -> Withheld? { now?.set.why(box) }
}

extension HiddenSet {
    /// Read strictly from the kernel's request.
    init(_ given: [String: Any]) throws {
        let most = Double(Int64(1) << 53)
        guard let places = given["places"] as? [[String: Any]] else { throw FieldRefused("places") }
        self.init(number: UInt64(try Field.whole(given, "number", 1...most)),
                  readNs: UInt64(try Field.whole(given, "read_ns", 0...Double(Int64.max))),
                  secureInput: try Field.flag(given, "secure_input"), places: try places.map(Place.init))
    }
}

extension HiddenSet.Place {
    init(_ given: [String: Any]) throws {
        guard let sides = given["box"] as? [NSNumber], sides.count == 4,
              sides.allSatisfy({ CFGetTypeID($0) != CFBooleanGetTypeID() && $0.doubleValue.isFinite }) else {
            throw FieldRefused("places.box")
        }
        guard let word = given["why"] as? String, let why = Withheld(rawValue: word) else { throw FieldRefused("places.why") }
        let n = sides.map(\.doubleValue)
        (box, self.why) = (Box(x: n[0], y: n[1], width: n[2], height: n[3]), why)
    }
}
