//  SightService.swift
//  JARVISSight
//
//  One screen stream. It joins the kernel's requests, the capture source and
//  the lifecycle, and says each change of state once. Opened, asked what runs,
//  started under a scope, stopped: after a stop it is over (SightStreams makes
//  the next one).
//
//  One change of the filter at a time. A scope that comes while another is
//  being applied waits, the newest replacing it, and from that moment no
//  picture is kept: what waits may hide something the one in flight shows.
//
//  Every change carries the number the kernel gave it, and each state says the
//  number confirmed last: the word about an earlier change, still on its way
//  when a newer one was asked for, cannot be taken for the newer one's.
//
//  A quarantine holds the stream: it is not live, and keeps nothing, until a
//  scope that came after it is confirmed.
//
//  Confined to `queue`; everything that comes from elsewhere is put on it.

import Foundation

/// The way to the kernel: whether it has taken all that was sent, and the time.
public struct Line {
    let isClear: () -> Bool
    let nowNs: () -> UInt64

    public init(isClear: @escaping () -> Bool, nowNs: @escaping () -> UInt64) {
        (self.isClear, self.nowNs) = (isClear, nowNs)
    }
}

public final class SightService: @unchecked Sendable {
    public typealias Emit = ([String: Any]) -> Void
    public typealias After = (_ ms: Double, _ work: @escaping @Sendable () -> Void) -> Void

    private let queue: DispatchQueue
    private let source: CaptureSource
    private let after: After
    private let emit: Emit
    private let line: Line
    private let stream: UInt64                         // this stream's number; never another's
    private var life: SightLifecycle?
    private var said: SightState = .ready
    private var applied: ScopeChange?                  // the change confirmed last
    private var applying: ScopeChange?                 // the one in flight
    private var waiting: ScopeChange?                  // the newest one asked for meanwhile
    private var outbox: Outbox?                        // nil: changes of the screen are not told
    private var held = false                           // quarantined since the last change was asked for

    public init(plan: CapturePlan, stream: UInt64, queue: DispatchQueue, source: CaptureSource,
                after: @escaping After, line: Line, emit: @escaping Emit) {
        self.stream = stream
        self.line = line
        outbox = plan.events.map { Outbox($0.outbox) }
        self.queue = queue
        self.source = source
        self.after = after
        self.emit = emit
        source.open(plan) { [weak self, queue] report in queue.async { [weak self] in self?.reported(report) } }
    }

    public var state: SightState { life?.state ?? .ready }

    // MARK: - requests

    public func handle(_ type: String, _ body: [String: Any]) {
        do {
            switch type {
            case "applications": listApplications()
            case "start": try start(body)
            case "scope": try rescope(ScopeChange(body))
            case "quarantine": quarantine()
            case "rate": setRate(try Field.rate(body))
            case "status": sayState()
            case "take_now": try takeNow()
            case "hidden": try hide(HiddenSet(body))
            default: refuse(type, "unknown request")
            }
        } catch {
            refuse(type, "\(error)")
        }
    }

    /// The last thing this stream does. The source is told even when nothing
    /// was started: an opened one is still to be let go.
    public func stop() {
        step(.stop)
        source.stop()
        life = nil
    }

    private func listApplications() {
        source.applications { [weak self, queue] found in
            queue.async { [weak self] in
                let listed = found.map { $0.map { [$0.bundle, Int($0.pid)] as [Any] } }
                self?.emit(["type": "applications", "applications": listed ?? NSNull()])
            }
        }
    }

    private func setRate(_ framesPerSecond: Int) {
        source.rate(framesPerSecond) { [weak self, queue] taken in
            queue.async { [weak self] in self?.emit(["type": "rate", "fps": framesPerSecond, "taken": taken]) }
        }
    }

    private func start(_ body: [String: Any]) throws {
        guard life == nil else { return refuse("start", "already started") }
        guard let limits = body["limits"] as? [String: Any] else { throw FieldRefused("limits") }
        let settings = try SeedSettings(limits), change = try ScopeChange(body)
        life = SightLifecycle(settings: settings)
        applying = change
        step(.asked(StreamMark(stream: stream, epoch: 0)))
        source.start(change.scope)
    }

    private func rescope(_ change: ScopeChange) {
        guard let mark = life?.mark else { return refuse("scope", "no stream runs") }
        guard applying == nil else {
            waiting = change
            return source.quarantine()
        }
        apply(change, from: mark)
    }

