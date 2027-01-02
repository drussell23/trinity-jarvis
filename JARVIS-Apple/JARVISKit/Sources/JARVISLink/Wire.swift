//  Wire.swift
//  JARVISLink
//
//  The framing and authentication of a daemon ↔ backend channel, shared by
//  every JARVIS daemon (`jarvis-audiod`, `jarvis-sightd`). The full
//  specification is `docs/architecture/MAC_AUDIO_DAEMON_PROTOCOL.md`; the
//  Python twin is `backend/audio/mac_audio_link.py`. Both are tested against
//  the same vectors.
//
//  FRAME
//  -----
//      u32  length of everything after this field (big-endian)
//      u8   version (1)
//      u8   flags   (0 = handshake, plaintext; 1 = authenticated)
//      u64  sequence (big-endian; 0 for handshake frames, then 1, 2, 3… per direction)
//      32B  HMAC-SHA256(direction key, flags ‖ seq ‖ u32 json length ‖ json ‖ binary)
//      u32  json length
//      json UTF-8 object with a "type"
//      …    binary payload (PCM), may be empty
//
//  Every authenticated frame carries the next sequence number for its
//  direction and a MAC under that direction's key, so a frame cannot be
//  injected, replayed, reordered or reflected back at its sender.
//
//  WHY NOT THE HUD's 8742 SOCKET
//  -----------------------------
//  That socket is loopback TCP with no authentication (any local process can
//  speak on it), newline-delimited JSON (audio would travel base64-inflated in
//  2 MB lines), one dispatch thread per event (no ordering for a word-precise
//  stop), and it dispatches into `main.py`'s HUD handler, which this step may
//  not change. The daemon needs ordered, authenticated, binary-capable,
//  bidirectional framing; this is the smallest thing that is all four. The
//  KEY and its hex form are JARVISKit's (`DeviceAuth.decodeHexSecret`).

import CryptoKit
import Foundation
import JARVISKit

/// Which daemon a channel belongs to. Its protocol name is part of every proof
/// and direction key, so one daemon's session can never open another's.
public struct LinkIdentity: Sendable, Equatable {
    public let program: String
    public let protocolName: String

    public init(program: String, version: Int) {
        self.program = program
        protocolName = "\(program)/\(version)"
    }
}

public enum Wire {
    public static let version: UInt8 = 1
    public static let headerBytes = 4 + 1 + 1 + 8 + 32 + 4

    public enum Flags: UInt8 { case handshake = 0, authenticated = 1 }

    public struct Frame: Equatable, @unchecked Sendable {
        public var flags: Flags
        public var seq: UInt64
        public var json: [String: Any] { (try? JSONSerialization.jsonObject(with: jsonData)) as? [String: Any] ?? [:] }
        public var jsonData: Data
        public var binary: Data
        public var type: String { json["type"] as? String ?? "" }

        public init(flags: Flags, seq: UInt64, jsonData: Data, binary: Data = Data()) {
            self.flags = flags; self.seq = seq; self.jsonData = jsonData; self.binary = binary
        }

        public static func == (a: Frame, b: Frame) -> Bool {
            a.flags == b.flags && a.seq == b.seq && a.jsonData == b.jsonData && a.binary == b.binary
        }
    }

    public enum WireError: Error, Equatable {
        case tooLarge(Int)
        case badVersion(UInt8)
        case badFlags(UInt8)
        case badMac
        case badSequence(expected: UInt64, got: UInt64)
        case malformed(String)
    }

    // MARK: keys

    public static func hmac(_ key: SymmetricKey, _ parts: [Data]) -> Data {
        var h = HMAC<SHA256>(key: key)
        for p in parts { h.update(data: p) }
        return Data(h.finalize())
    }

    static func label(_ s: String) -> Data { Data(s.utf8) }

    /// Proofs and per-direction session keys from the channel key and both nonces.
    public struct Session: Sendable {
        public let clientToServer: SymmetricKey
        public let serverToClient: SymmetricKey
        public let clientProof: Data
        public let serverProof: Data

        public init(key: SymmetricKey, clientNonce: Data, serverNonce: Data, identity: LinkIdentity) {
            func d(_ role: String) -> Data {
                Wire.hmac(key, [Wire.label("\(identity.protocolName)|\(role)|"), clientNonce, Wire.label("|"), serverNonce])
            }
            clientProof = d("client")
            serverProof = d("server")
            clientToServer = SymmetricKey(data: d("c2s"))
            serverToClient = SymmetricKey(data: d("s2c"))
        }
    }

