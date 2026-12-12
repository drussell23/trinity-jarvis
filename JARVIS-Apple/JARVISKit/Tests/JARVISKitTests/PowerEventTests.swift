import XCTest
@testable import JARVISKit

/// `event:power` -- whether JARVIS keeps the Mac awake, as
/// `backend/core/power_kernel.py` sends it (`PowerState.record()`).
final class PowerEventTests: XCTestCase {

    /// The bytes the supervisor sends (keys as `PowerState.record()` names them).
    private func frame(awake: Bool, yielded: String, pct: String = "64") -> Data {
        """
        {"type":"power","command_id":"power","enabled":true,"source":"battery","battery_pct":\(pct),
         "charging":false,"low_power_mode":false,"thermal":"nominal","system_awake":\(awake),
         "display_awake":false,"why":"a reply is under way","yielded":"\(yielded)",
         "holders":["a reply is under way"],"since":1796000000.0,"failed":"",
         "badge":"Battery 64% · Awake (a reply is under way)"}
        """.data(using: .utf8)!
    }

    func testThePowerFrameDecodesIntoThePowerEvent() throws {
        guard case .power(let event)? = SSEClient.event(type: "power", data: frame(awake: true, yielded: "")) else {
            return XCTFail("event:power did not decode")
        }
        XCTAssertEqual(event.badge, "Battery 64% · Awake (a reply is under way)")
        XCTAssertTrue(event.systemAwake)
        XCTAssertFalse(event.displayAwake)
        XCTAssertEqual(event.holders, ["a reply is under way"])
        XCTAssertEqual(event.source, "battery")
        XCTAssertEqual(event.batteryPct, 64)
    }

    func testANullChargeDecodes() throws {
        guard case .power(let event)? = SSEClient.event(type: "power", data: frame(awake: false, yielded: "", pct: "null")) else {
            return XCTFail("a mains-only Mac's frame did not decode")
        }
        XCTAssertNil(event.batteryPct)
    }

    func testTheMarkIsNothingAwakeOrYielded() throws {
        func mark(_ awake: Bool, _ yielded: String) -> PowerEvent.Mark? {
            guard case .power(let e)? = SSEClient.event(type: "power", data: frame(awake: awake, yielded: yielded)) else {
                return nil
            }
            return e.mark
        }
        XCTAssertEqual(mark(false, ""), PowerEvent.Mark.none)
        XCTAssertEqual(mark(true, ""), .awake)
        XCTAssertEqual(mark(false, "Low Power Mode is on"), .yielded)
    }

    func testABrokenPowerFrameIsDroppedAndOtherTypesAreUnchanged() {
        XCTAssertNil(SSEClient.event(type: "power", data: Data("{\"badge\":1}".utf8)))
        XCTAssertNil(SSEClient.event(type: "nonsense", data: Data("{}".utf8)))
        guard case .heartbeat? = SSEClient.event(type: "heartbeat", data: Data("{}".utf8)) else {
            return XCTFail("heartbeat changed")
        }
    }
}
