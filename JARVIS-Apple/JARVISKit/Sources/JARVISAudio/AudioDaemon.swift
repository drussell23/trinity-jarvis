//  AudioDaemon.swift
//  JARVISAudio
//
//  The process that owns the Mac's microphone, Daniel's voice and the local
//  speech models, and talks to the backend over the channel.
//
//  THREADS AND ACTORS
//  ------------------
//    render thread(s)    CaptureSink.ingest → CaptureRing.write   (nothing else)
//    audio-control queue Mouth: schedule / pause / stop / poll; graph build
//    main actor          SpeechRenderer (AVSpeechSynthesizer + its delegate)
//                        -- never waited on by the microphone: the voice is
//                        warmed in its own task, and `voice.health` says how
//                        that went (VoiceHealth.swift)
//    Ears actor          ring → resample → VAD → Smart Turn → STT → events
//    AudioDaemon actor   orchestration: commands in, events out, barge-in
//    channel queue       ControlServer: socket I/O on dispatch sources
//
//  Inbound frames enter ONE AsyncStream and are handled in order by one task;
//  outbound frames are sent from this actor onto the channel's serial queue in
//  call order. So a stop that arrives after a speak is handled after it.

@preconcurrency import AVFoundation
import CryptoKit
import Foundation

/// The three models, or why they are not available.
public struct ModelSet: Sendable {
    public var vad: VoiceActivityModel
    public var turn: TurnCompletionModel
    public var stt: StreamingTranscriber
    public var description: [String: String]

    public init(vad: VoiceActivityModel, turn: TurnCompletionModel, stt: StreamingTranscriber, description: [String: String]) {
        self.vad = vad; self.turn = turn; self.stt = stt; self.description = description
    }

    /// The real models from the verified store. Throws (fail fast) when any is missing.
    public static func load(config: AudioDaemonConfig) async throws -> ModelSet {
        let store = try ModelStore.open(config.modelsDirectory)
        let vad = try await SileroVAD(store: store, onsetWindows: config.vadOnsetWindows)
        let stt = try await ParakeetTranscriber(store: store, chunkMs: config.sttChunkMs,
                                                maxSymbolsPerFrame: config.sttMaxSymbolsPerFrame,
                                                maxAlternatives: config.sttAlternatives)
        let turn = try SmartTurnONNX(store: store, executionProvider: config.smartTurnExecutionProvider)
        var d: [String: String] = [:]
        for m in store.lock.models { d[m.role + (m.role == "stt" ? ":\(m.name)" : "")] = "\(m.repo)@\(m.revision.prefix(12))" }
        return ModelSet(vad: vad, turn: turn, stt: stt, description: d)
    }

    public static func stubs() -> ModelSet {
        ModelSet(vad: EnergyVAD(), turn: FixedTurn(), stt: CountingTranscriber(), description: ["all": "stub (offline harness)"])
    }
}

/// Events held while no backend is attached, bounded in count and bytes.
struct Outbox {
    struct Item { var json: [String: Any]; var binary: Data; var precious: Bool }
    var items: [Item] = []
    var bytes = 0
    var dropped = 0

    mutating func push(_ json: [String: Any], _ binary: Data, precious: Bool, maxEvents: Int, maxBytes: Int) {
        items.append(Item(json: json, binary: binary, precious: precious))
        bytes += binary.count
        while items.count > maxEvents || bytes > maxBytes {
            // Lose the cheapest first: partial transcripts and audio before
            // turn ends and barge-in reports, which the backend needs to keep
            // its record of the conversation right.
            let i = items.firstIndex(where: { !$0.precious }) ?? 0
            bytes -= items[i].binary.count
            items.remove(at: i)
            dropped += 1
        }
    }

    mutating func drain() -> [Item] { defer { items.removeAll(); bytes = 0 }; return items }
}

