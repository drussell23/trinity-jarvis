import Foundation
import Testing
@testable import JARVISKit

/// The fixture the Python twin is tested against too.
private func fixture() throws -> Data {
    let repo = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent()           // JARVISKitTests .. repo
    return try Data(contentsOf: repo.appendingPathComponent("tests/fixtures/sovereign_state/v1.json"))
}

@Test func sovereignStateReadsTheSharedFixture() throws {
    let state = try #require(try SovereignState.decode(try fixture()))
    #expect(state.generationSeq == 42)
    #expect(state.pressureTier == "HIGH")
    #expect(state.leaseTtlNs == 15_000_000_000)
    #expect(state.reclaimDirectives.first?["tier"] == .number(3))
}

@Test func sovereignStateKeysAreExactlyTheFixturesKeys() throws {
    let keys = try #require(try JSONSerialization.jsonObject(with: try fixture()) as? [String: Any]).keys
    #expect(Set(keys) == Set(SovereignState.CodingKeys.allCases.map(\.rawValue)))
}

@Test func sovereignStateRoundTrips() throws {
    let state = try #require(try SovereignState.decode(try fixture()))
    let again = try #require(try SovereignState.decode(try JSONEncoder().encode(state)))
    #expect(again == state)
}

@Test func sovereignStateOfAnotherVersionIsNotTaken() throws {
    var object = try #require(try JSONSerialization.jsonObject(with: try fixture()) as? [String: Any])
    object["schema_version"] = 2
    #expect(try SovereignState.decode(try JSONSerialization.data(withJSONObject: object)) == nil)
}

@Test func sovereignStateMissingAFieldThrows() throws {
    var object = try #require(try JSONSerialization.jsonObject(with: try fixture()) as? [String: Any])
    object.removeValue(forKey: "writer_boot_session_uuid")
    #expect(throws: (any Error).self) { try SovereignState.decode(try JSONSerialization.data(withJSONObject: object)) }
}

@Test func sovereignStateTakesANullGpuReadingAndKeepsTheKey() throws {
    var object = try #require(try JSONSerialization.jsonObject(with: try fixture()) as? [String: Any])
    object["wired_gpu_mb"] = NSNull()
    let state = try #require(try SovereignState.decode(try JSONSerialization.data(withJSONObject: object)))
    #expect(state.wiredGpuMb.value == nil)
    let written = try #require(try JSONSerialization.jsonObject(with: try JSONEncoder().encode(state)) as? [String: Any])
    #expect(written["wired_gpu_mb"] is NSNull)
}

@Test func sovereignStateWithoutTheGpuKeyThrows() throws {
    var object = try #require(try JSONSerialization.jsonObject(with: try fixture()) as? [String: Any])
    object.removeValue(forKey: "wired_gpu_mb")
    #expect(throws: (any Error).self) { try SovereignState.decode(try JSONSerialization.data(withJSONObject: object)) }
}
