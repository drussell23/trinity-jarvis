//  The daemon on a real socket, capturing nothing.

import CryptoKit
import Darwin
import Foundation
@testable import JARVISLink
import Testing
@testable import JARVISSight

private func arguments(_ dir: String = "/d") -> [String] {
    ["--dir", dir, "--parent", "77", "--stale-after-ms", "2000", "--exit-deadline-ms", "300", "--max-frame-bytes", "65536", "--max-streams", "2"]
}

@Suite struct DaemonOptionsTests {
    @Test func everyOptionIsRead() throws {
        let o = try DaemonOptions(arguments() + ["--offline"])
        #expect(o.socket.path == "/d/sightd.sock" && o.key.path == "/d/channel.key" && o.parent == 77 && o.offline)
        #expect(o.staleAfterMs == 2000 && o.exitDeadlineMs == 300 && o.maxFrameBytes == 65536 && o.maxStreams == 2)
        #expect(try !DaemonOptions(arguments()).offline)
    }

    @Test(arguments: [0, 2, 4, 6, 8, 10]) func anOptionMissingOrUnusableIsNamed(at i: Int) {
        let name = arguments()[i]
        var without = arguments(); without.removeSubrange(i...(i + 1))
        #expect(throws: FieldRefused(name)) { try DaemonOptions(without) }
        for wrong in ["", "x", "0", "-1", "1.5", "99999999999999"] {
            var given = arguments(); given[i + 1] = wrong
            #expect(throws: FieldRefused(name)) { try DaemonOptions(given) }
        }
        #expect(throws: FieldRefused(name)) { try DaemonOptions(arguments() + [name, "5"]) }   // said twice
    }

    @Test func aParentIsNeverLaunchdAndAnUnknownOptionIsNamed() {
        var given = arguments(); given[3] = "1"
        #expect(throws: FieldRefused("--parent")) { try DaemonOptions(given) }
        #expect(throws: FieldRefused("--nonsense")) { try DaemonOptions(arguments() + ["--nonsense", "1"]) }
    }
}

/// A controller that blocks, with a limit on every wait.
private final class Client {
    private let fd: Int32
    private var decoder = Wire.Decoder(maxFrameBytes: 65536), session: Wire.Session?
    private var sent: UInt64 = 0, received: UInt64 = 0
    struct Silent: Error {}

    init(_ path: String, _ key: SymmetricKey) throws {
        fd = socket(AF_UNIX, SOCK_STREAM, 0)
        var limit = timeval(tv_sec: 5, tv_usec: 0), address = sockaddr_un()
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, socklen_t(MemoryLayout<timeval>.size))
        #expect(ControlServer.fill(&address, path))
        let joined = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        guard joined == 0 else { throw Silent() }
        let mine = Wire.randomNonce()
        try put(["type": "hello", "proto": LinkIdentity.sightd.protocolName, "client_nonce": Wire.hex(mine)])
        let theirs = try #require((try next()["server_nonce"] as? String).flatMap(Wire.unhex))
        let made = Wire.Session(key: key, clientNonce: mine, serverNonce: theirs, identity: .sightd)
        try put(["type": "auth", "proof": Wire.hex(made.clientProof)])
        session = made
        #expect(try next()["type"] as? String == "authenticated")
    }

    func put(_ json: [String: Any]) throws {
        if session != nil { sent += 1 }
        let data = try Wire.encode(json: json, seq: sent, key: session?.clientToServer)
        #expect(data.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) } == data.count)
    }

    func next() throws -> [String: Any] {
        while true {
            if let frame = try decoder.next(key: session?.serverToClient, expectedSeq: received + 1) {
                if session != nil { received += 1 }
                return frame.json
            }
            var bytes = [UInt8](repeating: 0, count: 4096)
            let n = read(fd, &bytes, bytes.count)
            guard n > 0 else { throw Silent() }
            decoder.feed(Data(bytes[0..<n]))
        }
    }

    func leave() { close(fd) }
}

/// Offline, and it says its screen changes when it is told to.
private final class BusyScreen: CaptureSource, @unchecked Sendable {
    private let offline = OfflineSource()
    private var report: (@Sendable (SourceReport) -> Void)?
    func open(_ plan: CapturePlan, report: @escaping @Sendable (SourceReport) -> Void) {
        self.report = report
        offline.open(plan, report: report)
    }
    func changes(_ i: Int) {
        report?(.drew(ScreenDelta(.changed, WindowChange(epoch: 1, shownNs: 1, boxes: [box(Double(i) * 50, 0)]))))
    }
    func applications(_ told: @escaping @Sendable ([RunningApplication]?) -> Void) { offline.applications(told) }
    func start(_ scope: CaptureScope) { offline.start(scope) }
    func rate(_ framesPerSecond: Int, _ told: @escaping @Sendable (Bool) -> Void) { told(true) }
    func rescope(_ scope: CaptureScope) { offline.rescope(scope) }
    func quarantine() { offline.quarantine() }
    func seed(_ epoch: UInt64) { offline.seed(epoch) }
    func takeNow() {}
    func hide(_ set: HiddenSet) {}
    func stop() { offline.stop() }
}

