//  CaptureRing.swift
//  JARVISAudio
//
//  The continuous record of one tap, written by the render thread and read by
//  everything else.
//
//  WHY A RING THAT NEVER STOPS
//  ---------------------------
//  Speech is detected AFTER it starts: Silero needs a whole window of audio
//  before it can say "speech", and a person's first consonant is in that
//  window. A recorder that starts at the onset has already lost it. So both
//  taps are recorded all the time, and an utterance is not "captured" — it is
//  a RANGE of frames that is copied out once the VAD has said where it began
//  (`PreRollEstimator` says how far back to reach).
//
//  REAL-TIME DISCIPLINE
//  --------------------
//  `write` runs on the render thread. It does two `memcpy`s at most, one
//  release-store, and nothing else: no allocation, no lock, no Swift async, no
//  ARC traffic (all storage is raw and allocated once, when the format is
//  known). The single writer publishes a monotonic frame count; readers never
//  block the writer and never take a lock — they copy, then VALIDATE that the
//  writer did not lap them while they copied (seqlock), and report a lost range
//  honestly instead of returning torn audio.
//
//  TIME
//  ----
//  Every write records an anchor (absolute frame index, host time). Two taps on
//  two HAL clients have independent frame counters but share the host clock,
//  so host time is how a range on one tap is found on the other, and how the
//  echo reference (rendered on the OUTPUT side) is lined up with the raw mic.

import Foundation
import JARVISAudioRT

public final class CaptureRing: @unchecked Sendable {
    // @unchecked: the only mutable state is raw memory touched by exactly one
    // writer (the render thread) and published through C11 atomics; every
    // reader access is validated against the published count.

    public let capacity: Int
    public let sampleRate: Double
    private let storage: UnsafeMutablePointer<Float>
    private let written: UnsafeMutablePointer<jarvis_atomic_i64>

    private let anchorCapacity: Int
    private let anchorFrame: UnsafeMutablePointer<Int64>
    private let anchorHost: UnsafeMutablePointer<UInt64>
    private let anchorsWritten: UnsafeMutablePointer<jarvis_atomic_i64>
    private let largestDelivery: UnsafeMutablePointer<jarvis_atomic_i64>
    /// Host time the tap's engine was started (`arm`), and of its first
    /// delivery; 0 until each happens. Bit patterns of UInt64 host times.
    private let armedHost: UnsafeMutablePointer<jarvis_atomic_i64>
    private let firstHost: UnsafeMutablePointer<jarvis_atomic_i64>
    /// The deliveries' own clocks (`DeliveryClock`), one slot each.
    private let clock: UnsafeMutablePointer<jarvis_atomic_i64>
    private enum Slot: Int, CaseIterable { case deliveries, frames, age, oldest, missing, expected }
    /// The ring's samples and anchors are pinned in RAM (`RealtimeMemory`):
    /// the render thread writes them, and a page evicted under memory
    /// pressure would stall it past its deadline. False: the kernel refused.
    public let memoryLocked: Bool

    /// - Parameters:
    ///   - seconds: how much history to keep.
    ///   - sampleRate: the tap's format rate (from the hardware, never assumed).
    ///   - maxCallbackFrames: the largest render quantum the device can deliver;
    ///     sizes the anchor ring so it always spans the same history as the samples.
    public init(seconds: Double, sampleRate: Double, maxCallbackFrames: Int) {
        precondition(sampleRate > 0 && seconds > 0 && maxCallbackFrames > 0)
        self.sampleRate = sampleRate
        self.capacity = max(1, Int((seconds * sampleRate).rounded(.up)))
        storage = .allocate(capacity: capacity)
        storage.initialize(repeating: 0, count: capacity)
        written = .allocate(capacity: 1)
        jarvis_atomic_init(written, 0)
        // One anchor per callback; the smallest callback the HAL delivers is
        // well above 16 frames, so capacity/16 anchors always cover the ring.
        anchorCapacity = max(64, capacity / 16 + 1)
        anchorFrame = .allocate(capacity: anchorCapacity)
        anchorHost = .allocate(capacity: anchorCapacity)
        anchorFrame.initialize(repeating: 0, count: anchorCapacity)
        anchorHost.initialize(repeating: 0, count: anchorCapacity)
        anchorsWritten = .allocate(capacity: 1)
        jarvis_atomic_init(anchorsWritten, 0)
        largestDelivery = .allocate(capacity: 1)
        jarvis_atomic_init(largestDelivery, 0)
        armedHost = .allocate(capacity: 1)
        jarvis_atomic_init(armedHost, 0)
        firstHost = .allocate(capacity: 1)
        clock = .allocate(capacity: Slot.allCases.count)
        for s in Slot.allCases { jarvis_atomic_init(clock + s.rawValue, 0) }
        jarvis_atomic_init(firstHost, 0)
        _ = maxCallbackFrames
        let pinned = [RealtimeMemory.pin(storage, bytes: capacity * MemoryLayout<Float>.stride),
                      RealtimeMemory.pin(anchorFrame, bytes: anchorCapacity * MemoryLayout<Int64>.stride),
                      RealtimeMemory.pin(anchorHost, bytes: anchorCapacity * MemoryLayout<UInt64>.stride)]
        memoryLocked = !pinned.contains(false)
        pinnedRegions = pinned
    }

