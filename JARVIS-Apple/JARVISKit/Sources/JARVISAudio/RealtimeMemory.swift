// RealtimeMemory: the pages the real-time I/O thread touches stay in RAM.
//
// On 2026-11-09 the operator heard crackle while the Mac paged hard (swap 92%
// full, ~3,800 page-ins/s): a render callback that touches a page the kernel
// evicted waits for it to come back from disk -- far past its deadline -- and
// Core Audio plays what it has. The memory the callbacks touch that this
// process owns is pinned (`mlock`): the capture rings the sinks write into,
// and each buffer scheduled on Daniel's player until it has been rendered.
// (AVAudioEngine's and the voice-processing unit's own state are the
// system's; `kAudioDeviceProcessorOverload` -- AudioGraph.onOverload -- says
// whether what is left still misses deadlines.)
//
// A refusal (the locked-memory limit, a kernel that will not) is counted and
// reported, never fatal: the audio runs unpinned and says so.
import Darwin
import Foundation

public enum RealtimeMemory {
    /// The process's account of what is pinned (lock-guarded; any thread).
    /// `mlock` works on whole pages and does not count: two regions sharing a
    /// page (two playback buffers malloc'd side by side) would unlock each
    /// other's edge. So each page carries a count, and is locked when the
    /// first region covering it is pinned and unlocked when the last is released.
    private final class Ledger: @unchecked Sendable {
        private let lock = NSLock()
        private var pages: [UInt: Int] = [:]
        private var refusals = 0
        private var lastError: Int32 = 0
        let pageSize = UInt(getpagesize())

        private func span(_ address: UnsafeRawPointer, _ bytes: Int) -> StrideTo<UInt> {
            let start = UInt(bitPattern: address) & ~(pageSize - 1)
            let end = UInt(bitPattern: address) + UInt(bytes)
            return stride(from: start, to: end, by: Int(pageSize))
        }

        func pin(_ address: UnsafeRawPointer, _ bytes: Int) -> Bool {
            lock.withLock {
                var newlyLocked: [UInt] = []
                for page in span(address, bytes) {
                    if let n = pages[page] { pages[page] = n + 1; continue }
                    if mlock(UnsafeRawPointer(bitPattern: page), Int(pageSize)) != 0 {
                        // Undo this region's partial pin: all or nothing.
                        refusals += 1
                        lastError = errno
                        for p in newlyLocked { munlock(UnsafeRawPointer(bitPattern: p), Int(pageSize)); pages[p] = nil }
                        for p in span(address, bytes) where !newlyLocked.contains(p) {
                            if let n = pages[p], p < page { pages[p] = n - 1 }
                        }
                        return false
                    }
                    pages[page] = 1
                    newlyLocked.append(page)
                }
                return true
            }
        }

        func unpin(_ address: UnsafeRawPointer, _ bytes: Int) {
            lock.withLock {
                for page in span(address, bytes) {
                    guard let n = pages[page] else { continue }
                    if n <= 1 {
                        munlock(UnsafeRawPointer(bitPattern: page), Int(pageSize))
                        pages[page] = nil
                    } else {
                        pages[page] = n - 1
                    }
                }
            }
        }

        func pinCount(_ address: UnsafeRawPointer) -> Int {
            lock.withLock { pages[UInt(bitPattern: address) & ~(pageSize - 1)] ?? 0 }
        }

        var status: Status {
            lock.withLock { Status(lockedBytes: pages.count * Int(pageSize), refusals: refusals, lastError: lastError) }
        }
    }

    private static let ledger = Ledger()

    /// Pin `bytes` from `address` (all of its pages or none). True when locked in RAM.
    @discardableResult
    public static func pin(_ address: UnsafeRawPointer, bytes: Int) -> Bool {
        guard bytes > 0 else { return true }
        return ledger.pin(address, bytes)
    }

    /// How many pinned regions cover the page holding *address* (0: not pinned).
    public static func pinCount(_ address: UnsafeRawPointer) -> Int { ledger.pinCount(address) }

    /// Release a region `pin` returned true for.
    public static func unpin(_ address: UnsafeRawPointer, bytes: Int) {
        guard bytes > 0 else { return }
        ledger.unpin(address, bytes)
    }

    private static let releaser = DispatchQueue(label: "jarvis.audiod.realtime-memory", qos: .utility)

    /// Release regions on the ledger's own queue, holding *owner* (what owns
    /// the memory) until then: for a caller that must not wait -- a player's
    /// completion runs inside `stop()`, and a stop is the user interrupting.
    public static func unpinLater(_ regions: [(UnsafeRawPointer, Int)], keeping owner: AnyObject) {
        guard !regions.isEmpty else { return }
        let held = UnsafeSendable((regions, owner))
        releaser.async {
            for (p, n) in held.value.0 { unpin(p, bytes: n) }
            _ = held.value.1
        }
    }

    public struct Status: Sendable, Codable, Equatable {
        /// Bytes of whole pages locked now.
        public var lockedBytes: Int
        public var refusals: Int
        /// The errno of the last refusal (0: none), e.g. EAGAIN / ENOMEM.
        public var lastError: Int32
        enum CodingKeys: String, CodingKey { case lockedBytes = "locked_bytes", refusals, lastError = "last_error" }
    }

    public static var status: Status { ledger.status }
}

/// Carries a value across a dispatch boundary the compiler cannot check
/// (raw pointers and the object that owns them, released together).
private struct UnsafeSendable<T>: @unchecked Sendable {
    let value: T
    init(_ v: T) { value = v }
}
