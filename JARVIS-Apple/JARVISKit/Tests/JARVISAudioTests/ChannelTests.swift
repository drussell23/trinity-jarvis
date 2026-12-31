//  Framing, authentication, configuration and the model store.

import CryptoKit
import Foundation
import JARVISKit
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite struct WireTests {
    let key = SymmetricKey(data: Data(0..<32))
    let cn = Data(repeating: 1, count: 32)
    let sn = Data(repeating: 2, count: 32)

    /// The same vector is asserted by tests/audio/test_mac_audio_link.py: the
    /// two implementations derive identical proofs and MACs.
    @Test func sharedVector() {
        let s = Wire.Session(key: key, clientNonce: cn, serverNonce: sn, identity: .audiod)
        #expect(Wire.hex(s.clientProof) == "bc4e5217af2f2f221bee589ab7bf7c48e0c53b49baf119dfd70b18b4937c8505")
        #expect(Wire.hex(s.serverProof) == "9abb548b207199ab476afda21f632ad1cbc316fd25a3e4e578b435ce45393315")
        let js = Data(#"{"text":"hi","type":"speak"}"#.utf8)
        let mac = Wire.hmac(s.clientToServer, [Data([1]), Data([0, 0, 0, 0, 0, 0, 0, 1]), Data([0, 0, 0, UInt8(js.count)]), js, Data([1, 2])])
        #expect(Wire.hex(mac) == "8d9dba08882122e6393770df0cd665791826e1404db7470a952387219690882c")
    }

    @Test func roundTripAndRejections() throws {
        let k = SymmetricKey(data: Data(repeating: 9, count: 32))
        let a = try Wire.encode(json: ["type": "speak", "text": "hello"], binary: Data([1, 2, 3]), seq: 1, key: k)
        let b = try Wire.encode(json: ["type": "stop"], seq: 2, key: k)
        var d = Wire.Decoder(maxFrameBytes: 1 << 20)
        d.feed(a.prefix(10))
        #expect(try d.next(key: k, expectedSeq: 1) == nil)         // partial: wait for more
        d.feed(a.dropFirst(10)); d.feed(b)
        let f1 = try #require(try d.next(key: k, expectedSeq: 1))
        #expect(f1.type == "speak" && f1.binary == Data([1, 2, 3]))
        #expect(try d.next(key: k, expectedSeq: 2)?.type == "stop")

        var replay = Wire.Decoder(maxFrameBytes: 1 << 20)
        replay.feed(a)
        #expect(throws: Wire.WireError.badSequence(expected: 2, got: 1)) { try replay.next(key: k, expectedSeq: 2) }

        var tampered = a; tampered[tampered.count - 1] ^= 0xff
        var t = Wire.Decoder(maxFrameBytes: 1 << 20); t.feed(tampered)
        #expect(throws: Wire.WireError.badMac) { try t.next(key: k, expectedSeq: 1) }

        let plain = try Wire.encode(json: ["type": "speak"], seq: 0, key: nil)
        var p = Wire.Decoder(maxFrameBytes: 1 << 20); p.feed(plain)
        #expect(throws: Wire.WireError.badFlags(0)) { try p.next(key: k, expectedSeq: 1) }

        var big = Wire.Decoder(maxFrameBytes: 64); big.feed(a)
        #expect(throws: Wire.WireError.tooLarge(a.count - 4)) { try big.next(key: k, expectedSeq: 1) }
    }

    @Test func keyFileIsHexOfAtLeast32Bytes() {
        #expect(Wire.loadKey(hex: " 0x" + String(repeating: "ab", count: 32) + "\n") != nil)
        #expect(Wire.loadKey(hex: String(repeating: "ab", count: 16)) == nil)
        #expect(Wire.loadKey(hex: "zz") == nil)
    }

    @Test func channelKeyIsCreatedOnceWithOwnerOnlyPermissions() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("s5k-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let url = dir.appendingPathComponent("channel.key")
        let k1 = try ChannelKey.loadOrCreate(at: url)
        let k2 = try ChannelKey.loadOrCreate(at: url)
        #expect(k1 == k2)
        let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
        #expect((attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600)
        let dattrs = try FileManager.default.attributesOfItem(atPath: dir.path)
        #expect((dattrs[.posixPermissions] as? NSNumber)?.intValue == 0o700)
    }
}
}

