//  The engine's words as the service's. NOTHING IS CAPTURED here: no stream is
//  started, only what one would be told and would answer.

#if os(macOS)
import CSightCapture
import Dispatch
import Foundation
import Testing
@testable import JARVISSight

@Suite struct EngineSourceTests {
    /// The ring's stream states (shm_frame_bridge.h), by number.
    @Test(arguments: [(UInt32(3), SightReason.userStopped), (4, .permissionMissing), (0, .streamError), (5, .streamError), (99, .streamError)])
    func aStopIsReportedByItsState(state: UInt32, reason: SightReason) {
        #expect(sight_outcome_of(state).reason == reason)
    }

    @Test func anOutcomeIsAnEpochOrAReason() {
        #expect(SIGHT_APPLIED.report(4) == .applied(4))
        #expect(SIGHT_NOTHING_SHOWN.report(4) == .failed(.everythingExcluded))
        #expect(SIGHT_ERROR.report(4) == .failed(.streamError))
    }

    @Test func aScopeReachesTheEngineWhole() {
        CaptureScope(applications: ["b", "a"], exceptWindows: [9, 3]).withNative { p in
            let s = p.pointee
            #expect((0..<s.application_count).map { String(cString: s.applications[$0]!) } == ["a", "b"])
            #expect((0..<s.except_count).map { s.except_windows[$0] } == [3, 9])
        }
        CaptureScope(applications: [], exceptWindows: []).withNative { p in
            #expect(p.pointee.application_count == 0 && p.pointee.except_count == 0)
        }
    }

    @Test func withNoStreamNothingIsSaidAndNothingBreaks() {
        let ending = DispatchGroup(), source = EngineSource(ending: ending, wakeDirectory: FileManager.default.temporaryDirectory) { _ in Issue.record("said something") }
        source.quarantine(); source.seed(1); source.takeNow(); source.stop()
        source.start(CaptureScope(applications: ["a"], exceptWindows: []))
        source.rescope(CaptureScope(applications: ["a"], exceptWindows: []))
        source.applications { #expect($0 == nil) }
        source.rate(30) { #expect(!$0) }
        source.stop()
        #expect(ending.wait(timeout: .now() + 5) == .success)
    }
}
#endif
