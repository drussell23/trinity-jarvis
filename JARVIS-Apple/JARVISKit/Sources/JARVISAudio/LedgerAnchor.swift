//  LedgerAnchor.swift
//  JARVISAudio
//
//  The voiceprint ledger's head, anchored outside the ledger file.
//
//  WHY
//  ---
//  The ledger (backend/voice_unlock/voiceprint_ledger.py) is hash-chained:
//  each record carries the SHA-256 of the one before it. That catches an edit
//  in the middle and nothing at the END: deleting the last record (a
//  rollback, the newest evidence) leaves a perfectly valid shorter chain, and
//  rewriting the whole file leaves a valid different one. Detecting that
//  needs a record of the head that the file's writer cannot forge. So the
//  head is signed by a P-256 key generated INSIDE the Secure Enclave (the key
//  never leaves it; only an encrypted blob that this Mac's enclave alone can
//  use is stored) and kept in the macOS Keychain, whose item only this binary
//  reads without the operator being asked.
//
//  TWO PHASES PER APPEND
//  ---------------------
//  Signing after the write leaves a moment where the record exists unsigned;
//  signing before it makes a crash mid-append look exactly like an attacker
//  deleting the last record. So each append is:
//
//      intend(seq, hash)   head := (seq, hash), prev := old head, confirmed := false
//      <the writer appends and fsyncs the record>
//      confirm(seq, hash)  confirmed := true
//
//  and a reader judges (`AnchorVerdict`): the ledger ends at the head ->
//  anchored (the record was signed before it existed); it ends at `prev` while
//  unconfirmed -> the write was interrupted (anchored at prev); it ends at
//  `prev` while confirmed, or anywhere short -> TRUNCATED; the record at the
//  head's sequence has another hash -> REWRITTEN; records past the head were
//  never signed -> they are not used. The verdict is the backend's to apply;
//  this file only keeps and signs the head.
//
//  WHAT IT DOES NOT DO
//  -------------------
//  Malware running as the operator that the operator lets into the Keychain
//  item (the prompt shown when another program asks) can do what this binary
//  does. Each rebuild of an ad-hoc-signed binary changes its code signature,
//  so macOS asks the operator once to let the new build use the item.

import CryptoKit
import Foundation
import Security

/// One signed statement about a ledger's head.
public struct AnchorHead: Codable, Equatable, Sendable {
    public var seq: Int
    public var hash: String
    public init(seq: Int, hash: String) { self.seq = seq; self.hash = hash }
}

/// What is kept per ledger.
public struct AnchorState: Codable, Equatable, Sendable {
    public static let schema = "voiceprint_anchor.1"
    public var schema: String = AnchorState.schema
    public var ledger: String
    public var head: AnchorHead
    /// The head before the current one (nil for the first record).
    public var prev: AnchorHead?
    /// The writer reported the head's record written.
    public var confirmed: Bool
    /// Monotonic count of signed changes: a replayed older state is detectable.
    public var generation: Int
    public var at: Double
    public var signature: String = ""
    public var publicKey: String = ""

    enum CodingKeys: String, CodingKey {
        case schema, ledger, head, prev, confirmed, generation, at, signature
        case publicKey = "public_key"
    }

    /// The bytes the signature covers: every field but the signature itself.
    public var signedBytes: Data {
        var parts = [schema, ledger, String(head.seq), head.hash]
        parts.append(prev.map { "\($0.seq):\($0.hash)" } ?? "-")
        parts += [confirmed ? "1" : "0", String(generation), String(format: "%.6f", at), publicKey]
        return Data(parts.joined(separator: "\n").utf8)
    }
}

public enum AnchorError: Error, CustomStringConvertible, Equatable {
    case unavailable(String)
    case invalidSignature
    case foreignKey
    case regression(String)
    case corrupt(String)

    public var description: String {
        switch self {
        case .unavailable(let why): return "anchor unavailable: \(why)"
        case .invalidSignature: return "the anchored head's signature does not verify"
        case .foreignKey: return "the anchor was signed by a key this Mac's Secure Enclave does not hold"
        case .regression(let why): return "refused: \(why)"
        case .corrupt(let why): return "the anchor record is unreadable: \(why)"
        }
    }
}

/// Signs and verifies with a key the caller cannot read.
public protocol AnchorSigner: Sendable {
    /// A new key, as the opaque blob to keep (an enclave blob, or a software key in tests).
    func newKey() throws -> Data
    func publicKey(_ blob: Data) throws -> Data
    func sign(_ data: Data, with blob: Data) throws -> Data
    func verify(_ signature: Data, of data: Data, publicKey: Data) -> Bool
}

