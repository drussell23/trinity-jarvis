//  SightStreams.swift
//  JARVISSight
//
//  The controller's streams, each by the id the controller gave it: the main
//  display, JARVIS's own display, a window. Each has its own source and its own
//  states; a request without a stream's id is this one's to answer.
//
//  Nobody attached, nothing captured: a lost controller ends every stream.
//
//  Confined to the service queue.

import Foundation

public final class SightStreams: @unchecked Sendable {
    private let queue: DispatchQueue
    private let limit: Int
    private let source: () -> CaptureSource
    private let after: SightService.After
    private let emit: SightService.Emit
    private let line: Line
    private var streams: [String: SightService] = [:]
    private var opened: UInt64 = 0                     // the newest stream's number; never used again

    public init(queue: DispatchQueue, limit: Int, source: @escaping () -> CaptureSource,
                after: @escaping SightService.After, line: Line, emit: @escaping SightService.Emit) {
        self.line = line
        self.queue = queue
        self.limit = limit
        self.source = source
        self.after = after
        self.emit = emit
    }

    public func attached() { emit(["type": "ready", "streams": limit]) }

    public func handle(_ type: String, _ body: [String: Any]) {
        if type == "ping" { return emit(["type": "pong", "t": body["t"] ?? 0]) }
        do {
            let id = try Field.name(body, "id")
            if type == "open" { return try open(id, body) }
            guard let stream = streams[id] else { return refuse(type, id, "no such stream") }
            guard type == "stop" else { return stream.handle(type, body) }
            streams[id] = nil
            stream.stop()
            emit(["type": "stopped", "id": id])
        } catch {
            refuse(type, body["id"], "\(error)")
        }
    }

    /// The reader has taken all that was sent: what waited meanwhile is told.
    public func drained() { streams.values.forEach { $0.sayChanges() } }

    public func endAll() {
        let ending = streams.values
        streams = [:]
        ending.forEach { $0.stop() }
    }

    private func open(_ id: String, _ body: [String: Any]) throws {
        guard streams[id] == nil else { return refuse("open", id, "already open") }
        guard streams.count < limit else { return refuse("open", id, "\(limit) streams are open: no more") }
        let plan = try CapturePlan(body)
        opened += 1
        let stream = SightService(plan: plan, stream: opened, queue: queue, source: source(), after: after, line: line,
                                  emit: { [emit] in emit($0.merging(["id": id]) { said, _ in said }) })
        streams[id] = stream
        stream.handle("status", [:])
    }

    private func refuse(_ request: String, _ id: Any?, _ why: String) {
        emit(["type": "refused", "request": request, "id": id ?? NSNull(), "why": why])
    }
}
