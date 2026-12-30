//  DrainedPredictionTests.swift
//
//  Every Core ML prediction of the decode runs in an autorelease pool of its own
//  (`drained`, ParakeetStream.swift). Without one, a bench sweep that never
//  returned to a run loop kept every prediction's IOSurface-backed outputs until
//  Core ML aborted ("Failed to allocate memory IOSurface object", 2026-11-30 and
//  2026-12-01: past ~300 decodes in one process). With it, 83 clips x 9 weights x
//  2 lists (~1,500 decodes) ran to the end in one process (2026-12-01, 1,868 s).

import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
struct DrainedPredictionTests {
    private struct Boom: Error {}

    @Test func whatTheBodyReturnsIsKept() throws {
        let kept: NSMutableArray = try drained { NSMutableArray(array: [1, 2, 3]) }
        #expect(kept.count == 3)
    }

    @Test func anErrorPassesThrough() {
        #expect(throws: Boom.self) { try drained { () throws -> Int in throw Boom() } }
    }

    @Test func whatTheBodyAutoreleasedIsFreedWhenItReturns() {
        weak var leftBehind: NSObject?
        drained {
            let temporary = NSObject()
            leftBehind = temporary
            // Handed to the pool, as Core ML hands back its outputs.
            _ = Unmanaged.passRetained(temporary).autorelease()
        }
        #expect(leftBehind == nil, "an autoreleased object outlived its prediction's pool")
    }
}
}