    private func quarantine() {
        guard let mark = life?.mark else { return refuse("quarantine", "no stream runs") }
        source.quarantine()
        held = true
        waiting = nil                                  // asked for before it: what is wrong may be in it
        if applying == nil { step(.asked(mark)) }
    }

    /// Only a live stream has a filter that may be looked through.
    private func takeNow() throws {
        guard case .live? = life?.state else { return refuse("take_now", "the stream is not live") }
        source.takeNow()
    }

    private func hide(_ set: HiddenSet) {
        guard outbox != nil else { return refuse("hidden", "changes of the screen are not told") }
        source.hide(set)
    }

    private func apply(_ change: ScopeChange, from mark: StreamMark) {
        (applying, held) = (change, false)
        step(.asked(mark))
        source.rescope(change.scope)
    }

    // MARK: - what the source says

    private func reported(_ report: SourceReport) {
        switch report {
        case .applied(let epoch): confirmed(StreamMark(stream: stream, epoch: epoch))
        case .frame(let epoch): step(.frame(StreamMark(stream: stream, epoch: epoch)))
        case .failed(let reason): failed(reason)
        case .drew(let delta): drew(delta)
        case .hiddenDue: emit(["type": "hidden_due"])
        }
    }

    /// Told only of what a live stream shows under the filter in force.
    private func drew(_ delta: ScreenDelta) {
        guard case .live(let mark)? = life?.state, mark.epoch == delta.change.epoch else { return }
        outbox?.add(delta)
        sayChanges()
    }

    /// What waits, once the reader has taken all that was sent before.
    public func sayChanges() {
        guard line.isClear(), let said = outbox?.take(nowNs: line.nowNs()) else { return }
        emit(said)
    }

    private func confirmed(_ mark: StreamMark) {
        guard let before = life?.mark, let change = applying else { return }
        let hides = applied.map { change.scope.hides(from: $0.scope) } ?? false
        applied = change
        if !overtaken(from: before) { step(.began(mark, tightening: hides)) }
    }

    /// A change of the filter that something newer overtook may fail: the
    /// source keeps nothing, and the newer one is what counts. A start may not.
    private func failed(_ reason: SightReason) {
        guard let mark = life?.mark else { return }
        if applying != nil, applied != nil, overtaken(from: mark) { return }
        step(.failed(mark, reason))
    }

    /// The change in flight has ended. Whether something newer has its place:
    /// the scope that waited, or a quarantine nobody has answered yet.
    private func overtaken(from mark: StreamMark) -> Bool {
        applying = nil
        if let next = waiting {
            waiting = nil
            apply(next, from: mark)
            return true
        }
        return held
    }

    // MARK: - the lifecycle

    private func step(_ event: SightEvent) {
        for action in life?.handle(event) ?? [] { perform(action) }
        guard state != said else { return }
        outbox?.forget()                                // seen under a filter that is over
        sayState()
    }

    private func perform(_ action: SightAction) {
        switch action {
        case .seedAfter(let mark, let ms): later(ms, .seedDue(mark))
        case .giveUpAfter(let mark, let ms): later(ms, .gaveUp(mark))
        case .takeSeed(let mark): source.seed(mark.epoch)
        case .stopStream: source.stop()
        }
    }

    private func later(_ ms: Double, _ event: SightEvent) {
        after(ms) { [weak self, queue] in queue.async { [weak self] in self?.step(event) } }
    }

    // MARK: - what the kernel is told

    private func refuse(_ request: String, _ why: String) {
        emit(["type": "refused", "request": request, "why": why])
    }

    private func sayState() {
        said = state
        emit(["type": "state", "change": applied?.number ?? 0].merging(state.json) { _, new in new })
    }
}

extension SightState {
    var json: [String: Any] {
        switch self {
        case .ready: return ["state": "EXT_READY"]
        case .applying(let m): return m.json("STREAM_APPLYING")
        case .seekingSeed(let m): return m.json("STREAMING_SEEKING_SEED")
        case .live(let m): return m.json("STREAMING_LIVE")
        case .failed(let reason): return ["state": "FAILED", "reason": reason.rawValue]
        }
    }
}

extension StreamMark {
    func json(_ state: String) -> [String: Any] { ["state": state, "stream": stream, "epoch": epoch] }
}
