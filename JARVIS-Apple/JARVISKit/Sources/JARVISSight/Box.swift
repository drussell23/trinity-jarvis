//  Box.swift
//  JARVISSight
//
//  A place on the screen, in points.

public struct Box: Hashable, Sendable {
    public let x, y, width, height: Double

    public init(x: Double, y: Double, width: Double, height: Double) {
        (self.x, self.y, self.width, self.height) = (x, y, width, height)
    }

    public var area: Double { max(0, width) * max(0, height) }

    public func union(_ other: Box) -> Box {
        let left = min(x, other.x), top = min(y, other.y)
        return Box(x: left, y: top, width: max(x + width, other.x + other.width) - left,
                   height: max(y + height, other.y + other.height) - top)
    }

    /// The area both have.
    public func shared(_ other: Box) -> Double {
        let across = min(x + width, other.x + other.width) - max(x, other.x)
        let down = min(y + height, other.y + other.height) - max(y, other.y)
        return max(0, across) * max(0, down)
    }

    /// The shared part of the two together: 1 is the same box, 0 apart.
    public func overlap(_ other: Box) -> Double {
        let both = shared(other), either = area + other.area - both
        return either > 0 ? both / either : 0
    }

    public func contains(_ other: Box) -> Bool { other.area > 0 && shared(other) >= other.area }

    /// They share a part or an edge: a caret drawn on a field's border is the field's.
    func touches(_ other: Box) -> Bool {
        x <= other.x + other.width && other.x <= x + width && y <= other.y + other.height && other.y <= y + height
    }

    /// How much of the union would hold neither.
    func waste(_ other: Box) -> Double {
        let around = union(other).area
        return around > 0 ? (around - (area + other.area - shared(other))) / around : 0
    }

    /// *boxes* as fewer: two are one when they overlap, or when their union
    /// wastes at most *maxWaste* of itself. No two of the answer overlap.
    public static func merged(_ boxes: [Box], maxWaste: Double) -> [Box] {
        var found: [Box] = []
        for box in boxes where box.area > 0 {
            var grown = box
            while let i = found.firstIndex(where: { $0.shared(grown) > 0 || $0.waste(grown) <= maxWaste }) {
                grown = grown.union(found.remove(at: i))
            }
            found.append(grown)
        }
        return found.sorted { ($0.y, $0.x) < ($1.y, $1.x) }
    }
}
