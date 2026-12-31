//  Two daemons on one channel design must not be mistaken for each other.

import CryptoKit
import Foundation
import JARVISLink
import Testing

@Suite struct IdentityTests {
    @Test func oneDaemonsSessionNeverOpensAnothers() {
        let key = SymmetricKey(data: Data(0..<32)), one = Data(repeating: 1, count: 32), two = Data(repeating: 2, count: 32)
        func session(_ program: String) -> Wire.Session {
            Wire.Session(key: key, clientNonce: one, serverNonce: two, identity: LinkIdentity(program: program, version: 1))
        }
        let a = session("jarvis-one"), b = session("jarvis-two")
        #expect(a.clientProof != b.clientProof && a.serverProof != b.serverProof)
        #expect(a.clientToServer != b.clientToServer && a.serverToClient != b.serverToClient)
        #expect(LinkIdentity(program: "jarvis-one", version: 2).protocolName == "jarvis-one/2")
    }
}