public actor AudioDaemon {
    public enum Mode: Sendable { case live, offline }

    public let mode: Mode
    public private(set) var config: AudioDaemonConfig
    public let control = DispatchQueue(label: "com.jarvis.audiod.control", qos: .userInteractive)
    private let server: ControlServer
    private let renderer: any VoiceRendering
    /// Read once: asking the main actor for them again would let a voice
    /// holding it hold the status, and with it the start.
    private let voiceCatalog: VoiceCatalog
    private let voiceInstalled: Bool
    private var models: ModelSet
    private var mouth: Mouth?
    private var graph: AudioGraph?
    public private(set) var offline: OfflineGraph?
    private(set) var ears: Ears?
    private var tasks: [Task<Void, Never>] = []
    private var earsTask: Task<Void, Never>?
    private(set) var outbox = Outbox()
    private var attached = false
    private var state = "starting"
    private var degraded: String?
    private var graphFormat: GraphFormat?
    private var restartAttempt = 0
    /// A warm restart of the raw tap in flight (single-flight), and how many
    /// in a row have failed (the backoff's exponent).
    var rawRestarting = false
    private var rawRestartAttempt = 0
    /// When the raw feed may be restarted at all, and what is said of it:
    /// `ok`, `restarting`, `waiting` or `degraded`.
    private lazy var rawBreaker = config.rawFeed.breaker
    private var rawFeedState = "ok"
    /// Whether both microphone clients need restarting, and whether it helped (`AudioSync.swift`).
    private(set) var sync: FeedSync
    private var evidence: AudioEvidence
    private var powerNotices: PowerNotices?
    /// The question the backend's answer must be to, and until when none is asked.
    private var restartAsk: String?
    private var restartHeldUntil: UInt64?
    private(set) var lastRestart: RestartReport?
    private(set) var graphsBuilt = 0
    /// Core Audio overloads (missed real-time deadlines) per device side:
    /// since the last report, and since the graph was built.
    private var overloadsPending: [String: Int] = [:]
    private var overloadsTotal: [String: Int] = [:]
    /// Whether Daniel can speak: his own state, never the microphone's.
    public private(set) var voiceHealth: VoiceHealth

    // speech
    struct SpeakRequest { var requestId: String; var text: String; var arrived: UInt64; var cue = false }
    private var speakQueue: [SpeakRequest] = []
    private var speaking = false
    /// Request ids that are non-verbal cues (CueTone), not lines: reported as
    /// `cue_played` / `cue_dropped`, and never the subject of a barge-in.
    private var cueIds: Set<String> = []
    /// The format the voice last rendered in: a cue is built in it, so the
    /// player is never reconnected for one.
    private var voiceFormat: AVAudioFormat?

    // barge-in
    private var lastBarge: UInt64 = 0
    /// Onsets during playback the signal could not decide (DoubleTalk.swift):
    /// sent for the speaker match; only a `barge_in_verdict` "stop" within
    /// `bargeInVerdictCapMs` stops Daniel for one.
    private struct PendingBarge { var utteranceId: String; var at: UInt64 }
    private var pendingBarge: [String: PendingBarge] = [:]
    /// The edge Daniel is paused for, and since when: cleared by its resume
    /// or its stop; a pause nothing ended is resumed by the heartbeat.
    private var softPaused: (id: String, at: UInt64)?
    /// The speaker's learned turn timing, kept across graph rebuilds (it is
    /// the speaker's, not the device's) and across boots (`TurnTimingStore`,
    /// read lazily the first time ears are attached).
    private var turnTiming: TurnTiming?
    private var turnTimingRead = false
    /// What was last written, so an unchanged timing is not written again.
    private var turnTimingKept: TurnTiming?

    // ASR context (ContextBias.swift): the backend's ranked phrases, kept
    // across backend detaches and graph rebuilds; applied at the next onset.
    private var asrPhrases: [String]?
    private var asrReceived = 0
    private var asrDigest: String?
    /// The backend's turn lexicon (backend/voice/turn_lexicon.py): the words
    /// a turn's completeness is read by (TurnClause.swift), and its digest.
    private var turnLexicon: ClauseLexicon?
    private var turnLexiconDigest: String?
    /// The user holds the floor (an utterance of theirs is under way): no new
    /// line of Daniel's starts until it ends (`pumpSpeech`).
    private var userFloor = false
    /// The line already reported as waiting for the floor.
    private var waitingForFloor: String?
    private var asrReport: SpeechContextReport?
    private var asrWeightBasis = ""
    #if canImport(AppKit)
    private var appWatcher: AppWatcher?
    #endif

    private let inbound: AsyncStream<Wire.Frame>
    private let inboundCont: AsyncStream<Wire.Frame>.Continuation
    private var stopped = false

    /// *voice*: the renderer to speak with (nil: the configured voice's own).
    public init(config: AudioDaemonConfig, mode: Mode, models: ModelSet, key: SymmetricKey,
                voice: (any VoiceRendering)? = nil) async {
        self.config = config
        self.mode = mode
        sync = FeedSync(settings: config.audioSync)
        evidence = AudioEvidence(stepMs: config.audioSync.stepMs, limit: Int(config.audioSync.evidenceEvents))
        self.models = models
        let speaker: any VoiceRendering
        if let voice { speaker = voice } else {
            speaker = await SpeechRenderer(name: config.voiceName, language: config.voiceLanguage,
                                           policy: config.renderCompletion)
        }
        renderer = speaker
        voiceCatalog = await speaker.catalog
        voiceInstalled = await speaker.hasVoice
        voiceHealth = VoiceHealth(installed: voiceInstalled)
        let hb = config.heartbeatMs, misses = config.heartbeatMisses
        server = ControlServer(path: config.socketURL.path, key: key, identity: .audiod, maxFrameBytes: config.outboxMaxBytes + (1 << 20),
                               staleAfterSeconds: { hb / 1000 * Double(misses) })
        var c: AsyncStream<Wire.Frame>.Continuation!
        inbound = AsyncStream { c = $0 }
        inboundCont = c
    }

    // MARK: - lifecycle

    /// Bind the socket (fails if another daemon serves it), build the graph,
    /// start listening. Returns once running. Daniel is warmed beside it, in a
    /// task of its own that nothing here waits for: a voice that is slow, or
    /// never answers, costs the first reply some time and the microphone none.
    public func start() async throws {
        try server.start()
        let cont = inboundCont
        server.onFrame = { _, f in cont.yield(f) }
        server.onController = { [weak self] _ in Task { await self?.controllerAttached() } }
        server.onControllerLost = { [weak self] why in Task { await self?.controllerLost(why) } }
        tasks.append(Task { [weak self] in
            guard let self else { return }
            for await f in self.inbound { await self.handle(f) }
        })
        if voiceInstalled { tasks.append(Task { [weak self] in await self?.warmVoice() }) }
        if mode == .live {
            powerNotices = PowerNotices { [weak self] kind, detail in Task { await self?.noted(kind, detail) } }
        }
        await buildGraph()
        tasks.append(Task { [weak self] in await self?.heartbeatLoop() })
        #if canImport(AppKit)
        if mode == .live {
            appWatcher = await MainActor.run {
                let w = AppWatcher { [weak self] e in Task { await self?.appEvent(e) } }
                w.start()
                return w
            }
        }
        #endif
    }

    private func warmVoice() async {
        let warmth = await renderer.warm()
        let ending = await renderer.lastEnding
        if voiceHealth.warmed(warmth, ending: ending) { await sendStatus() }
    }

    /// A line's render ended: what it says of the voice.
    private func voiceRendered(failure: String?) async {
        let ending = await renderer.lastEnding
        if voiceHealth.rendered(ending: ending, failure: failure) { await sendStatus() }
    }

    public func shutdown(reason: String) async {
        guard !stopped else { return }
        stopped = true
        // The engine goes with it: a cut, not a fade nobody would finish.
        if let mouth { await onControl { mouth.stop(reason: "shutdown", requestedAt: HostClock.now, fade: false) } }
        await renderer.cancel()
        sendNow(["type": "status", "state": "stopping", "reason": reason])
        earsTask?.cancel()
        for t in tasks { t.cancel() }
        let g = graph, o = offline
        await onControl { g?.teardown(); o?.stopPump() }
        #if canImport(AppKit)
        if let w = appWatcher { await MainActor.run { w.stop() } }
        #endif
        let s = server
        await withCheckedContinuation { (k: CheckedContinuation<Void, Never>) in s.queue.async { s.stop(); k.resume() } }
    }

    @discardableResult
    private func onControl<T: Sendable>(_ body: @escaping @Sendable () -> T) async -> T {
        await withCheckedContinuation { k in control.async { k.resume(returning: body()) } }
    }

    // MARK: - graph

    private func buildGraph() async {
        guard !stopped else { return }
        let cfg = config
        if mode == .offline {
            let q = control
            let built: Result<OfflineGraph, Error> = await onControl {
                Result { try OfflineGraph(queue: q, ringSeconds: cfg.maxUtteranceSeconds + cfg.preRollCeilingMs / 1000 + 2) }
            }
            switch built {
            case .success(let g):
                offline = g
                await attach(surface: g.playback, processed: g.processed.ring, raw: g.raw.ring,
                             format: GraphFormat(processedRate: g.rate, rawRate: g.rate, inputChannels: 1,
                                                 maxFramesPerCallback: g.quantum, inputDevice: "offline-room",
                                                 outputDevice: "offline-room", inputDeviceUID: "offline-room",
                                                 inputTransport: "virtual"))
                await onControl { g.startPump() }
            case .failure(let e):
                await degrade("offline graph: \(e)")
            }
            return
        }
        guard await AudioGraph.microphoneAuthorized() else {
            await degrade(AudioGraphError.permissionDenied.description); scheduleRebuild(); return
        }
        let g = AudioGraph()
        g.onInterruption = { [weak self] why in Task { await self?.interrupted(why) } }
        g.onOverload = { [weak self] side in Task { await self?.noteOverload(side) } }
        let built: Result<GraphFormat, Error> = await onControl { Result { try g.build(config: cfg) } }
        switch built {
        case .success(let f):
            graph = g
            restartAttempt = 0
            rawRestartAttempt = 0
            rawFeedState = "ok"
            overloadsPending = [:]
            overloadsTotal = [:]
            await attach(surface: g.playback, processed: g.processed!.ring, raw: g.raw!.ring, format: f)
        case .failure(let e):
            await degrade(String(describing: e))
            scheduleRebuild()
        }
    }

    private func attach(surface: PlaybackSurface, processed: CaptureRing, raw: CaptureRing, format: GraphFormat) async {
        let tail = config.echoMaxDelayMs / 1000 + 0.25
        let anchors = Int((config.maxUtteranceSeconds + config.preRollCeilingMs / 1000) / max(0.001, Double(format.maxFramesPerCallback) / format.processedRate)) + 64
        let m = Mouth(surface: surface, queue: control, referenceTailSeconds: tail, anchorLimit: anchors,
                      cushionUtterances: config.playbackCushionUtterances,
                      cushionMaxSeconds: config.playbackCushionMaxMs / 1000,
                      stopFadeSeconds: config.stopFadeMs / 1000, stopFadeSnapSeconds: config.stopFadeSnapMs / 1000,
                      pauseFadeSeconds: config.pauseFadeMs / 1000, pauseFadeSnapSeconds: config.pauseFadeSnapMs / 1000,
                      resumeFadeSeconds: config.resumeFadeMs / 1000)
        mouth = m
        graphFormat = format
        graphsBuilt += 1
        sync.attached(route: format.routeKey)
        evidence.newFeed()
        noted("graph_built")
        if !turnTimingRead {
            // The live daemon only: an offline run measures a script, and
            // must neither start from nor overwrite what the speaker taught.
            turnTimingRead = true
            if mode != .offline, turnTiming == nil {
                turnTiming = TurnTimingStore.load(directory: config.runtimeDirectory, config: config)
                turnTimingKept = turnTiming
            }
        }
        // The microphone's quiet baseline (AdaptiveFrontEnd.swift) is kept per
        // device UID and transport; the offline graph keeps none.
        let frontEndKey = mode == .offline ? nil
            : FrontEndBaselineStore.key(uid: format.inputDeviceUID.isEmpty ? format.inputDevice : format.inputDeviceUID,
                                        transport: format.inputTransport)
        let e = Ears(config: config, vad: models.vad, turn: models.turn, stt: models.stt,
                     processed: processed, raw: raw, echo: MouthReference(mouth: m), inputDevice: format.inputDevice,
                     turnTiming: turnTiming, frontEndKey: frontEndKey)
        ears = e
        if let lexicon = turnLexicon { await e.setClauseLexicon(lexicon) }
        // How far behind the raw feed of THIS route is: measured on it
        // (`RawFeed.swift`), from the configured start.
        await e.configureRawFeed(route: format.routeKey, transport: format.inputTransport,
                                 priorSeconds: format.rawInputLatency - format.processedInputLatency,
                                 expecting: sync.expectedMs)
        earsTask?.cancel()
        earsTask = Task { [weak self] in
            await withTaskGroup(of: Void.self) { group in
                group.addTask { await e.run() }
                group.addTask { for await ev in e.events { await self?.ear(ev) } }
                group.addTask { for await ev in m.eventStream { await self?.mouthEvent(ev) } }
                group.addTask {
                    // Bookkeeping cadence: one render quantum.
                    let ns = UInt64(max(0.002, Double(format.maxFramesPerCallback) / format.processedRate) * 1e9)
                    while !Task.isCancelled {
                        m.queue.async { m.poll() }
                        try? await Task.sleep(nanoseconds: ns)
                    }
                }
            }
        }
        degraded = nil
        state = "listening"
        // A new input device may carry its own bias calibration.
        if asrPhrases != nil { await applyAsrContext() }
        await sendStatus()
        await pumpSpeech()
    }

    private func interrupted(_ why: String) async {
        // (A restart of both clients is taking this graph down itself, and builds the next.)
        guard !stopped, sync.state != .restartingBoth else { return }
        noted("interruption", why)
        // The hardware changed under the graph (device switch, rate change,
        // sleep). Whatever was playing is lost with the old graph: report it
        // honestly, then rebuild from the NEW format.
        if let mouth { await onControl { mouth.stop(reason: "device_\(why)", requestedAt: HostClock.now, fade: false) } }
        await letGo()
        await degrade("audio graph interrupted: \(why)")
        scheduleRebuild()
    }

    /// The engines of a graph that was let go of, to see them gone.
    private struct Engines: @unchecked Sendable {
        // @unchecked: only asked whether they still exist.
        weak var processed: AVAudioEngine?
        weak var raw: AVAudioEngine?
        var gone: Bool { processed == nil && raw == nil }
    }

    /// Give up the whole graph: its engines, and everything here that holds them.
    @discardableResult
    private func letGo() async -> Engines {
        earsTask?.cancel()
        earsTask = nil
        let g = graph, o = offline, e = ears
        (graph, offline, mouth, ears) = (nil, nil, nil, nil)
        if let e { turnTiming = await e.turnTiming }
        await onControl { g?.dispose() }
        return Engines(processed: g?.processedEngine ?? o?.engine, raw: g?.rawEngine)
    }

    /// The jittered exponential backoff every retry here waits by: base doubling
    /// per attempt up to the cap, full jitter (as `audio_daemon_reflex.await_socket`).
    private func backoffSeconds(attempt: Int) -> Double {
        let delay = min(config.restartCapMs, config.restartBaseMs * pow(2, Double(max(0, attempt - 1)))) / 1000
        return Double.random(in: delay / 2 ... delay)
    }

    private func scheduleRebuild() {
        guard !stopped else { return }
        restartAttempt += 1
        let wait = backoffSeconds(attempt: restartAttempt)
        tasks.append(Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(wait * 1e9))
            await self?.buildGraph()
        })
    }

    private func degrade(_ why: String) async {
        degraded = why
        state = "degraded"
        for r in speakQueue {
            emit(["type": "speech_dropped", "request_id": r.requestId, "reason": "audio_unavailable", "detail": why], precious: true)
        }
        speakQueue.removeAll()
        await sendStatus()
    }

    /// Called when the process sees sleep (engine will stop) or wake.
    public func powerEvent(_ what: String) async {
        if what == "wake", graph == nil || !(graph?.isRunning ?? false) { await interrupted("wake") }
    }

    // MARK: - channel

    private func controllerAttached() async {
        attached = true
        await sendStatus()
        for item in outbox.drain() { sendNow(item.json, item.binary) }
        if outbox.dropped > 0 { sendNow(["type": "outbox_overflow", "dropped": outbox.dropped]); outbox.dropped = 0 }
        #if canImport(AppKit)
        if mode == .live {
            // The backend's context registry starts from what runs now; events follow.
            sendNow(["type": "apps_running", "apps": AppWatcher.running().map { $0.json }])
        }
        #endif
    }

    #if canImport(AppKit)
    private func appEvent(_ e: AppEvent) {
        // Not precious: a detached backend rebuilds from `apps_running` on attach.
        emit(e.json)
    }
    #endif

    // MARK: - ASR context

    /// The weight in force: the operator's, else this input device's latest
    /// `bench-bias` calibration, else the default.
    private func biasWeight() -> (Double, String) {
        if let w = config.sttBiasWeight { return (w, "configured") }
        if let g = graphFormat,
           let w = BiasCalibrationLedger.latestWeight(directory: config.runtimeDirectory,
                                                      profile: BiasCalibrationLedger.profile(of: g),
                                                      device: g.inputDevice) {
            return (w, "calibrated")
        }
        return (AudioDaemonConfig.defaultSttBiasWeight, "default")
    }

    private func applyAsrContext() async {
        guard let all = asrPhrases else { return }
        let (w, basis) = biasWeight()
        asrWeightBasis = basis
        asrReport = await models.stt.setContext(SpeechContext(phrases: Array(all.prefix(config.sttBiasMaxPhrases)),
                                                              weightPerToken: w))
    }

    /// Whether what the turns taught is written for the next boot: only from
    /// the live microphone, only when the session's turns are the speaker's
    /// own (`turnTimingPersist`), and only when it changed.
    static func keepsTurnTiming(_ timing: TurnTiming, mode: Mode, config: AudioDaemonConfig,
                                kept: TurnTiming?) -> Bool {
        mode != .offline && config.turnTimingPersist && timing != kept
    }

    /// A Codable value as a JSON object for a frame, or nil.
    private static func json<T: Encodable>(_ value: T?) -> Any? {
        guard let v = value, let d = try? JSONEncoder().encode(v) else { return nil }
        return try? JSONSerialization.jsonObject(with: d)
    }

    private var asrStatus: [String: Any] {
        var j: [String: Any] = ["max_phrases": config.sttBiasMaxPhrases, "received": asrReceived,
                                "digest": asrDigest ?? NSNull(), "weight_basis": asrWeightBasis,
                                "weight_per_token": biasWeight().0,
                                // The profile a calibration of this input is recorded and found under.
                                "profile": graphFormat.map { BiasCalibrationLedger.profile(of: $0) } ?? NSNull()]
        if let r = asrReport, let d = try? JSONEncoder().encode(r), let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
            j.merge(o) { a, _ in a }
        } else {
            j["active"] = false
            if asrPhrases != nil { j["unsupported"] = true }
        }
        return j
    }

    private func controllerLost(_ why: String) async {
        attached = false
        // Speak nothing the backend can no longer stand behind: what is queued
        // is dropped; the sentence in the air finishes.
        for r in speakQueue { emit(["type": "speech_dropped", "request_id": r.requestId, "reason": "backend_detached"], precious: true) }
        speakQueue.removeAll()
    }

    private func emit(_ json: [String: Any], _ binary: Data = Data(), precious: Bool = false) {
        if attached { sendNow(json, binary) } else {
            outbox.push(json, binary, precious: precious, maxEvents: config.outboxMaxEvents, maxBytes: config.outboxMaxBytes)
        }
    }

    private func sendNow(_ json: [String: Any], _ binary: Data = Data()) {
        // JSON objects are not Sendable; this one is built here, handed over
        // once, and never touched again on this side.
        let s = server, box = Handoff((json, binary))
        s.queue.async { s.controller?.send(box.value.0, binary: box.value.1) }
    }

    private func sendStatus() async {
        var j: [String: Any] = [
            "type": "status", "state": state, "pid": Int(getpid()), "mode": mode == .live ? "live" : "offline",
            "protocol": LinkIdentity.audiod.protocolName,
            "voice": voiceStatus(),
            "models": models.description,
        ]
        if let d = degraded { j["degraded"] = d }
        if let mouth {
            // Whether a stop of Daniel fades or cuts, and why when it cuts.
            let (why, whyPause) = await onControl { (mouth.stopFadeUnavailable, mouth.pauseFadeUnavailable) }
            j["stop_fade"] = ["ms": config.stopFadeMs, "snap_ms": config.stopFadeSnapMs,
                              "fades": why.isEmpty, "reason": why] as [String: Any]
            // Whether a pause for an onset fades and holds his place (then he
            // comes back over `resume_ms`), or pauses the player as a cut.
            j["pause_fade"] = ["ms": config.pauseFadeMs, "snap_ms": config.pauseFadeSnapMs,
                               "resume_ms": config.resumeFadeMs,
                               "fades": whyPause.isEmpty, "reason": whyPause] as [String: Any]
        }
        if let f = graphFormat, let data = try? JSONEncoder().encode(f),
           let o = try? JSONSerialization.jsonObject(with: data) { j["graph"] = o }
        if let e = ears {
            j["preroll"] = await e.preRoll.snapshot
            if let d = try? JSONEncoder().encode(await e.aecStatus), let o = try? JSONSerialization.jsonObject(with: d) {
                j["aec"] = o
            }
            j["tap_alignment_ms"] = await e.tapAlignment * 1000
            if let f = await e.feed {
                j["raw_feed"] = ["state": rawFeedState, "sync": sync.state.rawValue, "lag_ms": f.lagMs, "measured": f.measured,
                                 "baseline_ms": f.baselineMs ?? NSNull()] as [String: Any]
            }
            if let d = try? JSONEncoder().encode(await e.tapProgress), let o = try? JSONSerialization.jsonObject(with: d) {
                j["taps"] = o
            }
            j["turn_timing"] = await e.turnTiming.snapshot(configured: config.turnCompleteProbability)
        }
        if let w = voiceHealth.warmMs { j["warm_ms"] = w }
        if let d = try? JSONEncoder().encode(RealtimeMemory.status), let o = try? JSONSerialization.jsonObject(with: d) {
            j["realtime_memory"] = o
        }
        j["audio_overloads"] = overloadsTotal
        j["asr_context"] = asrStatus
        // "active": what the EARS read turns by (not only what this daemon
        // was sent): the lexicon reaches them on arrival and on every new ears.
        let heard = await ears?.clauseLexicon
        j["turn_lexicon"] = ["digest": turnLexiconDigest ?? NSNull(), "active": heard != nil && heard == turnLexicon,
                             "openers": turnLexicon?.openers.count ?? 0,
                             "head_classes": turnLexicon?.danglingHeads.count ?? 0] as [String: Any]
        if !config.rejected.isEmpty { j["rejected_config"] = config.rejected }
        if attached { sendNow(j) }
    }

    private func voiceStatus() -> [String: Any] {
        let cat = voiceCatalog
        var v: [String: Any] = ["name": config.voiceName, "language": config.voiceLanguage,
                                "installed": cat.variants.map { ["identifier": $0.identifier, "quality": $0.quality] }]
        if let b = cat.best { v["using"] = b.identifier; v["quality"] = b.quality }
        if cat.best?.quality != "premium" { v["install_help"] = VoiceCatalog.installHelp }
        if cat.best == nil { v["missing"] = true }
        v["health"] = Self.json(voiceHealth) ?? NSNull()
        return v
    }

    private func heartbeatLoop() async {
        while !Task.isCancelled {
            try? await Task.sleep(nanoseconds: UInt64(config.heartbeatMs * 1e6))
            if attached { sendNow(["type": "heartbeat", "t": Date().timeIntervalSince1970 * 1000]) }
            await reportOverloads()
            await watchSoftPause()
            await considerRestart()
            // An engine can stop without a configuration-change notification
            // (another app takes the device exclusively, the microphone
            // permission is revoked, the HAL restarts): the graph is checked on
            // the heartbeat, and a stopped one is rebuilt like any interruption.
            if mode == .live, let g = graph, !g.isRunning { await interrupted("engine_stopped") }
        }
    }

    // MARK: - inbound

    func handle(_ f: Wire.Frame) async {
        let j = f.json
        switch f.type {
        case "configure":
            if let c = j["config"] as? [String: Any] { await reconfigure(c) }
        case "speak":
            guard let rid = j["request_id"] as? String, let text = j["text"] as? String,
                  !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                emit(["type": "error", "code": "bad_speak", "message": "speak needs request_id and text"]); return
            }
            guard voiceInstalled else {
                emit(["type": "speech_dropped", "request_id": rid, "reason": "voice_not_installed",
                      "help": VoiceCatalog.installHelp], precious: true); return
            }
            // While the graph is still starting the sentence waits (bounded by
            // its age, like any queued sentence); once the graph is known to be
            // unavailable it is dropped, honestly.
            guard mouth != nil || (degraded == nil && state == "starting") else {
                emit(["type": "speech_dropped", "request_id": rid, "reason": "audio_unavailable",
                      "detail": degraded ?? state], precious: true); return
            }
            speakQueue.append(SpeakRequest(requestId: rid, text: text, arrived: HostClock.now))
            await pumpSpeech()
        case "cue":
            guard let rid = j["request_id"] as? String, !rid.isEmpty else {
                emit(["type": "error", "code": "bad_cue", "message": "cue needs request_id"]); return
            }
            // A cue says "heard" NOW. Behind a line, over the user, or with
            // no way to play, it would say it late or not at all: dropped.
            let busy: Bool
            if let mouth { busy = await onControl { mouth.currentRequestId != nil } } else { busy = false }
            let why = mouth == nil ? "audio_unavailable"
                : userFloor ? "user_holds_floor"
                : (busy || speaking || !speakQueue.isEmpty) ? "speaking" : ""
            guard why.isEmpty else {
                emit(["type": "cue_dropped", "request_id": rid, "reason": why], precious: true); return
            }
            speakQueue.append(SpeakRequest(requestId: rid, text: "", arrived: HostClock.now, cue: true))
            await pumpSpeech()
        case "stop":
            await stopSpeech(reason: (j["reason"] as? String) ?? "backend_stop", requestId: j["request_id"] as? String)
        case "barge_in_verdict":
            guard let id = j["barge_id"] as? String, let decision = j["decision"] as? String,
                  ["stop", "resume"].contains(decision) else {
                emit(["type": "error", "code": "bad_barge_in_verdict",
                      "message": "barge_in_verdict needs barge_id and decision: stop|resume"]); return
            }
            await verdict(bargeId: id, decision: decision, speaker: (j["speaker"] as? String) ?? "unknown")
        case "audio_restart_reply":
            guard let id = j["ask_id"] as? String, let quiet = j["quiet"] as? Bool else {
                emit(["type": "error", "code": "bad_audio_restart_reply",
                      "message": "audio_restart_reply needs ask_id and quiet: true|false"]); return
            }
            await restartAnswered(askId: id, quiet: quiet)
        case "asr_context":
            // The backend's ranked phrases (backend/voice/asr_context.py). The
            // whole list replaces the last; it applies from the next onset.
            guard let raw = j["phrases"] as? [Any] else {
                emit(["type": "error", "code": "bad_asr_context", "message": "asr_context needs phrases: [string]"]); return
            }
            let phrases = raw.compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
            asrPhrases = phrases
            asrReceived = phrases.count
            asrDigest = j["digest"] as? String
            await applyAsrContext()
            await sendStatus()
        case "turn_lexicon":
            // The words a turn's completeness is read by. The whole lexicon
            // replaces the last; it applies from the ears' next decision.
            guard let raw = j["lexicon"], JSONSerialization.isValidJSONObject(raw),
                  let data = try? JSONSerialization.data(withJSONObject: raw),
                  let lexicon = try? JSONDecoder().decode(ClauseLexicon.self, from: data),
                  ClauseJudge(lexicon) != nil else {
                emit(["type": "error", "code": "bad_turn_lexicon",
                      "message": "turn_lexicon needs a \(ClauseLexicon.schemaName) lexicon"]); return
            }
            turnLexicon = lexicon
            turnLexiconDigest = j["digest"] as? String
            await ears?.setClauseLexicon(lexicon)
            await sendStatus()
        case "ping":
            emit(["type": "pong", "t": j["t"] ?? 0])
        case "status":
            await sendStatus()
        case "test_inject_speech" where mode == .offline:
            // The offline harness's user: a voiced burst in the simulated room,
            // starting now. Refused in a live daemon (the case does not match).
            guard let g = offline else { return }
            let seconds = (j["seconds"] as? Double) ?? 1.0
            let amp = Float((j["amplitude"] as? Double) ?? 0.1)
            await onControl {
                let a = g.currentFrame
                g.voice = BurstVoice(startFrame: a, endFrame: a + Int64(seconds * g.rate), amplitude: amp)
            }
        case "shutdown":
            await shutdown(reason: (j["reason"] as? String) ?? "requested")
            exit(0)
        default:
            emit(["type": "error", "code": "unknown_type", "message": f.type])
        }
    }

    // MARK: - speech

    private func pumpSpeech() async {
        guard !speaking else { return }
        speaking = true
        defer { speaking = false }
        while !speakQueue.isEmpty, let mouth {
            // Daniel never starts over the user: while they hold the floor the
            // line waits (said once), and goes when their utterance ends -- or
            // is dropped as stale like any line, if it waits too long.
            if userFloor {
                if let next = speakQueue.first, waitingForFloor != next.requestId {
                    waitingForFloor = next.requestId
                    emit(["type": "speech_waiting", "request_id": next.requestId, "reason": "user_holds_floor"],
                         precious: true)
                }
                return
            }
            let r = speakQueue.removeFirst()
            let age = HostClock.seconds(from: r.arrived, to: HostClock.now) * 1000
            if r.cue {
                await playCue(r, ageMs: age, mouth: mouth)
                continue
            }
            if age > config.speechMaxAgeMs {
                emit(["type": "speech_dropped", "request_id": r.requestId, "reason": "stale", "age_ms": age], precious: true)
                continue
            }
            await speak(r, through: mouth)
        }
    }

    /// One line, rendered into the mouth piece by piece; the voice's health
    /// is told how it went.
    private func speak(_ r: SpeakRequest, through mouth: Mouth) async {
        let track = await onControl { mouth.enqueue(requestId: r.requestId, text: r.text) }
        var failure: String?
        for await piece in await renderer.render(r.text) {
            switch piece {
            case .format(let fmt):
                voiceFormat = fmt
                let ok: Bool = await onControl { (try? mouth.add(format: fmt, to: track)) != nil }
                if !ok { emit(["type": "error", "code": "format", "message": "player rejected \(fmt)"]) }
            case .buffer(let b, let renderedAt): await onControl { mouth.add(buffer: b, to: track, renderedAt: renderedAt) }
            case .word(let w): await onControl { mouth.add(word: w, to: track) }
            case .done: await onControl { mouth.finishRender(track) }
            case .failed(let why):
                failure = why
                await onControl { mouth.drop(track, reason: why) }       // which reports it
            }
        }
        await voiceRendered(failure: failure)
    }

    /// New settings from the backend, to everything that reads them.
    private func reconfigure(_ c: [String: Any]) async {
        var o: [String: String] = [:]
        for (k, v) in c { o[k] = "\(v)" }
        config = config.applying(overrides: o)
        sync.settings = config.audioSync
        await ears?.update(config: config)
        await renderer.update(policy: config.renderCompletion)
        if asrPhrases != nil { await applyAsrContext() }
        await sendStatus()
    }

    /// Play one cue through the mouth (CueTone), in the voice's own format.
    private func playCue(_ r: SpeakRequest, ageMs: Double, mouth: Mouth) async {
        func dropped(_ why: String) { emit(["type": "cue_dropped", "request_id": r.requestId, "reason": why], precious: true) }
        guard ageMs <= config.cueMaxAgeMs else { dropped("stale"); return }
        guard let fmt = voiceFormat ?? AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1),
              let pulse = CueTone.buffer(format: fmt, frequencyHz: config.cueFrequencyHz, milliseconds: config.cueMs,
                                         levelDb: config.cueLevelDb) else { dropped("format"); return }
        cueIds.insert(r.requestId)
        let played: Bool = await onControl {
            let track = mouth.enqueue(requestId: r.requestId, text: "")
            guard (try? mouth.add(format: fmt, to: track)) != nil else { return false }
            mouth.add(buffer: pulse, to: track)
            mouth.finishRender(track)
            return true
        }
        if !played {
            cueIds.remove(r.requestId)
            dropped("format")
        }
    }

    /// Is what the mouth is playing now a cue (not a line)?
    private func cuePlaying() async -> Bool {
        guard let mouth, !cueIds.isEmpty else { return false }
        let current = await onControl { mouth.currentRequestId }
        return current.map { cueIds.contains($0) } ?? false
    }

    private func stopSpeech(reason: String, requestId: String?) async {
        guard let mouth else { return }
        let t0 = HostClock.now
        if let rid = requestId {
            for event in Self.withdraw(rid, from: &speakQueue, reason: reason) { emit(event, precious: true) }
            if waitingForFloor == rid { waitingForFloor = nil }
            let current = await onControl { mouth.currentRequestId }
            guard current == rid else { return }
        } else {
            speakQueue.removeAll()
        }
        let cue = await cuePlaying()
        let report = await onControl { mouth.stop(reason: reason, requestedAt: t0) }
        await renderer.cancel()
        if cue {
            // Only a cue was playing: no line was stopped, and none is reported as one.
            for rid in cueIds { emit(["type": "cue_dropped", "request_id": rid, "reason": reason], precious: true) }
            cueIds.removeAll()
            return
        }
        emit(["type": "speech_stopped"].merging(Self.encode(report)) { a, _ in a }, precious: true)
    }

    private func mouthEvent(_ e: MouthEvent) async {
        switch e {
        case .started(let rid) where cueIds.contains(rid): break       // a cue is not a line that started
        case .finished(let rid, let q) where cueIds.contains(rid):
            cueIds.remove(rid)
            emit(["type": "cue_played", "request_id": rid, "played_ms": q.playedMs], precious: true)
        case .dropped(let rid, let why) where cueIds.contains(rid):
            cueIds.remove(rid)
            emit(["type": "cue_dropped", "request_id": rid, "reason": why], precious: true)
        case .started(let rid):
            emit(["type": "speech_started", "request_id": rid], precious: true)
            noted("voice_started")
            await ears?.probeEcho(from: HostClock.now)
        case .finished(let rid, let q):
            let cushion = await onControl { [weak mouth] in (mouth?.cushionSeconds ?? 0) * 1000 }
            emit(["type": "speech_finished", "request_id": rid, "playback_gaps": q.gaps,
                  "playback_gap_ms": q.gapMs, "played_ms": q.playedMs, "cushion_ms": cushion,
                  "playback_gap_queued_ms": q.gapQueuedMs, "playback_gap_render_ms": q.gapRenderMs,
                  "playback_queue_wait_max_ms": q.queueWaitMaxMs], precious: true)
        case .dropped(let rid, let why): emit(["type": "speech_dropped", "request_id": rid, "reason": why], precious: true)
        case .stopped: break                       // reported by whoever stopped it
        }
    }

    // MARK: - ears + barge-in

    private func ear(_ e: EarEvent) async {
        switch e {
        case .speechStart(let s):
            var j: [String: Any] = ["type": "speech_start", "utterance_id": s.utteranceId,
                                    "during_playback": s.duringPlayback,
                                    "preroll_ms": s.preRollMs, "onset_delay_ms": s.onsetDelayMs ?? NSNull()]
            if let d = s.doubleTalk { j["doubletalk"] = Self.encode(d) }
            if let c = s.continues { j["continues"] = c }
            emit(j)
            guard s.duringPlayback else { break }
            // The user, decided from the signal — or the onset was analysed
            // before Daniel was audible, so it cannot be his echo: he stops
            // NOW. (`verified` onsets were stopped by their verdict; `listen`
            // means barge-in is disabled.)
            switch s.doubleTalk?.action {
            case "stop": await bargeIn(s, decidedBy: "doubletalk")
            case nil: await bargeIn(s, decidedBy: "onset_before_playback")
            default: break
            }
        case .doubleTalk(let d):
            emit(["type": "doubletalk"].merging(Self.encode(d)) { a, _ in a })
        case .candidate(let c):
            await proposeBargeIn(c)
        case .softPause(let p):
            await softPause(p)
        case .softResume(let id, let reason):
            await softResume(id: id, reason: reason)
        case .processedSample(let v):
            emit(["type": "voice_sample_processed", "utterance_id": v.utteranceId, "tap": "processed",
                  "format": "f32le", "sample_rate": 16_000, "samples": v.processed16k.count,
                  "overlapped_playback": v.overlappedPlayback], PCM.data(v.processed16k), precious: true)
        case .partial(let id, let text):
            emit(["type": "transcript_partial", "utterance_id": id, "text": text])
        case .floor(let held):
            userFloor = held
            if !held {
                waitingForFloor = nil
                await pumpSpeech()                          // a line that waited for them goes now
            }
        case .turnEnd(let t):
            // How long ago the user stopped speaking, as this message leaves:
            // the wait they perceive, on the audio's own clock. The backend
            // used to infer it from speech_ms against when it heard
            // speech_started -- two different origins (the pre-roll), and
            // most turns came out negative ("unmeasured").
            let now = HostClock.now
            let ago: (UInt64?) -> Any = { h in h.map { HostClock.seconds(from: $0, to: now) * 1000 } ?? NSNull() }
            // What decided it travels with the turn (the daemon serves one
            // controller, so its `status` cannot be asked from outside), and
            // what the speaker has taught is kept for the next boot.
            let timing = await ears?.turnTiming
            if let timing, Self.keepsTurnTiming(timing, mode: mode, config: config, kept: turnTimingKept),
               TurnTimingStore.save(timing, directory: config.runtimeDirectory) { turnTimingKept = timing }
            emit(["type": "turn_end", "utterance_id": t.utteranceId, "text": t.text, "speech_ms": t.speechMs,
                  "reason": t.reason, "turn_probability": t.turnProbability ?? NSNull(),
                  "turn_timing": timing?.snapshot(configured: config.turnCompleteProbability) ?? [:],
                  "overlapped_playback": t.overlappedPlayback, "continues": t.continues ?? NSNull(),
                  "voiced_ms": t.voicedMs ?? NSNull(), "endpoint_wait_ms": t.endpointWaitMs ?? NSNull(),
                  "floor": t.floor ?? NSNull(),
                  "bias": Self.json(t.bias) ?? NSNull(),
                  "recognition": Self.json(t.recognition) ?? NSNull(),
                  "acoustics": Self.json(t.acoustics) ?? NSNull(),
                  "ended_ago_ms": ago(t.speechEndedHost), "finalize_ms": ago(t.decidedHost)], precious: true)
        case .voiceSample(let v):
            let alignMs = ((await ears?.tapAlignment) ?? 0) * 1000
            var c: Any = [:]
            if let d = try? JSONEncoder().encode(v.contamination), let o = try? JSONSerialization.jsonObject(with: d) { c = o }
            emit(["type": "voice_sample", "utterance_id": v.utteranceId, "tap": "raw", "format": "f32le",
                  "sample_rate": 16_000, "samples": v.raw16k.count, "contamination": c,
                  "clean_from_sample": v.cleanFrom,
                  "clean_ms": Double(v.raw16k.count - v.cleanFrom) / 16.0,
                  "tap_alignment_ms": alignMs,
                  "tap_skew_ms": v.tapSkewMs ?? NSNull(), "voiced_spans": v.voicedSpans,
                  "acoustics": Self.json(v.acoustics) ?? NSNull()],
                 PCM.data(v.raw16k), precious: true)
        case .tapAlignment(let a):
            if !rawRestarting, a.fault == nil { rawFeedState = "ok" }                 // in step (again)
            // Numbers only: no audio, no words. The route is device UIDs and transports.
            emit(["type": "tap_alignment", "route": a.route, "alignment_ms": a.alignmentMs,
                  "baseline_ms": a.baselineMs ?? NSNull(), "residual_ms": a.residualMs ?? NSNull(),
                  "psr": a.psr ?? NSNull(), "prior_ms": a.priorMs,
                  "raw": Self.json(a.raw) ?? NSNull(), "processed": Self.json(a.processed) ?? NSNull()])
            measured(a)
        case .echoArrival(let a):
            evidence.note("echo_arrival", numbers: a.numbers, at: HostClock.now)
            if let j = Self.json(a) as? [String: Any] { emit(["type": "echo_arrival"].merging(j) { x, _ in x }) }
        case .voiceSampleMissing(let m):
            emit(["type": "voice_sample_missing", "utterance_id": m.utteranceId, "reason": m.reason,
                  "lost_frames": m.lostFrames, "raw_behind_ms": m.rawBehindMs ?? NSNull(),
                  "read_lag_ms": m.readLagMs ?? NSNull(), "ring_s": m.ringSeconds ?? NSNull()], precious: true)
        case .gap(let lost):
            emit(["type": "capture_gap", "lost_frames": lost])
        case .rawTapStalled(let st):
            emit(["type": "raw_tap_stalled", "trails_ms": st.trailsMs ?? NSNull(), "silent_ms": st.silentMs ?? NSNull(),
                  "allowance_ms": st.allowanceMs,
                  "raw_frames": st.rawFrames, "processed_frames": st.processedFrames], precious: true)
            await askForRawRestart("stalled", ["silent_ms": st.silentMs ?? NSNull()])
        case .aec:
            await sendStatus()
        }
    }

    private func noteOverload(_ side: String) {
        overloadsPending[side, default: 0] += 1
        overloadsTotal[side, default: 0] += 1
        noted("overload", side)
    }

    private func noted(_ kind: String, _ detail: String = "") { evidence.note(kind, detail, at: HostClock.now) }

    /// The overloads since the last report, once per heartbeat (never one
    /// message per overload: under memory pressure they come in bursts).
    private func reportOverloads() async {
        guard !overloadsPending.isEmpty else { return }
        let pending = overloadsPending
        overloadsPending = [:]
        var speaking = false
        if let m = mouth { speaking = await onControl { m.currentRequestId != nil } }
        emit(["type": "audio_overload", "since_last": pending, "total": overloadsTotal,
              "window_ms": config.heartbeatMs, "while_speaking": speaking,
              "input_device": graphFormat?.inputDevice ?? NSNull(),
              "output_device": graphFormat?.outputDevice ?? NSNull()], precious: true)
    }

    // MARK: - a feed that fell behind: both clients

    /// One turn's delay: the step it shows, if any, and what follows from it.
    @discardableResult
    func measured(_ a: TapAlignmentReport) -> FeedSync.Outcome? {
        if a.residualMs != nil, let step = evidence.measured(a.alignmentMs, at: HostClock.now) { emit(step.frame, precious: true) }
        let was = sync.state
        let limit = config.rawFeed.policy(transport: graphFormat?.inputTransport ?? "",
                                          maxDriftMs: config.audioSync.restartBothThresholdMs).transportMaxMs
        let outcome = sync.observe(a, transportMaxMs: limit)
        var numbers: [String: Any] = ["lag_ms": a.alignmentMs, "baseline_ms": a.baselineMs ?? NSNull()]
        switch outcome {
        case .cleared(let before): numbers["before_ms"] = before; sayRawFeed("cleared", "restarted_both", numbers)
        case .persisted(let before): numbers["before_ms"] = before; sayRawFeed("followed", "restart_did_not_help", numbers)
        case nil:
            guard was != .restartPending, sync.state == .restartPending, let f = a.fault else { break }
            numbers["limit_ms"] = f.limitMs
            sayRawFeed("restart_pending", f.reason.rawValue, numbers)
        }
        return outcome
    }

    /// What this daemon knows of whether the microphone may be let go of now.
    func restartMoment() async -> QuietMoment {
        let line: Bool
        if let mouth { line = await onControl { mouth.currentRequestId != nil || mouth.isPaused } } else { line = false }
        let heard = await ears?.quietSeconds()
        return QuietMoment(heardAgoS: heard, line: line, queued: speaking || !speakQueue.isEmpty,
                           onset: softPaused != nil || !pendingBarge.isEmpty, floor: userFloor)
    }

    private var mayRestartBoth: Bool {
        !stopped && !rawRestarting && sync.state == .restartPending && (restartHeldUntil.map { HostClock.now >= $0 } ?? true)
    }

    /// A pending restart, looked at on every heartbeat: made in a quiet moment
    /// only, and with a backend there only on its word.
    func considerRestart() async {
        if attached { await askRestart() } else if await quietEnough() { startRestart() }
    }

    private func quietEnough() async -> Bool {
        guard mayRestartBoth else { return false }
        pendingBarge = pendingBarge.filter { HostClock.seconds(from: $0.value.at, to: HostClock.now) * 1000 <= config.bargeInVerdictCapMs }
        return await restartMoment().blockedBy(minQuietS: config.audioSync.minQuietBeforeRestartS) == nil && mayRestartBoth
    }

    /// Ask the backend, which alone knows of a command, a check or a follow-up
    /// under way. Unanswered, or told no, nothing happens until the next heartbeat.
    @discardableResult
    func askRestart() async -> String? {
        guard await quietEnough() else { return nil }
        let id = UUID().uuidString
        restartAsk = id
        emit(["type": "audio_restart_ask", "ask_id": id])
        return id
    }

    func restartAnswered(askId: String, quiet: Bool) async {
        guard askId == restartAsk else { return }                                    // an older question's answer
        restartAsk = nil
        if quiet, await quietEnough() { startRestart() }
    }

    /// Within the breaker's bounds, which the raw feed's own restarts share.
    private func startRestart() {
        switch rawBreaker.ask(HostClock.seconds(ofTicks: HostClock.now)) {
        case .go:
            if sync.begin() { tasks.append(Task { [weak self] in await self?.restartBoth() }) }
        case .wait(let s): holdRestart("waiting", s)
        case .degraded(let s): holdRestart("degraded", s)
        }
    }

    private func holdRestart(_ state: String, _ seconds: Double) {
        restartHeldUntil = HostClock.add(seconds: seconds, to: HostClock.now)
        sayRawFeed(state, "restart_both", ["retry_in_ms": seconds * 1000])
    }

    /// Let go of both microphone clients, leave macOS `teardown_settle_ms`
    /// with neither, and build new ones. A line that comes meanwhile waits for
    /// them; whether it helped, the next turn says.
    private func restartBoth() async {
        let began = HostClock.now, settle = config.audioSync.teardownSettleMs / 1000
        sayRawFeed("restarting_both", "behind")
        noted("both_restarted")
        state = "starting"
        let engines = await letGo()
        // Gone first: the settle time is for a device nobody here holds.
        while !engines.gone, HostClock.seconds(from: began, to: HostClock.now) < settle { await pause(0.01) }
        let released = engines.gone
        await pause(settle)
        let open = mode == .live ? AudioDevices.defaultDevice(input: true).flatMap(AudioDevices.inUse) : nil
        sync.rebuilt()
        await buildGraph()
        let report = RestartReport(enginesReleased: released, microphoneStillOpen: open,
                                   awayMs: HostClock.seconds(from: began, to: HostClock.now) * 1000)
        lastRestart = report
        sayRawFeed("verifying", "restarted_both", ["engines_released": released, "microphone_still_open": open ?? NSNull(),
                                                   "away_ms": report.awayMs])
    }

    private func pause(_ seconds: Double) async { try? await Task.sleep(nanoseconds: UInt64(seconds * 1e9)) }

    // MARK: - a feed that stopped: the raw client

    /// The one way to a stopped raw feed's restart. Past the breaker's bounds none is
    /// made: the voice samples are missing or late, turns go on without them,
    /// and it is asked for again when it may be made.
    private func askForRawRestart(_ reason: String, _ measured: [String: Any]) async {
        guard mode == .live, !rawRestarting else { return }
        switch rawBreaker.ask(HostClock.seconds(ofTicks: HostClock.now)) {
        case .go:
            sayRawFeed("restarting", reason, measured)
            await restartRawTap()
        case .wait(let s): askLater("waiting", reason, measured, seconds: s)
        case .degraded(let s): askLater("degraded", reason, measured, seconds: s)
        }
    }

    private func askLater(_ state: String, _ reason: String, _ measured: [String: Any], seconds: Double) {
        sayRawFeed(state, reason, measured.merging(["retry_in_ms": seconds * 1000]) { a, _ in a })
        tasks.append(Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(seconds * 1e9))
            await self?.ears?.askForRawFeedAgain()
        })
    }

    private func sayRawFeed(_ state: String, _ reason: String, _ measured: [String: Any] = [:]) {
        rawFeedState = state
        emit(["type": "raw_feed", "state": state, "reason": reason].merging(measured) { a, _ in a }, precious: true)
    }

    /// Warm restart of a starved raw tap: only the raw engine is rebuilt (on
    /// the audio-control queue, off this actor's critical path), its new ring
    /// handed to the ears; capture, STT and Daniel carry on. Single-flight. A
    /// restart that fails -- the hardware mid-transition, an AirPods route
    /// still settling -- is retried with the daemon's backoff until it holds
    /// or the whole graph is rebuilt (which resets this).
    private func restartRawTap() async {
        guard !stopped, !rawRestarting, mode == .live, let g = graph, let e = ears else { return }
        rawRestarting = true
        defer { rawRestarting = false }
        let cfg = config
        let built: Result<CaptureRing, Error> = await onControl { Result { try g.restartRaw(config: cfg).ring } }
        guard graph === g, ears === e else { return }        // the graph was rebuilt meanwhile
        switch built {
        case .success(let ring):
            await e.replaceRaw(ring)
            evidence.newFeed()
            noted("raw_restarted")
            rawRestartAttempt = 0
            rawFeedState = "ok"
            if let f = g.format { graphFormat = f }
            emit(["type": "raw_tap_restarted", "raw_rate": ring.sampleRate,
                  "input_device": g.format?.inputDevice ?? NSNull()], precious: true)
            await sendStatus()
        case .failure(let err):
            rawRestartAttempt += 1
            let wait = backoffSeconds(attempt: rawRestartAttempt)
            emit(["type": "raw_tap_restart_failed", "error": String(describing: err), "attempt": rawRestartAttempt,
                  "retry_in_ms": wait * 1000], precious: true)
            tasks.append(Task { [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(wait * 1e9))
                await self?.restartRawTap()
            })
        }
    }

    /// The user talked over Daniel: he stops NOW (stopping is safe and
    /// reversible — the backend can always say more), the heard position is
    /// reported, and the onset audio goes to the backend's fast speaker match.
    /// That verdict decides only whether the user's speech becomes a new turn;
    /// it never brings Daniel back.
    private func bargeIn(_ s: SpeechStart, decidedBy: String) async {
        let bargeId = UUID().uuidString
        guard let report = await silence(utteranceId: s.utteranceId, bargeId: bargeId, decidedBy: decidedBy) else { return }
        if config.bargeInSpeakerCheck {
            emit(["type": "barge_in_candidate", "barge_id": bargeId, "request_id": report.heard?.requestId ?? "",
                  "utterance_id": s.utteranceId, "format": "f32le", "sample_rate": 16_000, "tap": "processed",
                  "stop": "done"],
                 PCM.data(s.onsetAudio), precious: true)
        }
    }

    /// Stop Daniel for a barge-in and report what was heard. nil when nothing
    /// was stopped (disabled, cooling down, or he had already finished).
    private func silence(utteranceId: String, bargeId: String, decidedBy: String) async -> StopReport? {
        guard config.bargeInEnabled, let mouth else { return nil }
        // A twentieth of a second of tone is not a line the user can talk
        // over: it plays out, and nothing is reported as interrupted.
        if await cuePlaying() { return nil }
        let now = HostClock.now
        if lastBarge != 0, HostClock.seconds(from: lastBarge, to: now) * 1000 < config.bargeInCooldownMs { return nil }
        let t0 = HostClock.now
        let report: StopReport? = await onControl { () -> StopReport? in
            // Paused for this onset counts: he is silent, but not stopped.
            guard mouth.isAudible || mouth.isPaused, mouth.currentRequestId != nil else { return nil }
            return mouth.stop(reason: "barge_in", requestedAt: t0)
        }
        softPaused = nil
        guard let report else { return nil }
        lastBarge = now
        speakQueue.removeAll()
        await renderer.cancel()
        var j: [String: Any] = ["type": "barge_in", "barge_id": bargeId, "utterance_id": utteranceId,
                                "decided_by": decidedBy,
                                "silenced_latency_ms": HostClock.seconds(from: t0, to: HostClock.now) * 1000]
        j.merge(Self.encode(report)) { a, _ in a }
        emit(j, precious: true)
        return report
    }

    /// An onset during playback the signal could not decide (DoubleTalk.swift),
    /// held by the ears: Daniel keeps speaking, and the onset audio goes to
    /// the speaker match with `stop: "pending"`. The backend answers
    /// `barge_in_verdict`; the candidate's id is also its utterance's id.
    private func proposeBargeIn(_ c: BargeCandidate) async {
        guard let mouth else { return }
        if await cuePlaying() { return }                       // a cue is not a line to interrupt
        let now = HostClock.now
        pendingBarge = pendingBarge.filter { HostClock.seconds(from: $0.value.at, to: now) * 1000 <= config.bargeInVerdictCapMs }
        pendingBarge[c.id] = PendingBarge(utteranceId: c.id, at: now)
        let rid: String = await onControl { mouth.currentRequestId ?? "" }
        emit(["type": "barge_in_candidate", "barge_id": c.id, "request_id": rid, "utterance_id": c.id,
              "format": "f32le", "sample_rate": 16_000, "tap": "processed", "stop": "pending",
              "paused": c.paused,
              "verdict_cap_ms": config.bargeInVerdictCapMs, "doubletalk": Self.encode(c.decision)],
             PCM.data(c.onsetAudio), precious: true)
    }

    /// An edge (Ears): pause Daniel NOW. Reversible — his timeline, queue and
    /// render are kept — so it may act on fast evidence. Reported either way
    /// (`paused: false` when he was not audible any more).
    private func softPause(_ p: SoftPause) async {
        guard config.bargeInEnabled, let mouth else { return }
        if await cuePlaying() { return }                       // nor one to hold
        pendingBarge.removeAll()                               // a hold he spoke through is superseded
        let t0 = HostClock.now
        let (rid, fadeMs): (String?, Double) = await onControl { () -> (String?, Double) in
            guard mouth.isAudible, !mouth.isPaused, let rid = mouth.currentRequestId else { return (nil, 0) }
            return (rid, mouth.pause())
        }
        if rid != nil { softPaused = (p.id, t0) }
        emit(["type": "soft_pause", "edge_id": p.id, "request_id": rid ?? "", "paused": rid != nil,
              "pause_fade_ms": fadeMs,
              "pause_latency_ms": HostClock.seconds(from: t0, to: HostClock.now) * 1000,
              "doubletalk": Self.encode(p.decision)], precious: true)
    }

    /// The pause ends without a stop: Daniel goes on from where he paused.
    private func softResume(id: String, reason: String) async {
        pendingBarge.removeValue(forKey: id)
        guard let mouth else { return }
        let (resumed, fadeMs): (Bool, Double) = await onControl { () -> (Bool, Double) in
            guard mouth.isPaused else { return (false, 0) }
            return (true, mouth.resume())
        }
        let pausedMs = softPaused.map { HostClock.seconds(from: $0.at, to: HostClock.now) * 1000 }
        softPaused = nil
        emit(["type": "soft_resume", "edge_id": id, "reason": reason, "resumed": resumed,
              "resume_fade_ms": fadeMs,
              "paused_ms": pausedMs ?? NSNull()], precious: true)
    }

    /// Nothing may leave Daniel paused: a pause older than the verdict bound
    /// twice over (the ears' own bounds are one each) is resumed here.
    private func watchSoftPause() async {
        guard let s = softPaused,
              HostClock.seconds(from: s.at, to: HostClock.now) * 1000 > 2 * config.bargeInVerdictCapMs else { return }
        await softResume(id: s.id, reason: "watchdog")
    }

    /// The backend's speaker-match verdict on a pending barge-in. "stop": the
    /// owner — Daniel stops now and the held onset becomes an utterance.
    /// "resume": the onset is dropped. `speaker` says what the match heard
    /// (`owner` | `other` | `unknown`; absent from an older backend: unknown):
    /// only `other` — clearly not the owner — lets the windows measured
    /// meanwhile teach the echo path. A match that could not tell is not
    /// evidence that the user was silent.
    private func verdict(bargeId: String, decision: String, speaker: String) async {
        guard let p = pendingBarge.removeValue(forKey: bargeId) else {
            emit(["type": "error", "code": "unknown_barge_in", "message": "no pending barge-in \(bargeId)"]); return
        }
        let ageMs = HostClock.seconds(from: p.at, to: HostClock.now) * 1000
        // A late "stop" would cut whatever Daniel is saying NOW, which the
        // user did not talk over.
        guard decision == "stop", ageMs <= config.bargeInVerdictCapMs else {
            await ears?.release(candidate: bargeId, notOwner: decision == "resume" && speaker == "other")
            if decision == "stop" {
                emit(["type": "error", "code": "stale_barge_in_verdict",
                      "message": "verdict for \(bargeId) arrived after \(Int(ageMs)) ms (cap \(Int(config.bargeInVerdictCapMs)) ms)"])
            }
            return
        }
        _ = await silence(utteranceId: p.utteranceId, bargeId: bargeId, decidedBy: "speaker_match")
        await ears?.confirm(candidate: bargeId)
    }

    static func encode(_ d: DoubleTalkDecision) -> [String: Any] {
        guard let data = try? JSONEncoder().encode(d),
              let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [:] }
        return o
    }

    static func encode(_ r: StopReport) -> [String: Any] {
        // Every field the report carries (its CodingKeys): a figure left out
        // here is one the voice loop never hears (2026-11-17: `stop_fade_ms`,
        // so every stop was logged "was cut").
        var j: [String: Any] = ["reason": r.reason, "stop_latency_ms": r.stopLatencyMs,
                                "output_latency_ms": r.outputLatencyMs, "dropped_queued": r.droppedQueued,
                                "stop_fade_ms": r.stopFadeMs, "silenced_by": r.silencedBy.rawValue,
                                "pause_fade_ms": r.pauseFadeMs]
        if let h = r.heard {
            j["request_id"] = h.requestId
            j["heard_char_range"] = [0, h.heardCharEnd]
            j["heard_text"] = h.heardText
            j["word_index"] = h.wordIndex ?? NSNull()
            j["complete_word_index"] = h.completeWordIndex ?? NSNull()
            j["total_chars"] = h.totalChars
        }
        return j
    }

    /// Withdraw `requestId`'s lines still waiting in `queue` -- for the
    /// floor, or behind another line: none of them began. Each is reported
    /// (`speech_stopped` with `queued`, a cue `cue_dropped`): its sender
    /// counted it as handed over and waits for its end. Before 2026-11-30 a
    /// stop removed it in silence, and the sender waited for ever.
    static func withdraw(_ requestId: String, from queue: inout [SpeakRequest], reason: String) -> [[String: Any]] {
        let gone = queue.filter { $0.requestId == requestId }
        queue.removeAll { $0.requestId == requestId }
        return gone.map { r in
            r.cue ? ["type": "cue_dropped", "request_id": r.requestId, "reason": reason]
                  : ["type": "speech_stopped", "request_id": r.requestId, "reason": reason, "queued": true]
        }
    }

    // test seams
    public func testSpeak(requestId: String, text: String) async {
        speakQueue.append(SpeakRequest(requestId: requestId, text: text, arrived: HostClock.now))
        await pumpSpeech()
    }
}