    /// The channel key from its hex file, parsed by JARVISKit's own decoder.
    public static func loadKey(hex: String) -> SymmetricKey? {
        guard let bytes = DeviceAuth.decodeHexSecret(hex), bytes.count >= 32 else { return nil }
        return SymmetricKey(data: Data(bytes))
    }

    // MARK: encode / decode

    private static func be<T: FixedWidthInteger>(_ v: T) -> Data { withUnsafeBytes(of: v.bigEndian) { Data($0) } }

    private static func macInput(flags: UInt8, seq: UInt64, json: Data, binary: Data) -> [Data] {
        [Data([flags]), be(seq), be(UInt32(json.count)), json, binary]
    }

    public static func encode(json: [String: Any], binary: Data = Data(), seq: UInt64, key: SymmetricKey?) throws -> Data {
        let j = try JSONSerialization.data(withJSONObject: json, options: [.sortedKeys])
        let flags: UInt8 = key == nil ? Flags.handshake.rawValue : Flags.authenticated.rawValue
        let mac = key.map { hmac($0, macInput(flags: flags, seq: seq, json: j, binary: binary)) } ?? Data(count: 32)
        var out = Data()
        let body = 1 + 1 + 8 + 32 + 4 + j.count + binary.count
        out.append(be(UInt32(body)))
        out.append(version)
        out.append(flags)
        out.append(be(seq))
        out.append(mac)
        out.append(be(UInt32(j.count)))
        out.append(j)
        out.append(binary)
        return out
    }

    /// Incremental decoder over a byte stream; verifies MAC and sequence.
    public struct Decoder {
        public var maxFrameBytes: Int
        private var buffer = Data()
        public init(maxFrameBytes: Int) { self.maxFrameBytes = maxFrameBytes }

        public mutating func feed(_ d: Data) { buffer.append(d) }

        /// The next complete frame, or nil when more bytes are needed.
        /// `key` nil = handshake phase (plaintext only); else the frame must be
        /// authenticated, carry `expectedSeq`, and verify.
        public mutating func next(key: SymmetricKey?, expectedSeq: UInt64) throws -> Frame? {
            guard buffer.count >= 4 else { return nil }
            let b = [UInt8](buffer.prefix(4))
            let len = Int(UInt32(b[0]) << 24 | UInt32(b[1]) << 16 | UInt32(b[2]) << 8 | UInt32(b[3]))
            guard len <= maxFrameBytes else { throw WireError.tooLarge(len) }
            guard len >= 1 + 1 + 8 + 32 + 4 else { throw WireError.malformed("short frame") }
            guard buffer.count >= 4 + len else { return nil }
            let body = [UInt8](buffer.subdata(in: buffer.startIndex + 4 ..< buffer.startIndex + 4 + len))
            buffer.removeFirst(4 + len)
            guard body[0] == Wire.version else { throw WireError.badVersion(body[0]) }
            guard let flags = Flags(rawValue: body[1]) else { throw WireError.badFlags(body[1]) }
            var seq: UInt64 = 0
            for i in 0..<8 { seq = seq << 8 | UInt64(body[2 + i]) }
            let mac = Data(body[10..<42])
            let jl = Int(UInt32(body[42]) << 24 | UInt32(body[43]) << 16 | UInt32(body[44]) << 8 | UInt32(body[45]))
            guard 46 + jl <= body.count else { throw WireError.malformed("json length") }
            let json = Data(body[46..<(46 + jl)])
            let bin = Data(body[(46 + jl)...])
            if let key {
                guard flags == .authenticated else { throw WireError.badFlags(body[1]) }
                let want = Wire.hmac(key, Wire.macInput(flags: body[1], seq: seq, json: json, binary: bin))
                guard constantTimeEqual(want, mac) else { throw WireError.badMac }
                guard seq == expectedSeq else { throw WireError.badSequence(expected: expectedSeq, got: seq) }
            } else {
                guard flags == .handshake else { throw WireError.badFlags(body[1]) }
            }
            return Frame(flags: flags, seq: seq, jsonData: json, binary: bin)
        }
    }

    public static func constantTimeEqual(_ a: Data, _ b: Data) -> Bool {
        guard a.count == b.count else { return false }
        var d: UInt8 = 0
        for (x, y) in zip(a, b) { d |= x ^ y }
        return d == 0
    }

    public static func randomNonce() -> Data {
        var g = SystemRandomNumberGenerator()
        return Data((0..<32).map { _ in UInt8.random(in: 0...255, using: &g) })
    }

    public static func hex(_ d: Data) -> String { d.map { String(format: "%02x", $0) }.joined() }
    public static func unhex(_ s: String) -> Data? { DeviceAuth.decodeHexSecret(s).map { Data($0) } }
}
