//  Outbox.swift
//  JARVISSight
//
//  What one stream still has to say while its reader is slow. It never holds
//  more than the policy's limit: a newer word replaces the one it covers, and
//  past the limit the oldest `settled` is let go first. What was let go is
//  said once, with the number after which something is missing.

import Foundation

struct Outbox {
    private struct Waiting { let seq: UInt64, delta: ScreenDelta, bytes: Int }

    private let limits: EventSettings.Outbox
    private var waiting: [Waiting] = []
    private var bytes = 0
    private var seq: UInt64 = 0                        // the newest event's number; a covered one leaves a gap
    private var dropped = 0
    private var since: UInt64 = 0                      // nothing up to this number is missing

    init(_ limits: EventSettings.Outbox) { self.limits = limits }

    mutating func add(_ delta: ScreenDelta) {
        seq += 1
        for i in waiting.indices.reversed() where waiting[i].delta.isCovered(by: delta) { remove(i) }
        let size = (try? JSONSerialization.data(withJSONObject: delta.json(seq)).count) ?? limits.maxBytes + 1
        waiting.append(Waiting(seq: seq, delta: delta, bytes: size))
        bytes += size
        while waiting.count > limits.maxEvents || bytes > limits.maxBytes { drop() }
    }

    /// All that waits, as one message; nil when there is nothing to say.
    mutating func take(nowNs: UInt64) -> [String: Any]? {
        guard !waiting.isEmpty || dropped > 0 else { return nil }
        var said: [String: Any] = ["type": "changes", "provenance": "UNTRUSTED_SCREEN", "emitted_ns": nowNs,
                                   "events": waiting.map { $0.delta.json($0.seq) }]
        if dropped > 0 { said["lagged"] = ["dropped": dropped, "since_seq": since] }
        (waiting, bytes, dropped) = ([], 0, 0)
        return said
    }

    /// Nothing that waits may be told any more: the filter it was seen under is over.
    mutating func forget() { (waiting, bytes, dropped) = ([], 0, 0) }

    private mutating func remove(_ i: Int) { bytes -= waiting.remove(at: i).bytes }

    private mutating func drop() {
        let i = waiting.firstIndex { $0.delta.kind == .settled } ?? 0
        since = dropped == 0 ? waiting[i].seq - 1 : min(since, waiting[i].seq - 1)
        dropped += 1
        remove(i)
    }
}