/// The Secure Enclave: the private key never exists outside it.
public struct SecureEnclaveSigner: AnchorSigner {
    public init() {}
    public func newKey() throws -> Data {
        guard SecureEnclave.isAvailable else { throw AnchorError.unavailable("this Mac has no Secure Enclave") }
        return try SecureEnclave.P256.Signing.PrivateKey().dataRepresentation
    }
    public func publicKey(_ blob: Data) throws -> Data {
        do { return try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: blob).publicKey.rawRepresentation }
        catch { throw AnchorError.foreignKey }
    }
    public func sign(_ data: Data, with blob: Data) throws -> Data {
        let key: SecureEnclave.P256.Signing.PrivateKey
        do { key = try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: blob) } catch { throw AnchorError.foreignKey }
        return try key.signature(for: data).derRepresentation
    }
    public func verify(_ signature: Data, of data: Data, publicKey: Data) -> Bool {
        guard let pk = try? P256.Signing.PublicKey(rawRepresentation: publicKey),
              let sig = try? P256.Signing.ECDSASignature(derRepresentation: signature) else { return false }
        return pk.isValidSignature(sig, for: data)
    }
}

/// The same algorithm in software, for tests (no enclave, no Keychain).
public struct SoftwareSigner: AnchorSigner {
    public init() {}
    public func newKey() throws -> Data { P256.Signing.PrivateKey().rawRepresentation }
    public func publicKey(_ blob: Data) throws -> Data {
        do { return try P256.Signing.PrivateKey(rawRepresentation: blob).publicKey.rawRepresentation }
        catch { throw AnchorError.foreignKey }
    }
    public func sign(_ data: Data, with blob: Data) throws -> Data {
        try P256.Signing.PrivateKey(rawRepresentation: blob).signature(for: data).derRepresentation
    }
    public func verify(_ signature: Data, of data: Data, publicKey: Data) -> Bool {
        SecureEnclaveSigner().verify(signature, of: data, publicKey: publicKey)
    }
}

/// Where the key blob and the signed state are kept, per ledger.
public protocol AnchorVault: Sendable {
    func load(ledger: String) throws -> (key: Data, state: AnchorState?)?
    func save(ledger: String, key: Data, state: AnchorState) throws
}

/// The login Keychain: one generic-password item per ledger, created by this
/// binary (so its access list names this binary).
public struct KeychainVault: AnchorVault {
    public static let service = "com.jarvis.voiceprint-anchor"
    public init() {}

    private struct Item: Codable { var key: String; var state: AnchorState? }

    private func query(_ ledger: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: Self.service,
         kSecAttrAccount as String: ledger]
    }

    public func load(ledger: String) throws -> (key: Data, state: AnchorState?)? {
        var q = query(ledger)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        let st = SecItemCopyMatching(q as CFDictionary, &out)
        if st == errSecItemNotFound { return nil }
        guard st == errSecSuccess, let data = out as? Data else {
            throw AnchorError.unavailable("Keychain read failed (OSStatus \(st))")
        }
        guard let item = try? JSONDecoder().decode(Item.self, from: data), let key = Data(base64Encoded: item.key) else {
            throw AnchorError.corrupt("the Keychain item is not an anchor")
        }
        return (key, item.state)
    }

    public func save(ledger: String, key: Data, state: AnchorState) throws {
        let data = try JSONEncoder().encode(Item(key: key.base64EncodedString(), state: state))
        let st = SecItemUpdate(query(ledger) as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if st == errSecItemNotFound {
            var add = query(ledger)
            add[kSecValueData as String] = data
            add[kSecAttrLabel as String] = "JARVIS voiceprint ledger anchor"
            let a = SecItemAdd(add as CFDictionary, nil)
            guard a == errSecSuccess else { throw AnchorError.unavailable("Keychain write failed (OSStatus \(a))") }
        } else if st != errSecSuccess {
            throw AnchorError.unavailable("Keychain update failed (OSStatus \(st))")
        }
    }
}

/// A JSON file (tests; never the default).
public final class FileVault: AnchorVault, @unchecked Sendable {
    private let url: URL
    private let lock = NSLock()
    public init(url: URL) { self.url = url }

    private struct Item: Codable { var key: String; var state: AnchorState? }

    private func all() throws -> [String: Item] {
        guard let d = try? Data(contentsOf: url) else { return [:] }
        guard let m = try? JSONDecoder().decode([String: Item].self, from: d) else { throw AnchorError.corrupt(url.path) }
        return m
    }

    public func load(ledger: String) throws -> (key: Data, state: AnchorState?)? {
        lock.lock(); defer { lock.unlock() }
        guard let it = try all()[ledger], let key = Data(base64Encoded: it.key) else { return nil }
        return (key, it.state)
    }