extension OneAtATime {
@Suite struct PresenceTests {
    @Test func socketPathRuleAndAStaleInodeIsNotADaemon() throws {
        #expect(AudioDaemonPresence.socketPath(environment: ["JARVIS_DATA_DIR": "/d"]) == "/d/audiod/audiod.sock")
        #expect(AudioDaemonPresence.socketPath(environment: ["JARVIS_AUDIOD_RUNTIME_DIR": "/r"]) == "/r/audiod.sock")
        let dir = URL(fileURLWithPath: "/tmp").appendingPathComponent("s5p-\(getpid())")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let path = dir.appendingPathComponent("audiod.sock").path
        #expect(!AudioDaemonPresence.isServing(path))                 // nothing there
        FileManager.default.createFile(atPath: path, contents: Data())  // a leftover inode
        #expect(!AudioDaemonPresence.isServing(path))
    }
}
}

extension OneAtATime {
@Suite struct ConfigTests {
    @Test func defaultsInvalidValuesAndOverrides() {
        let env = ["HOME": "/h", "JARVIS_AUDIOD_PREROLL_FLOOR_MS": "650", "JARVIS_AUDIOD_VAD_MIN_START": "1.7",
                   "JARVIS_BARGE_IN_ENABLED": "maybe", "JARVIS_AUDIOD_STT_CHUNK_MS": "320"]
        let c = AudioDaemonConfig.load(environment: env)
        #expect(c.preRollFloorMs == 650)
        #expect(c.vadMinStart == 0.5)                            // invalid → default…
        #expect(c.rejected.contains("JARVIS_AUDIOD_VAD_MIN_START=1.7"))   // …and named
        #expect(c.bargeInEnabled && c.rejected.contains("JARVIS_BARGE_IN_ENABLED=maybe"))
        #expect(c.sttChunkMs == 320)
        #expect(c.runtimeDirectory.path == StateFolders.folder(.data, environment: env).url.appendingPathComponent("audiod").path)
        let told = AudioDaemonConfig.load(environment: ["JARVIS_DATA_DIR": "/d"])
        #expect(told.runtimeDirectory.path == "/d/audiod" && told.modelsDirectory.path == "/d/models/audiod")
        let o = c.applying(overrides: ["JARVIS_AUDIOD_PREROLL_FLOOR_MS": "700", "JARVIS_AUDIOD_RUNTIME_DIR": "/elsewhere"], environment: env)
        #expect(o.preRollFloorMs == 700)
        #expect(o.runtimeDirectory.path == c.runtimeDirectory.path)  // boot paths never move at run time
    }

    @Test func aCeilingBelowTheFloorIsRaisedToIt() {
        let c = AudioDaemonConfig.load(environment: ["HOME": "/h", "JARVIS_AUDIOD_PREROLL_FLOOR_MS": "900",
                                                     "JARVIS_AUDIOD_PREROLL_MAX_MS": "600"])
        #expect(c.preRollCeilingMs == 900)
        #expect(!c.rejected.isEmpty)
    }
}
}

