//  Lifecycle.swift — signals, the declared parent, sleep and wake.

import AppKit
import Foundation
import JARVISAudio

@MainActor
enum Lifecycle {
    private static var sources: [DispatchSourceProtocol] = []
    private static var observers: [NSObjectProtocol] = []
    private static var tether: ParentTether?
    /// The daemon, from the moment it exists: what an exit stops in order.
    private static var running: AudioDaemon?

    /// End with the process that declared itself our parent. Callable before
    /// there is a daemon to stop.
    static func tie(toParent parent: Int32?, deadlineSeconds: Double) {
        guard let parent, parent > 1 else { return }
        tether = ParentTether(parent: parent, deadlineSeconds: deadlineSeconds,
                              onExit: { why in Task { @MainActor in stop(why) } },
                              terminate: { _exit(0) })
    }

    /// Stop in order when asked to -- also while the daemon is still starting.
    static func installSignals(for daemon: AudioDaemon) {
        running = daemon
        for sig in [SIGTERM, SIGINT, SIGHUP] {
            signal(sig, SIG_IGN)
            let s = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            s.setEventHandler { stop("signal \(sig)") }
            s.resume()
            sources.append(s)
        }
    }

    /// Rebuild the graph after a sleep. Once started: until then there is none.
    static func watchPower(for daemon: AudioDaemon) {
        let nc = NSWorkspace.shared.notificationCenter
        observers.append(nc.addObserver(forName: NSWorkspace.willSleepNotification, object: nil, queue: .main) { _ in
            Task { await daemon.powerEvent("sleep") }
        })
        observers.append(nc.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { _ in
            Task { await daemon.powerEvent("wake") }
        })
    }

    private static func stop(_ why: String) {
        FileHandle.standardError.write(Data("[jarvis-audiod] stopping: \(why)\n".utf8))
        Task {
            await running?.shutdown(reason: why)
            exit(0)
        }
    }
}
