import Foundation
import Testing
@testable import JARVISKit

@Test(arguments: ["http://localhost:8010", "http://127.0.0.1:8010", "http://127.4.5.6", "http://[::1]:8010", "http://LOCALHOST"])
func aBackendOnThisMachineIsLoopback(_ address: String) throws {
    let url = try #require(URL(string: address))
    #expect(DeviceAuth.isLoopback(url))
    #expect(DeviceAuth.localSecret(for: url, deviceId: "mac-local") == DeviceAuth.derivedLocalSecret(forDeviceId: "mac-local"))
}

@Test(arguments: ["https://jarvis.example.com", "http://192.168.1.20:8010", "http://127.0.0.1.example.com",
                  "http://128.0.0.1", "http://localhost.example.com", "file:///tmp/x"])
func anyOtherBackendGetsNoLocalSecretAndMustBePaired(_ address: String) throws {
    let url = try #require(URL(string: address))
    #expect(!DeviceAuth.isLoopback(url))
    #expect(DeviceAuth.localSecret(for: url, deviceId: "mac-local") == nil)
}

@Test func anInMemoryStoreAnswersOnlyWhatItHolds() {
    let store = InMemoryCredentialStore([.deviceId: "mac-test", .deviceSecret: String(repeating: "a", count: 64)])
    #expect(store.load(.deviceId) == "mac-test")
    #expect(store.load(.vercelURL) == nil)
    #expect(InMemoryCredentialStore().load(.deviceSecret) == nil)
}

@Test func theCredentialAccountsAreTheOnesThePythonBrainstemReads() {
    #expect(DeviceCredentialKey.allCases.map(\.rawValue) == ["device_id", "device_secret", "vercel_url"])
}

@Test func aBundleThatNamesNoServiceReadsAndWritesNothing() {
    // The test runner's bundle has no JARVISKeychainService: fail closed, and touch no Keychain item.
    #expect(KeychainStore.service == nil)
    #expect(KeychainStore.load(key: .deviceSecret) == nil)
    #expect(KeychainStore.save(key: .deviceSecret, value: "00") == false)
    #expect(KeychainStore.shared.load(.deviceId) == nil)
}
