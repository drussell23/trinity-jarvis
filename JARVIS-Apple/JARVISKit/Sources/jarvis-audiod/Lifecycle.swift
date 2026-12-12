//  Lifecycle.swift — signals, the declared parent, sleep and wake.

import AppKit
import Foundation
import JARVISAudio

@MainActor
enum Lifecycle {
    private static var sources: [DispatchSourceProtocol] = []
    private static var observers: [NSObjectProtocol] = []

    static func install(daemon: AudioDaemon, parent: Int32?) {
        for sig in [SIGTERM, SIGINT, SIGHUP] {
            signal(sig, SIG_IGN)
            let s = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            s.setEventHandler { stop(daemon, "signal \(sig)") }
            s.resume()
            sources.append(s)
        }
        if let parent, parent > 1 {
            if kill(parent, 0) != 0 { stop(daemon, "declared parent \(parent) is already gone") }
            let p = DispatchSource.makeProcessSource(identifier: parent, eventMask: .exit, queue: .main)
            p.setEventHandler { stop(daemon, "declared parent \(parent) exited") }
            p.resume()
            sources.append(p)
        }
        let nc = NSWorkspace.shared.notificationCenter
        observers.append(nc.addObserver(forName: NSWorkspace.willSleepNotification, object: nil, queue: .main) { _ in
            Task { await daemon.powerEvent("sleep") }
        })
        observers.append(nc.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { _ in
            Task { await daemon.powerEvent("wake") }
        })
    }

    private static func stop(_ daemon: AudioDaemon, _ why: String) {
        FileHandle.standardError.write(Data("[jarvis-audiod] stopping: \(why)\n".utf8))
        Task {
            await daemon.shutdown(reason: why)
            exit(0)
        }
    }
}
