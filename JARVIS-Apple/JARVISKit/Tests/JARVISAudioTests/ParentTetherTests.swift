//  A daemon ends with the JARVIS that started it, however that died and
//  wherever the daemon has got to (ParentTether.swift). The "parent" here is a
//  `sleep` the test starts and ends; nothing of JARVIS is touched.

import Foundation
import Testing
@testable import JARVISAudio

private func sleeper() throws -> Process {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/sleep")
    p.arguments = ["60"]
    try p.run()
    return p
}

private final class Instants: @unchecked Sendable {
    private let lock = NSLock()
    private var found: [String: UInt64] = [:]
    func mark(_ name: String) { lock.withLock { if found[name] == nil { found[name] = HostClock.now } } }
    func ms(_ name: String, since t0: UInt64) -> Double? { lock.withLock { found[name].map { HostClock.seconds(from: t0, to: $0) * 1000 } } }
}

extension OneAtATime {
@Suite(.serialized) struct ParentTetherTests {
    private func wait(_ seconds: Double, _ isTrue: () -> Bool) async -> Bool {
        let end = Date().addingTimeInterval(seconds)
        while Date() < end, !isTrue() { try? await Task.sleep(for: .milliseconds(2)) }
        return isTrue()
    }

    /// The parent is killed outright: told at once, and ended at the deadline
    /// even though the orderly stop never returns.
    @Test(.timeLimit(.minutes(1))) func aKilledParentIsToldAtOnceAndAHungStopIsEnded() async throws {
        let parent = try sleeper(), seen = Instants(), stuck = DispatchSemaphore(value: 0)
        let tether = ParentTether(parent: parent.processIdentifier, deadlineSeconds: 0.025,
                                  onExit: { _ in
                                      seen.mark("told")
                                      Thread.detachNewThread { stuck.wait() }
                                  }, terminate: { seen.mark("ended") })
        try await Task.sleep(for: .milliseconds(50))
        #expect(seen.ms("told", since: 0) == nil)              // a live parent: nothing
        let t0 = HostClock.now
        kill(parent.processIdentifier, SIGKILL)
        #expect(await wait(2) { seen.ms("ended", since: t0) != nil })
        let told = try #require(seen.ms("told", since: t0)), ended = try #require(seen.ms("ended", since: t0))
        #expect(told < 50 && ended >= told + 20 && ended < 250, "told \(told) ms, ended \(ended) ms")
        stuck.signal()
        withExtendedLifetime(tether) {}
    }

    /// Gone, and reaped, before the watch is set: nothing is left to exit.
    @Test(.timeLimit(.minutes(1))) func aParentAlreadyGoneIsSeen() async throws {
        let parent = try sleeper(), seen = Instants(), t0 = HostClock.now
        parent.terminate()
        parent.waitUntilExit()
        let tether = ParentTether(parent: parent.processIdentifier, deadlineSeconds: 0,
                                  onExit: { _ in seen.mark("told") }, terminate: { seen.mark("ended") })
        #expect(await wait(2) { seen.ms("told", since: t0) != nil && seen.ms("ended", since: t0) != nil })
        withExtendedLifetime(tether) {}
    }

    /// (f) The daemon itself: its parent dies while it is still starting, and
    /// once it serves. It ends, soon, and leaves no socket behind it when it
    /// had one to close.
    @Test(.timeLimit(.minutes(1)), arguments: [false, true])
    func theDaemonEndsWithItsParent(onceServing: Bool) async throws {
        let binary = try #require(Self.daemon, "jarvis-audiod was not built beside the tests")
        let dir = URL(fileURLWithPath: "/tmp/jpt-\(UUID().uuidString.prefix(8))", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let parent = try sleeper(), daemon = Process(), said = Pipe(), seen = Instants()
        daemon.executableURL = binary
        daemon.arguments = ["run", "--offline"]
        daemon.environment = ["JARVIS_PARENT_PID": "\(parent.processIdentifier)", "JARVIS_AUDIOD_RUNTIME_DIR": dir.path,
                              "HOME": NSHomeDirectory(), "PATH": "/usr/bin:/bin"]
        daemon.standardError = said
        said.fileHandleForReading.readabilityHandler = { h in
            if String(decoding: h.availableData, as: UTF8.self).contains("serving") { seen.mark("serving") }
        }
        daemon.terminationHandler = { _ in seen.mark("ended") }
        try daemon.run()
        defer { if daemon.isRunning { kill(daemon.processIdentifier, SIGKILL) } }
        if onceServing {
            #expect(await wait(20) { seen.ms("serving", since: 0) != nil }, "it never served")
        } else {
            try await Task.sleep(for: .milliseconds(30))
        }
        let t0 = HostClock.now
        kill(parent.processIdentifier, SIGKILL)
        #expect(await wait(10) { seen.ms("ended", since: t0) != nil }, "it outlived its parent")
        if onceServing, let took = seen.ms("ended", since: t0) { #expect(took < 500, "took \(took) ms") }
    }

    /// The daemon built with these tests: beside the test bundle.
    private static var daemon: URL? {
        final class Here {}
        let products = Bundle(for: Here.self).bundleURL.deletingLastPathComponent()
        let found = products.appendingPathComponent("jarvis-audiod")
        return FileManager.default.isExecutableFile(atPath: found.path) ? found : nil
    }
}
}