@Suite(.serialized) struct DaemonTests {
    private func served(_ source: @escaping () -> CaptureSource = { OfflineSource() }, _ body: (DaemonOptions, SymmetricKey, SightDaemon) throws -> Void) throws {
        let dir = "/tmp/sd-\(getpid())-\(UInt32.random(in: 0...UInt32.max))"
        defer { try? FileManager.default.removeItem(atPath: dir) }
        let options = try DaemonOptions(arguments(dir)), key = try ChannelKey.loadOrCreate(at: options.key)
        let daemon = SightDaemon(options: options, key: key, source: source)
        try daemon.start()
        defer { daemon.stop() }
        try body(options, key, daemon)
    }

    private let open: [String: Any] = [
        "type": "open", "id": "m", "ring": "/none", "window": 0, "display": 0, "fps": 60, "skip_idle_frames": true,
        "list_timeout_ms": 300, "change_timeout_ms": 500, "events": NSNull(),
    ]
    private let start: [String: Any] = [
        "type": "start", "id": "m", "change": 1,
        "limits": ["seed_frame_timeout_ms": 3000, "post_filter_seed_delay_ms": 1],
        "scope": ["applications": ["a"], "except_windows": [Int]()] as [String: Any],
    ]

    @Test func aControllerIsToldTheStateThenEachChangeOfIt() throws {
        try served { options, key, _ in
            let client = try Client(options.socket.path, key)
            defer { client.leave() }
            #expect(try client.next()["type"] as? String == "ready")
            try client.put(open)
            try client.put(start)
            for state in ["EXT_READY", "STREAM_APPLYING", "STREAMING_SEEKING_SEED", "STREAMING_LIVE"] {
                #expect(try client.next()["state"] as? String == state)
            }
            try client.put(["type": "stop", "id": "m"])
            while try client.next()["type"] as? String != "stopped" {}
        }
    }

    /// Changes come faster than they are read: the daemon keeps little, and tells the rest once there is room.
    @Test func aReaderThatFellBehindIsToldWhatIsLeftAndThatSomeIsMissing() throws {
        let screen = BusyScreen()
        try served({ screen }) { options, key, _ in
            let client = try Client(options.socket.path, key)
            defer { client.leave() }
            try client.put(open.merging(["events": given]) { $1 })
            try client.put(start)
            while try client.next()["state"] as? String != "STREAMING_LIVE" {}
            for i in 0..<20_000 { screen.changes(i) }                         // far more than a socket holds, none read
            var newest: UInt64 = 0, missing = 0
            while newest < 20_000 {
                let said = try client.next()
                missing += (said["lagged"] as? [String: Any])?["dropped"] as? Int ?? 0
                let seqs = (said["events"] as? [[String: Any]] ?? []).compactMap { ($0["seq"] as? NSNumber)?.uint64Value }
                #expect(seqs.allSatisfy { $0 > newest })
                newest = max(newest, seqs.last ?? 0)
            }
            #expect(missing > 0 && missing < 20_000)
        }
    }

    @Test func aControllerThatLeavesTakesTheStreamWithIt() throws {
        try served { options, key, _ in
            let gone = try Client(options.socket.path, key)
            try gone.put(open)
            try gone.put(start)
            while try gone.next()["state"] as? String != "STREAMING_LIVE" {}
            gone.leave()
            let next = try Client(options.socket.path, key)
            defer { next.leave() }
            #expect(try next.next()["type"] as? String == "ready")
            try next.put(open)
            #expect(try next.next()["state"] as? String == "EXT_READY")     // its id is free again
        }
    }

    @Test func aSecondDaemonIsRefusedAndAnotherKeyIsToo() throws {
        try served { options, key, _ in
            let second = SightDaemon(options: options, key: key, source: { OfflineSource() })
            #expect(throws: ControlServerError.self) { try second.start() }
            #expect(throws: (any Error).self) { try Client(options.socket.path, SymmetricKey(size: .bits256)) }
        }
    }
}
