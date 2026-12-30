//  SightDaemon.swift
//  JARVISSight
//
//  The streams on their channel. One controller; what it asks is answered on
//  the channel's queue, and when it goes every stream ends.

import CryptoKit
import Foundation
import JARVISLink

public extension LinkIdentity {
    static let sightd = LinkIdentity(program: "jarvis-sightd", version: 1)
}

public final class SightDaemon: Sendable {
    private let server: ControlServer
    private let streams: SightStreams
    private let settle: @Sendable () -> Void

    /// *source* makes one stream's capture; *settle* returns once every one
    /// that was told to stop has.
    public init(options: DaemonOptions, key: SymmetricKey, source: @escaping () -> CaptureSource,
                settle: @escaping @Sendable () -> Void = {}) {
        let server = ControlServer(path: options.socket.path, key: key, identity: .sightd,
                                   maxFrameBytes: options.maxFrameBytes,
                                   staleAfterSeconds: { options.staleAfterMs / 1000 })
        let queue = server.queue
        let streams = SightStreams(
            queue: queue, limit: options.maxStreams, source: source,
            after: { ms, work in queue.asyncAfter(deadline: .now() + ms / 1000, execute: work) },
            emit: { [weak server] in server?.controller?.send($0) })
        server.onController = { _ in streams.attached() }
        server.onFrame = { _, frame in streams.handle(frame.type, frame.json) }
        server.onControllerLost = { _ in streams.endAll() }
        self.server = server
        self.streams = streams
        self.settle = settle
    }

    public func start() throws { try server.start() }

    /// The streams first, then the channel; returns once both are done.
    public func stop() {
        server.queue.sync {
            streams.endAll()
            server.stop()
        }
        settle()
    }
}