/// A value handed to another queue exactly once.
struct Handoff<T>: @unchecked Sendable {
    let value: T
    init(_ v: T) { value = v }
}

/// Daniel's reference for the ears, read from the mouth on the control queue.
struct MouthReference: EchoReferenceProvider {
    let mouth: Mouth

    func isAudible() async -> Bool {
        await withCheckedContinuation { k in mouth.queue.async { k.resume(returning: mouth.isAudible) } }
    }

    func audible(since hostStart: UInt64) async -> Bool {
        await withCheckedContinuation { k in mouth.queue.async { k.resume(returning: mouth.audible(since: hostStart)) } }
    }

    func referenceTrace(hostStart: UInt64) async -> ReferenceTrace? {
        await withCheckedContinuation { k in mouth.queue.async { k.resume(returning: mouth.referenceTrace(hostStart: hostStart)) } }
    }

    func reference(hostStart: UInt64, frames: Int, rate: Double) async -> (samples: [Float], overlapMs: Double) {
        let m = mouth
        // Chunks of one render quantum at most: the anchor history's own resolution.
        let got: ([Float], Double, Int) = await withCheckedContinuation { k in
            m.queue.async {
                k.resume(returning: m.reference(hostStart: hostStart, seconds: Double(frames) / rate, chunkSeconds: 0.005))
            }
        }
        let (s, r, active) = got
        guard r > 0, active > 0 else { return ([Float](repeating: 0, count: frames), 0) }
        var out = Resampler.convert(s, from: r, to: rate)
        if out.count < frames { out += [Float](repeating: 0, count: frames - out.count) }
        return (Array(out.prefix(frames)), Double(active) / r * 1000)
    }
}
