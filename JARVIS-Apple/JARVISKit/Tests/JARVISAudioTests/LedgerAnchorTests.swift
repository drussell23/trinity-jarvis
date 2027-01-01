//  LedgerAnchorTests.swift
//  The voiceprint ledger's head, signed and kept outside the ledger: the two
//  phases of an append, the refusals that make truncation and replay
//  detectable, and signature verification. Software key + file vault: no
//  Secure Enclave, no Keychain.

import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite struct LedgerAnchorTests {
    func anchor(_ url: URL? = nil) -> (LedgerAnchor, URL) {
        let u = url ?? FileManager.default.temporaryDirectory.appendingPathComponent("anchor-\(UUID().uuidString).json")
        return (LedgerAnchor(vault: FileVault(url: u), signer: SoftwareSigner(), clock: { 1_800_000_000 }), u)
    }

    @Test func anUnanchoredLedgerReadsAsNone() throws {
        let (a, _) = anchor()
        #expect(try a.read(ledger: "L") == nil)
    }

    @Test func intendThenConfirmAdvancesTheHeadOneRecordAtATime() throws {
        let (a, _) = anchor()
        let s1 = try a.intend(ledger: "L", seq: 1, hash: "h1")
        #expect(s1.head == AnchorHead(seq: 1, hash: "h1") && s1.prev == nil && !s1.confirmed)
        #expect(try a.intend(ledger: "L", seq: 1, hash: "h1") == s1)          // repeated intent: idempotent
        let c1 = try a.confirm(ledger: "L", seq: 1, hash: "h1")
        #expect(c1.confirmed && c1.generation == s1.generation + 1)
        let s2 = try a.intend(ledger: "L", seq: 2, hash: "h2")
        #expect(s2.prev == AnchorHead(seq: 1, hash: "h1") && !s2.confirmed)
        try a.confirm(ledger: "L", seq: 2, hash: "h2")
        let r = try #require(try a.read(ledger: "L"))
        #expect(r.head.seq == 2 && r.confirmed && r.generation == 4)
    }

    @Test func aFirstAppendIsRecordOneAndAnythingElseNeedsTheOperator() throws {
        let (a, _) = anchor()
        #expect(throws: AnchorError.self) { try a.intend(ledger: "L", seq: 7, hash: "h7") }
        let adopted = try a.adopt(ledger: "L", seq: 7, hash: "h7")
        #expect(adopted.confirmed && adopted.prev == nil)
        try a.intend(ledger: "L", seq: 8, hash: "h8")
    }

    @Test func theHeadNeverSkipsOrMovesBackwardsOnAnAppend() throws {
        let (a, _) = anchor()
        try a.intend(ledger: "L", seq: 1, hash: "h1")
        try a.confirm(ledger: "L", seq: 1, hash: "h1")
        #expect(throws: AnchorError.self) { try a.intend(ledger: "L", seq: 3, hash: "h3") }   // a gap
        #expect(throws: AnchorError.self) { try a.intend(ledger: "L", seq: 1, hash: "other") } // confirmed: no rewrite
        #expect(throws: AnchorError.self) { try a.confirm(ledger: "L", seq: 2, hash: "h2") }   // nothing intended
    }

    @Test func anInterruptedIntentIsReplacedByTheWriterHoldingTheLock() throws {
        // Crash after intend, before the record was written: the next writer
        // finds the ledger at prev and writes a different record at that seq.
        let (a, _) = anchor()
        try a.intend(ledger: "L", seq: 1, hash: "h1")
        try a.confirm(ledger: "L", seq: 1, hash: "h1")
        try a.intend(ledger: "L", seq: 2, hash: "never-written")
        let again = try a.intend(ledger: "L", seq: 2, hash: "h2")
        #expect(again.head == AnchorHead(seq: 2, hash: "h2") && again.prev == AnchorHead(seq: 1, hash: "h1"))
        #expect(throws: AnchorError.self) { try a.confirm(ledger: "L", seq: 2, hash: "never-written") }
    }

    @Test func aTamperedStateFailsVerification() throws {
        let (a, url) = anchor()
        try a.intend(ledger: "L", seq: 1, hash: "h1")
        try a.confirm(ledger: "L", seq: 1, hash: "h1")
        // Edit the stored head (as a truncation would need to): the signature no longer covers it.
        var m = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as! [String: Any]
        var item = m["L"] as! [String: Any]
        var state = item["state"] as! [String: Any]
        var head = state["head"] as! [String: Any]
        head["seq"] = 0
        state["head"] = head
        item["state"] = state
        m["L"] = item
        try JSONSerialization.data(withJSONObject: m).write(to: url)
        #expect(throws: AnchorError.invalidSignature) { try a.read(ledger: "L") }
        #expect(throws: AnchorError.invalidSignature) { try a.intend(ledger: "L", seq: 2, hash: "h2") }
    }

    @Test func aStateSignedByAnotherKeyIsForeign() throws {
        let (a, url) = anchor()
        try a.intend(ledger: "L", seq: 1, hash: "h1")
        // Swap in a different key blob: the state's public key is no longer this key's.
        var m = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as! [String: Any]
        var item = m["L"] as! [String: Any]
        item["key"] = try SoftwareSigner().newKey().base64EncodedString()
        m["L"] = item
        try JSONSerialization.data(withJSONObject: m).write(to: url)
        #expect(throws: AnchorError.foreignKey) { try a.read(ledger: "L") }
    }

    @Test func ledgersAreAnchoredIndependently() throws {
        let (a, _) = anchor()
        try a.intend(ledger: "A", seq: 1, hash: "a1")
        #expect(try a.read(ledger: "B") == nil)
        try a.intend(ledger: "B", seq: 1, hash: "b1")
        #expect(try a.read(ledger: "A")?.head.hash == "a1")
    }

    @Test func theSignatureCoversEveryField() throws {
        let (a, _) = anchor()
        let s = try a.intend(ledger: "L", seq: 1, hash: "h1")
        let signer = SoftwareSigner()
        let sig = try #require(Data(base64Encoded: s.signature))
        let pk = try #require(Data(base64Encoded: s.publicKey))
        #expect(signer.verify(sig, of: s.signedBytes, publicKey: pk))
        for mutate in [{ (x: inout AnchorState) in x.confirmed.toggle() }, { $0.generation += 1 },
                       { $0.prev = AnchorHead(seq: 0, hash: "x") }, { $0.ledger = "M" }, { $0.at += 1 }] {
            var t = s
            mutate(&t)
            #expect(!signer.verify(sig, of: t.signedBytes, publicKey: pk))
        }
    }
}
}