    /// Which of (samples, anchor frames, anchor hosts) were pinned.
    private let pinnedRegions: [Bool]

    deinit {
        let regions: [(UnsafeRawPointer, Int)] = [
            (UnsafeRawPointer(storage), capacity * MemoryLayout<Float>.stride),
            (UnsafeRawPointer(anchorFrame), anchorCapacity * MemoryLayout<Int64>.stride),
            (UnsafeRawPointer(anchorHost), anchorCapacity * MemoryLayout<UInt64>.stride)]
        for (pinned, (p, n)) in zip(pinnedRegions, regions) where pinned { RealtimeMemory.unpin(p, bytes: n) }
        storage.deallocate()
        written.deallocate()
        anchorFrame.deallocate()
        anchorHost.deallocate()
        anchorsWritten.deallocate()
        largestDelivery.deallocate()
        armedHost.deallocate()
        firstHost.deallocate()
        clock.deallocate()
    }

    // MARK: - Writer (render thread)

    /// Append `count` frames that began at `hostTime`. RENDER-THREAD SAFE.
    @inline(__always)
    public func write(_ src: UnsafePointer<Float>, count: Int, hostTime: UInt64) {
        guard count > 0 else { return }
        let start = jarvis_atomic_load_acquire(written)
        // Anchor first, published before the samples it describes, so a reader
        // that sees the samples can always find their time.
        let a = jarvis_atomic_load_acquire(anchorsWritten)
        let slot = Int(a % Int64(anchorCapacity))
        anchorFrame[slot] = start
        anchorHost[slot] = hostTime
        jarvis_atomic_store_release(anchorsWritten, a + 1)
        if a == 0 { jarvis_atomic_store_release(firstHost, Int64(bitPattern: hostTime)) }

        let take = min(count, capacity)
        let skip = count - take                      // a callback longer than the ring keeps its tail
        let head = Int((start + Int64(skip)) % Int64(capacity))
        let first = min(take, capacity - head)
        storage.advanced(by: head).update(from: src.advanced(by: skip), count: first)
        if take > first {
            storage.update(from: src.advanced(by: skip + first), count: take - first)
        }
        jarvis_atomic_store_release(written, start + Int64(count))
    }

    /// Note one delivery of `frames` from the device (one callback, however
    /// many writes it is split into). RENDER-THREAD SAFE: one load, at most
    /// one store, single writer.
    @inline(__always)
    public func noteDelivery(frames: Int) {
        if Int64(frames) > jarvis_atomic_load_acquire(largestDelivery) {
            jarvis_atomic_store_release(largestDelivery, Int64(frames))
        }
    }

    /// Note when a delivery's audio was captured (the device's own sample
    /// count, and its host time) and when it reached us. Audio that waited
    /// somewhere before this callback shows as age; audio dropped before it,
    /// as missing frames. RENDER-THREAD SAFE: loads and stores, single writer.
    @inline(__always)
    public func noteClock(frames: Int, sampleTime: Double, hostTime: UInt64, arrived: UInt64) {
        let n = Int64(frames), age = Int64(bitPattern: arrived &- hostTime)
        store(.deliveries, load(.deliveries) + 1)
        store(.frames, n)
        store(.age, age)
        store(.oldest, max(age, load(.oldest)))
        guard let at = Int64(exactly: sampleTime.rounded()) else { return }          // none given, or none that is a count
        if load(.deliveries) > 1 { store(.missing, load(.missing) + max(0, at - load(.expected))) }
        store(.expected, at + n)
    }

    @inline(__always) private func load(_ s: Slot) -> Int64 { jarvis_atomic_load_acquire(clock + s.rawValue) }
    @inline(__always) private func store(_ s: Slot, _ v: Int64) { jarvis_atomic_store_release(clock + s.rawValue, v) }

    // MARK: - Readers (any thread)

    /// The longest single delivery this tap has made, in seconds (0 before
    /// any). Two HAL clients of one device each deliver on their own
    /// callbacks, so one may trail the other by up to its own delivery: this
    /// is that bound, as measured on this device, not assumed.
    public var largestDeliverySeconds: Double {
        Double(jarvis_atomic_load_acquire(largestDelivery)) / sampleRate
    }

    /// What this tap's deliveries have said about their own time so far.
    public var deliveryClock: DeliveryClock {
        let ms = { (s: Slot) in Double(self.load(s)) / Double(HostClock.ticks(ofSeconds: 1)) * 1000 }
        return DeliveryClock(deliveries: load(.deliveries), frames: load(.frames), ageMs: ms(.age), oldestMs: ms(.oldest),
                             queuedFrames: Int64((ms(.age) / 1000 * sampleRate).rounded()), missingFrames: load(.missing))
    }

    /// Frames written since the ring was created (monotonic).
    public var framesWritten: Int64 { jarvis_atomic_load_acquire(written) }