    public func save(ledger: String, key: Data, state: AnchorState) throws {
        lock.lock(); defer { lock.unlock() }
        var m = try all()
        m[ledger] = Item(key: key.base64EncodedString(), state: state)
        try JSONEncoder().encode(m).write(to: url, options: .atomic)
    }
}

/// The operations, over a vault and a signer.
public struct LedgerAnchor: Sendable {
    public let vault: AnchorVault
    public let signer: AnchorSigner
    public let clock: @Sendable () -> Double

    public init(vault: AnchorVault, signer: AnchorSigner, clock: @escaping @Sendable () -> Double = { Date().timeIntervalSince1970 }) {
        self.vault = vault; self.signer = signer; self.clock = clock
    }

    /// The anchored state of *ledger*, its signature verified against the key
    /// this enclave holds. nil: never anchored.
    public func read(ledger: String) throws -> AnchorState? {
        guard let (key, state) = try vault.load(ledger: ledger) else { return nil }
        guard let s = state else { return nil }
        try verify(s, key: key)
        return s
    }

    private func verify(_ s: AnchorState, key: Data) throws {
        guard s.schema == AnchorState.schema else { throw AnchorError.corrupt("schema \(s.schema)") }
        let pk = try signer.publicKey(key)
        guard pk.base64EncodedString() == s.publicKey else { throw AnchorError.foreignKey }
        guard let sig = Data(base64Encoded: s.signature), signer.verify(sig, of: s.signedBytes, publicKey: pk) else {
            throw AnchorError.invalidSignature
        }
    }

    /// Phase one: the writer is about to append record (seq, hash).
    /// Refused unless it is exactly the next record after the current head.
    @discardableResult
    public func intend(ledger: String, seq: Int, hash: String) throws -> AnchorState {
        let (key, current) = try loadOrCreate(ledger: ledger)
        let next = AnchorHead(seq: seq, hash: hash)
        if let c = current {
            if c.head == next { return c }                                  // repeated intent: idempotent
            // The current head must be on disk before the next is intended:
            // a confirmed head, or an unconfirmed one superseded by the
            // writer that holds the ledger lock (it found the head written).
            guard seq == c.head.seq + 1 || (!c.confirmed && seq == c.head.seq) else {
                throw AnchorError.regression("record \(seq) does not follow the anchored head \(c.head.seq)")
            }
            let prev = seq == c.head.seq + 1 ? c.head : c.prev
            return try store(ledger: ledger, key: key, head: next, prev: prev, confirmed: false, after: c)
        }
        guard seq == 1 else {
            throw AnchorError.regression("an unanchored ledger is adopted by the operator (`anchor adopt`), not by an append")
        }
        return try store(ledger: ledger, key: key, head: next, prev: nil, confirmed: false, after: nil)
    }

    /// Phase two: the record the head names is written.
    @discardableResult
    public func confirm(ledger: String, seq: Int, hash: String) throws -> AnchorState {
        guard let (key, cur) = try vault.load(ledger: ledger), let c = cur else {
            throw AnchorError.regression("nothing was intended for \(ledger)")
        }
        try verify(c, key: key)
        guard c.head == AnchorHead(seq: seq, hash: hash) else {
            throw AnchorError.regression("record \(seq) is not the intended head \(c.head.seq)")
        }
        if c.confirmed { return c }
        return try store(ledger: ledger, key: key, head: c.head, prev: c.prev, confirmed: true, after: c)
    }

    /// The operator adopts (seq, hash) as the head: a ledger that predates
    /// anchoring, or one whose verdict they reviewed. The only operation that
    /// may move the head backwards.
    @discardableResult
    public func adopt(ledger: String, seq: Int, hash: String) throws -> AnchorState {
        let (key, current) = try loadOrCreate(ledger: ledger)
        return try store(ledger: ledger, key: key, head: AnchorHead(seq: seq, hash: hash), prev: nil,
                         confirmed: true, after: current)
    }

    private func loadOrCreate(ledger: String) throws -> (Data, AnchorState?) {
        if let (key, state) = try vault.load(ledger: ledger) {
            if let s = state { try verify(s, key: key) }
            return (key, state)
        }
        return (try signer.newKey(), nil)
    }

    private func store(ledger: String, key: Data, head: AnchorHead, prev: AnchorHead?, confirmed: Bool,
                       after: AnchorState?) throws -> AnchorState {
        var s = AnchorState(ledger: ledger, head: head, prev: prev, confirmed: confirmed,
                            generation: (after?.generation ?? 0) + 1, at: clock())
        s.publicKey = try signer.publicKey(key).base64EncodedString()
        s.signature = try signer.sign(s.signedBytes, with: key).base64EncodedString()
        try vault.save(ledger: ledger, key: key, state: s)
        return s
    }
}
