import XCTest
@testable import JARVISKit

/// `event:sight` -- whether JARVIS is watching the screen and who is sending
/// pictures, as `backend/core/sight_indicator.py` sends it (`payload()`).
/// `tests/core/test_sight_indicator.py` checks the frame below has exactly
/// the keys the supervisor sends.
final class SightEventTests: XCTestCase {

    private func frame(seq: Int, watching: Bool, sending: Bool, pid: Int = 4242,
                       expires: String = "1797000000.5") -> Data {
        // FRAME-BEGIN
        """
        {"type":"sight","command_id":"sight","state_seq":\(seq),"watching":\(watching),"sending":\(sending),
         "active_sends":[{"caller":"computer_use","destination":"cloud_paid","provenance":"screen_capture","count":2}],
         "hud_connected":true,"degraded":"","pid":\(pid),"expires_at":\(expires)}
        """.data(using: .utf8)!
        // FRAME-END
    }

    private func event(_ data: Data) -> SightEvent? {
        guard case .sight(let event)? = SSEClient.event(type: "sight", data: data) else { return nil }
        return event
    }

    func testTheSightFrameDecodesIntoTheSightEvent() throws {
        let decoded = try XCTUnwrap(event(frame(seq: 3, watching: true, sending: true)))
        XCTAssertEqual(decoded.stateSeq, 3)
        XCTAssertTrue(decoded.watching)
        XCTAssertTrue(decoded.sending)
        XCTAssertEqual(decoded.activeSends, [.init(caller: "computer_use", destination: "cloud_paid",
                                                   provenance: "screen_capture", count: 2)])
        XCTAssertEqual(decoded.hudConnected, true)
        XCTAssertEqual(decoded.pid, 4242)
        XCTAssertEqual(decoded.expiresAt, 1797000000.5)
        XCTAssertEqual(decoded.line, "Watching the screen · Sending: computer_use → cloud_paid")
    }

    func testANullExpiryDecodesAndNeverExpires() throws {
        let decoded = try XCTUnwrap(event(frame(seq: 1, watching: true, sending: false, expires: "null")))
        XCTAssertNil(decoded.expiresAt)
        XCTAssertFalse(decoded.expired(at: Date.distantFuture))
    }

    func testAnOlderStateOfTheSameProcessNeverReplacesANewerOne() throws {
        let newer = try XCTUnwrap(event(frame(seq: 5, watching: true, sending: false)))
        let older = try XCTUnwrap(event(frame(seq: 4, watching: false, sending: false)))
        let restarted = try XCTUnwrap(event(frame(seq: 1, watching: false, sending: false, pid: 7)))
        XCTAssertFalse(older.supersedes(newer))
        XCTAssertFalse(newer.supersedes(newer))
        XCTAssertTrue(newer.supersedes(older))
        XCTAssertTrue(restarted.supersedes(newer), "a restarted kernel numbers from 1 again")
        XCTAssertTrue(older.supersedes(nil))
    }

    func testAStatePastItsExpiryIsExpired() throws {
        let decoded = try XCTUnwrap(event(frame(seq: 1, watching: true, sending: false)))
        XCTAssertFalse(decoded.expired(at: Date(timeIntervalSince1970: 1797000000.0)))
        XCTAssertTrue(decoded.expired(at: Date(timeIntervalSince1970: 1797000001.0)))
    }

    func testIdleSaysNothingAndABrokenFrameIsDropped() throws {
        XCTAssertEqual(try XCTUnwrap(event(frame(seq: 2, watching: false, sending: false))).line, "")
        XCTAssertNil(SSEClient.event(type: "sight", data: Data("{\"watching\":1}".utf8)))
    }
}