    /// Record that the tap's engine is being started now (off the render
    /// thread, once, before the first delivery can arrive).
    public func arm(at hostTime: UInt64 = HostClock.now) {
        jarvis_atomic_store_release(armedHost, Int64(bitPattern: hostTime))
    }

    /// Host time the tap's engine was started, nil if it was never armed.
    public var armedHostTime: UInt64? {
        let v = jarvis_atomic_load_acquire(armedHost)
        return v == 0 ? nil : UInt64(bitPattern: v)
    }

    /// How long this tap took from being started to its first delivery -- on
    /// this device, now; nil until both happened.
    public var startLatencySeconds: Double? {
        let a = jarvis_atomic_load_acquire(armedHost), f = jarvis_atomic_load_acquire(firstHost)
        guard a != 0, f != 0 else { return nil }
        return max(0, HostClock.seconds(from: UInt64(bitPattern: a), to: UInt64(bitPattern: f)))
    }

    /// Oldest frame still held.
    public var oldestFrame: Int64 { max(0, framesWritten - Int64(capacity)) }

    public enum ReadResult: Equatable, Sendable {
        case ok
        /// Not written yet.
        case notYet
        /// Overwritten before (or while) it was read.
        case lost
    }

    /// Copy frames `[from, from+count)` into `dst`. Never blocks the writer.
    public func read(from: Int64, count: Int, into dst: UnsafeMutablePointer<Float>) -> ReadResult {
        guard count > 0 else { return .ok }
        let w1 = jarvis_atomic_load_acquire(written)
        if from + Int64(count) > w1 { return .notYet }
        if from < w1 - Int64(capacity) || from < 0 { return .lost }
        let head = Int(from % Int64(capacity))
        let first = min(count, capacity - head)
        dst.update(from: storage.advanced(by: head), count: first)
        if count > first { dst.advanced(by: first).update(from: storage, count: count - first) }
        let w2 = jarvis_atomic_load_after_reads(written)
        return from < w2 - Int64(capacity) ? .lost : .ok
    }

    /// Convenience copy into a new array (off the render thread only).
    public func copy(from: Int64, count: Int) -> (ReadResult, [Float]) {
        var out = [Float](repeating: 0, count: max(0, count))
        let r = out.withUnsafeMutableBufferPointer { read(from: from, count: count, into: $0.baseAddress!) }
        return (r, out)
    }

    // MARK: - Time

    /// The latest anchor at or before `frame`, scanning back from the newest.
    private func anchor(atOrBefore frame: Int64) -> (Int64, UInt64)? {
        let n = jarvis_atomic_load_acquire(anchorsWritten)
        guard n > 0 else { return nil }
        let lo = max(0, n - Int64(anchorCapacity))
        var i = n - 1
        while i >= lo {
            let slot = Int(i % Int64(anchorCapacity))
            let f = anchorFrame[slot], h = anchorHost[slot]
            if f <= frame { return (f, h) }
            i -= 1
        }
        let slot = Int(lo % Int64(anchorCapacity))
        return (anchorFrame[slot], anchorHost[slot])
    }

    /// Host time at which `frame` was captured, interpolated from the nearest
    /// anchor at the nominal rate (the drift over one callback is negligible;
    /// across callbacks every anchor re-syncs).
    public func hostTime(ofFrame frame: Int64) -> UInt64? {
        guard let (f, h) = anchor(atOrBefore: frame) else { return nil }
        let dt = Double(frame - f) / sampleRate
        return HostClock.add(seconds: dt, to: h)
    }

    /// The frame captured at `hostTime` (nearest), or nil before any write.
    public func frame(atHostTime hostTime: UInt64) -> Int64? {
        let n = jarvis_atomic_load_acquire(anchorsWritten)
        guard n > 0 else { return nil }
        let lo = max(0, n - Int64(anchorCapacity))
        var i = n - 1
        while i >= lo {
            let slot = Int(i % Int64(anchorCapacity))
            if anchorHost[slot] <= hostTime {
                let dt = HostClock.seconds(from: anchorHost[slot], to: hostTime)
                return anchorFrame[slot] + Int64((dt * sampleRate).rounded())
            }
            i -= 1
        }
        let slot = Int(lo % Int64(anchorCapacity))
        let dt = HostClock.seconds(from: hostTime, to: anchorHost[slot])
        return anchorFrame[slot] - Int64((dt * sampleRate).rounded())
    }
}

/// How a tap's audio reached its ring (numbers only). `ageMs` is how long the
/// latest delivery had waited since its host time, `queuedFrames` that in
/// frames; `missingFrames` what the device counted and never delivered.
public struct DeliveryClock: Sendable, Codable, Equatable {
    public var deliveries: Int64
    public var frames: Int64
    public var ageMs: Double
    public var oldestMs: Double
    public var queuedFrames: Int64
    public var missingFrames: Int64
    enum CodingKeys: String, CodingKey {
        case deliveries, frames, ageMs = "age_ms", oldestMs = "oldest_ms", queuedFrames = "queued_frames", missingFrames = "missing_frames"
    }
}