extension OneAtATime {
@Suite struct ModelLayoutTests {
    /// The repo's manifest (`scripts/voice/audio_models.json`), the one source
    /// of every model's on-disk layout.
    static func manifest() throws -> [ModelLock.Model] {
        let repo = URL(fileURLWithPath: #filePath).deletingLastPathComponent()   // JARVISAudioTests
            .deletingLastPathComponent().deletingLastPathComponent()              // JARVISKit
            .deletingLastPathComponent().deletingLastPathComponent()              // repo root
        let data = try Data(contentsOf: repo.appendingPathComponent("scripts/voice/audio_models.json"))
        struct Doc: Decodable { var models: [ModelLock.Model] }
        return try JSONDecoder().decode(Doc.self, from: data).models
    }

    /// Lay every manifest file out exactly where the setup script writes it
    /// (`<dest>/<dest_dir>/<file dest>`, as sparse files of the pinned size —
    /// no network, no weights), then open the store the way the daemon does:
    /// every path it loads must exist.
    @Test func whatTheDaemonOpensIsWhatTheSetupWrites() throws {
        let models = try Self.manifest()
        #expect(models.count >= 3)
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("s5L-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        for m in models {
            try ModelStore.checkLayout(m)
            for f in m.files {
                let p = dir.appendingPathComponent(m.destDir).appendingPathComponent(f.dest)
                try FileManager.default.createDirectory(at: p.deletingLastPathComponent(), withIntermediateDirectories: true)
                FileManager.default.createFile(atPath: p.path, contents: nil)
                let h = try FileHandle(forWritingTo: p)
                try h.truncate(atOffset: UInt64(f.size))
                try h.close()
            }
        }
        struct Lock: Encodable { var schema = "audiod_models.lock.1"; var models: [ModelLock.Model] }
        try JSONEncoder().encode(Lock(models: models)).write(to: dir.appendingPathComponent(ModelStore.lockName))
        let store = try ModelStore.open(dir)
        for role in ["vad", "turn", "stt"] {
            let (m, root) = try store.verified(role: role)
            for i in m.loads.indices {
                #expect(FileManager.default.fileExists(atPath: store.loadURL(m, root: root, index: i).path))
            }
        }
    }

    /// The bug this closes: Silero's files installed without their .mlmodelc
    /// directory. The store says LAYOUT, not "missing".
    @Test func anOldLayoutIsReportedAsALayoutMismatch() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("s5O-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let lock = """
        {"schema":"audiod_models.lock.1","models":[{"name":"silero_vad","role":"vad","repo":"r","revision":"x","dest_dir":"silero-vad","contract":{"model":"v.mlmodelc"},"files":[{"dest":"coremldata.bin","size":1}]}]}
        """
        try FileManager.default.createDirectory(at: dir.appendingPathComponent("silero-vad"), withIntermediateDirectories: true)
        try Data([0]).write(to: dir.appendingPathComponent("silero-vad/coremldata.bin"))
        try Data(lock.utf8).write(to: dir.appendingPathComponent(ModelStore.lockName))
        do {
            _ = try ModelStore.open(dir).verified(role: "vad")
            Issue.record("an old layout must not verify")
        } catch let e as ModelStoreError {
            guard case .layoutMismatch = e else { Issue.record("expected layoutMismatch, got \(e)"); return }
            #expect(e.description.contains("setup_audio_models.py"))
        }
    }
}
}

extension OneAtATime {
@Suite struct ModelStoreTests {
    func store(_ build: (URL) throws -> Void) throws -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("s5m-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try build(dir)
        return dir
    }

    func lock(_ dir: URL, size: Int) throws {
        let j = """
        {"schema":"audiod_models.lock.1","verified_at":"t","models":[{"name":"smart_turn_v3_2","role":"turn","repo":"r","revision":"abc","dest_dir":"smart-turn","loads":["m.onnx"],"contract":{"input_seconds":8,"sample_rate":16000},"files":[{"dest":"m.onnx","size":\(size),"sha256":"x"}]}]}
        """
        try Data(j.utf8).write(to: dir.appendingPathComponent(ModelStore.lockName))
    }

    @Test func failsFastAndNamesTheSetupCommand() throws {
        let empty = try store { _ in }
        defer { try? FileManager.default.removeItem(at: empty) }
        #expect(throws: ModelStoreError.noLock(empty)) { try ModelStore.open(empty) }
        #expect(ModelStoreError.noLock(empty).description.contains("setup_audio_models.py"))

        let partial = try store { d in
            try lock(d, size: 10)
            try FileManager.default.createDirectory(at: d.appendingPathComponent("smart-turn"), withIntermediateDirectories: true)
            try Data(count: 4).write(to: d.appendingPathComponent("smart-turn/m.onnx"))
        }
        defer { try? FileManager.default.removeItem(at: partial) }
        let s = try ModelStore.open(partial)
        #expect(throws: ModelStoreError.self) { try s.verified(role: "turn") }
        #expect(throws: ModelStoreError.missingModel("vad")) { try s.verified(role: "vad") }

        let good = try store { d in
            try lock(d, size: 4)
            try FileManager.default.createDirectory(at: d.appendingPathComponent("smart-turn"), withIntermediateDirectories: true)
            try Data(count: 4).write(to: d.appendingPathComponent("smart-turn/m.onnx"))
        }
        defer { try? FileManager.default.removeItem(at: good) }
        let (m, _) = try ModelStore.open(good).verified(role: "turn")
        #expect(m.contract["input_seconds"]?.double == 8)
    }
}
}
