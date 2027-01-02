import AVFoundation
import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
/// The pages the render thread touches are pinned in RAM (2026-11-09: the
/// operator heard crackle while the Mac paged hard). Asserted per page: other
/// suites pin their own rings in parallel.
@Suite(.serialized) struct RealtimeMemoryTests {
    @Test func aRegionIsPinnedAndReleasedWholePages() throws {
        let page = Int(getpagesize())
        let p = UnsafeMutableRawPointer.allocate(byteCount: 3 * page, alignment: page)
        defer { p.deallocate() }
        #expect(RealtimeMemory.pin(p, bytes: 3 * page))
        #expect((0..<3).allSatisfy { RealtimeMemory.pinCount(p + $0 * page) == 1 })
        RealtimeMemory.unpin(p, bytes: 3 * page)
        #expect((0..<3).allSatisfy { RealtimeMemory.pinCount(p + $0 * page) == 0 })
    }

    /// Two regions on one page: releasing one keeps the page pinned for the other.
    @Test func aSharedPageStaysPinnedUntilItsLastRegionIsReleased() throws {
        let page = Int(getpagesize())
        let p = UnsafeMutableRawPointer.allocate(byteCount: page, alignment: page)
        defer { p.deallocate() }
        let a = UnsafeRawPointer(p), b = UnsafeRawPointer(p + page / 2)
        #expect(RealtimeMemory.pin(a, bytes: page / 2) && RealtimeMemory.pin(b, bytes: page / 2))
        #expect(RealtimeMemory.pinCount(a) == 2)
        RealtimeMemory.unpin(a, bytes: page / 2)
        #expect(RealtimeMemory.pinCount(b) == 1)
        RealtimeMemory.unpin(b, bytes: page / 2)
        #expect(RealtimeMemory.pinCount(b) == 0)
    }

    @Test func captureRingsArePinned() throws {
        let ring = CaptureRing(seconds: 2, sampleRate: 48_000, maxCallbackFrames: 480)
        #expect(ring.memoryLocked)
        #expect(RealtimeMemory.status.refusals == 0)
    }

    /// A buffer scheduled on Daniel's player is pinned until it is rendered.
    @Test func aScheduledBufferIsReleasedOnceRendered() throws {
        let h = try Harness()
        let fmt = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
        let b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 9_600)!
        b.frameLength = 9_600
        let data = UnsafeRawPointer(b.floatChannelData![0])
        let t = h.q.sync { h.mouth.enqueue(requestId: "pin", text: "x") }
        try h.q.sync { try h.mouth.add(format: fmt, to: t) }
        h.q.sync { h.mouth.add(buffer: b, to: t) }
        #expect(RealtimeMemory.pinCount(data) >= 1)
        h.render(seconds: 0.5)
        Thread.sleep(forTimeInterval: 0.1)                 // the completion runs off the render thread
        #expect(RealtimeMemory.pinCount(data + 9_600 * 4 / 2) == 0)
    }
}
}
