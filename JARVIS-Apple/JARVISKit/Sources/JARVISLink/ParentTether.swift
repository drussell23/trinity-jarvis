//  ParentTether.swift
//  JARVISLink
//
//  A daemon that holds the microphone or the screen must not outlive the JARVIS that
//  started it. The kernel reports the parent's exit (`EVFILT_PROC` /
//  `NOTE_EXIT`, through a dispatch process source: no polling), however it
//  died -- a crash, SIGKILL, the third Ctrl-C.
//
//  Tied BEFORE anything that can hang: until 2026-12-27 the watch was set once
//  the daemon had started, and a daemon stuck starting (RenderCompletion.swift)
//  outlived a force-quit JARVIS.
//
//  On its own queue, so neither a busy main thread nor a stuck shutdown can
//  hold it: `onExit` may stop things in order, and `terminate` ends the
//  process at the deadline whatever that is doing. The kernel closes the
//  process's Core Audio clients, its socket and its models with it.

import Foundation

public final class ParentTether: @unchecked Sendable {
    private let queue = DispatchQueue(label: "com.jarvis.daemon.parent", qos: .userInteractive)
    private let source: DispatchSourceProcess
    private var fired = false                          // on `queue` only

    /// Watch *parent*. When it exits: `onExit`, told why, then `terminate`
    /// once `deadlineSeconds` have passed. A parent already gone is one the
    /// kernel refuses to watch, and the source reports that as its exit, at
    /// once: there is no moment between looking and watching to fall into.
    public init(parent: pid_t, deadlineSeconds: Double,
                onExit: @escaping @Sendable (String) -> Void, terminate: @escaping @Sendable () -> Void) {
        source = DispatchSource.makeProcessSource(identifier: parent, eventMask: .exit, queue: queue)
        source.setEventHandler { [weak self] in
            self?.fire("declared parent \(parent) exited", deadlineSeconds, onExit, terminate)
        }
        source.resume()
    }

    deinit { source.cancel() }

    private func fire(_ why: String, _ deadline: Double,
                      _ onExit: @Sendable (String) -> Void, _ terminate: @escaping @Sendable () -> Void) {
        guard !fired else { return }
        fired = true
        queue.asyncAfter(deadline: .now() + max(0, deadline), execute: terminate)
        onExit(why)
    }
}
