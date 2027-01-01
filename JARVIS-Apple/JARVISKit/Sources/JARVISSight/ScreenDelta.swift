//  ScreenDelta.swift
//  JARVISSight
//
//  What the kernel is told of the screen: where it changed, when, and how.
//  No pixel, no hash and no word of it is in here.

public struct ScreenDelta: Equatable, Sendable {
    public enum Kind: String, Sendable { case changed, settled, periodic, media, withheld }

    public let kind: Kind
    public let change: WindowChange
    /// Of `withheld` alone.
    public let why: Withheld?

    init(_ kind: Kind, _ change: WindowChange, why: Withheld? = nil) { (self.kind, self.change, self.why) = (kind, change, why) }

    /// A newer word of the same kind that says all this one does.
    func isCovered(by newer: ScreenDelta) -> Bool {
        guard kind == newer.kind, why == newer.why, change.epoch == newer.change.epoch else { return false }
        if newer.change.whole { return true }
        return !change.whole && change.boxes.allSatisfy { box in newer.change.boxes.contains { $0.contains(box) } }
    }

    func json(_ seq: UInt64) -> [String: Any] {
        var said: [String: Any] = ["seq": seq, "kind": kind.rawValue, "epoch": change.epoch,
                                   "display_time_ns": change.shownNs, "whole": change.whole,
                                   "boxes": change.boxes.map { [$0.x, $0.y, $0.width, $0.height] }]
        if let why { said["why"] = why.rawValue }
        return said
    }
}

extension BurstEvent {
    var delta: ScreenDelta {
        switch self {
        case .changed(let c): return ScreenDelta(.changed, c)
        case .settled(let c): return ScreenDelta(.settled, c)
        }
    }
}
