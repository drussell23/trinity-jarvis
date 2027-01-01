//
//  EarsRawFeed.swift
//  JARVISAudio
//
//  The ears' use of the raw feed: cutting a turn's voice sample from it,
//  and finding the turn in it again however far behind it is. The judgements are
//  `RawFeed.swift`'s and `AudioSync.swift`'s.
//
//  Everything here runs on the ears' own timeline or off the actor; nothing
//  waits on a clock, and nothing is written to disk.

import Foundation

extension Ears {
    enum RawSample { case sample(VoiceSample), missing(VoiceSampleMissing), behind(ms: Double) }

    /// Something heard or played, to find in a feed once that has delivered far enough past it.
    struct RawProbe {
        var startHost: UInt64
        var endHost: UInt64
        var reference: [Float]
    }

    /// A stretch of the raw feed, and the host time asked for its first frame.
    private struct RawSpan { var host: UInt64; var from: Int64; var audio: [Float] }
    private enum RawRead { case span(RawSpan), none(RawSample) }

    // MARK: - the feed

    /// Measure this route's raw feed from here on (`transport` picks its
    /// bound). `priorSeconds` (the taps' reported latencies apart) is only
    /// reported: Core Audio does not know the voice-processing unit's delay.
    /// `expecting` (ms): after a restart of both clients, the delays the first
    /// turn may be at; it is cut once it has been found, and by neither before.
    public func configureRawFeed(route: String, transport: String, priorSeconds: Double, expecting: [Double] = []) {
        feedRoute = route
        feedTransport = transport
        feedPriorMs = priorSeconds * 1000
        feed = newTracker()
        startFeed()
        expectedMs = expecting
    }

    private func newTracker() -> RawFeedTracker {
        RawFeedTracker(policy: config.rawFeed.policy(transport: feedTransport, maxDriftMs: config.audioSync.restartBothThresholdMs),
                       startMs: config.tapAlignmentMs)
    }

    /// A new raw feed: what was measured on the last one says nothing of it.
    func startFeed() {
        feedEpoch += 1
        probe = nil
        echoProbe = nil
        guard feed != nil else { return }
        feed = newTracker()
        tapAlignment = config.tapAlignmentMs / 1000
    }

    /// A delay measured on this feed: in force from now, and judged.
    @discardableResult
    func follow(_ lagMs: Double) -> RawFeedFault? {
        tapAlignment = lagMs / 1000
        expectedMs = []
        return feed?.observe(lagMs)
    }

    /// The furthest behind the raw feed may be, as far as is known (ms).
    var delayInForce: Double { expectedMs.max() ?? tapAlignment * 1000 }

    /// A restart of a stopped feed that had to wait may be asked for again, if it is still needed.
    public func askForRawFeedAgain() { rawStallReported = false }

    /// How long ago (ms of audio) processed-ring `frame` was captured.
    func waited(since frame: Int64) -> Double {
        Double(processed.framesWritten - frame) / processed.sampleRate * 1000
    }

    // MARK: - finding the turn in the feed

    /// Remember a finished turn, to be looked for once the raw feed has gone
    /// `search_ms` past it. Only the user's own speech teaches anything: while
    /// JARVIS plays, the processed tap has his echo removed and the raw has it.
    func rememberForProbe(_ p: PendingTurn, early: (from: Int64, until: Int64)?) async {
        guard feed != nil else { return }
        let from = early?.from ?? p.startFrame, until = min(p.endFrame, early?.until ?? p.endFrame)
        guard let made = rawProbe(from: from, until: until),
              await echo.reference(hostStart: made.startHost, frames: made.reference.count, rate: rate).overlapMs == 0 else { return }
        probe = made
    }

    private func rawProbe(from: Int64, until: Int64) -> RawProbe? {
        guard let h0 = processed.hostTime(ofFrame: from), let h1 = processed.hostTime(ofFrame: until) else { return nil }
        let reference = heard(from: from, until: until)
        guard !reference.isEmpty else { return nil }
        return RawProbe(startHost: h0, endHost: h1, reference: reference)
    }

    /// Look for the remembered turn, off the actor, once all of it can be there.
    func lookForRawFeed() async {
        guard let p = probe, delivered(raw, past: p, byMs: config.rawFeed.searchMs) else { return }
        probe = nil
        guard let (search, from) = rawSearch(p, in: raw, widely) else { return }
        let epoch = feedEpoch
        Task.detached(priority: .utility) { [weak self] in
            let found = search.run()
            await self?.probed(found, of: p, from: from, epoch: epoch)
        }
    }

    /// Whether `ring` holds everything up to `byMs` after `p`.
    private func delivered(_ ring: CaptureRing, past p: RawProbe, byMs: Double) -> Bool {
        ring.frame(atHostTime: HostClock.add(seconds: byMs / 1000, to: p.endHost)).map { $0 <= ring.framesWritten } ?? false
    }

    /// Where to look for something, as delays (ms), and the bar of the loudness search there.
    private struct Where { var delays: ClosedRange<Double>; var minCorrPsr: Double }
    /// Anywhere within `search_ms`: the place must stand out among the others.
    private var widely: Where { Where(delays: -config.rawFeed.searchMs...config.rawFeed.searchMs, minCorrPsr: config.rawFeed.minCorrPsr) }
    /// Where it is known to be, about: so few places stand beside it that the
    /// right one did not reach that bar (2.9 to 3.7 for short turns). Loudness
    /// only names the place there; the exact search, at its own bar, decides.
    private func near(_ delays: ClosedRange<Double>) -> Where { Where(delays: delays, minCorrPsr: 0) }

    /// The search for `p` in what `ring` holds of it there.
    private func rawSearch(_ p: RawProbe, in ring: CaptureRing, _ place: Where) -> (RawFeedSearch, from: Int64)? {
        let s = config.rawFeed
        guard let first = ring.frame(atHostTime: HostClock.add(seconds: place.delays.lowerBound / 1000, to: p.startHost)),
              let last = ring.frame(atHostTime: HostClock.add(seconds: place.delays.upperBound / 1000, to: p.endHost)) else { return nil }
        let from = max(ring.oldestFrame, first), until = min(ring.framesWritten, last)
        guard until > from else { return nil }
        let (read, audio) = ring.copy(from: from, count: Int(until - from))
        guard read == .ok else { return nil }
        return (RawFeedSearch(reference: p.reference, signal: audio, signalRate: ring.sampleRate, modelRate: rate,
                              hopMs: s.envelopeHopMs, minCorrPsr: place.minCorrPsr, minPsr: config.tapAlignmentMinPsr), from)
    }

    /// What a search found, in force and reported; false when it found nothing,
    /// or was made of a feed that has been restarted since.
    @discardableResult
    func probed(_ found: RawFeedSearch.Found?, of p: RawProbe, from: Int64, epoch: Int) -> Bool {
        guard epoch == feedEpoch else { return false }
        let before = tapAlignment * 1000
        let lag = found.flatMap { lagMs($0, in: raw, from: from, startHost: p.startHost) }
        let fault = lag.flatMap { follow($0) }
        emit.yield(.tapAlignment(TapAlignmentReport(
            route: feedRoute, alignmentMs: tapAlignment * 1000, baselineMs: feed?.baselineMs,
            residualMs: lag.map { $0 - before }, psr: found.flatMap { $0.psr.isFinite ? $0.psr : nil },
            priorMs: feedPriorMs, raw: raw.deliveryClock, processed: processed.deliveryClock,
            turn: p.startHost, fault: fault)))
        return lag != nil
    }

    /// How far behind `startHost` `ring` says the found place is (ms).
    private func lagMs(_ found: RawFeedSearch.Found, in ring: CaptureRing, from: Int64, startHost: UInt64) -> Double? {
        let whole = found.frame.rounded(.down)
        return ring.hostTime(ofFrame: from + Int64(whole)).map {
            (HostClock.seconds(from: startHost, to: $0) + (found.frame - whole) / ring.sampleRate) * 1000
        }
    }

    // MARK: - JARVIS's own voice, in both feeds

    /// A line began to play: see when each feed hears it. One at a time.
    public func probeEcho(from host: UInt64) {
        if feed != nil, echoFrom == nil, echoProbe == nil { echoFrom = host }
    }

    /// Keep what was played once there is enough of it; look for it once both feeds can hold it.
    func lookForEcho() async {
        let s = config.audioSync
        if let from = echoFrom {
            let end = HostClock.add(seconds: s.echoProbeMs / 1000, to: from)
            guard let frame = processed.frame(atHostTime: end), frame <= processed.framesWritten else { return }
            echoFrom = nil
            let played = await echo.reference(hostStart: from, frames: Int(s.echoProbeMs / 1000 * rate), rate: rate)
            if played.overlapMs > 0 { echoProbe = RawProbe(startHost: from, endHost: end, reference: played.samples) }
        }
        guard let p = echoProbe, [raw, processed].allSatisfy({ delivered($0, past: p, byMs: s.echoSearchMs) }) else { return }
        echoProbe = nil
        let out = emit, rings = [raw, processed], searches = rings.map { rawSearch(p, in: $0, near(-s.stepMs...s.echoSearchMs)) }
        Task.detached(priority: .utility) { [weak self] in
            let found = searches.map { $0?.0.run() }
            guard let self else { return }
            let lags = await self.echoLags(found, rings, searches.map { $0?.from }, p.startHost)
            out.yield(.echoArrival(EchoArrival(rawMs: lags[0], rawPsr: found[0]?.psr, processedMs: lags[1], processedPsr: found[1]?.psr)))
        }
    }

    private func echoLags(_ found: [RawFeedSearch.Found?], _ rings: [CaptureRing], _ from: [Int64?], _ start: UInt64) -> [Double?] {
        found.indices.map { k in
            guard let place = found[k], let first = from[k] else { return nil }
            return lagMs(place, in: rings[k], from: first, startHost: start)
        }
    }

    // MARK: - the voice sample

    /// The raw tap's copy of the processed-ring span [startFrame, endFrame),
    /// found by HOST TIME, with its contamination measured against Daniel's
    /// reference over the same span; `behind` while the raw tap has not
    /// delivered the span's end yet. A cut that holds the room and not the
    /// speech is looked for once, over everything the feed has, and cut again;
    /// it is never handed on as if it were the speaker. Found, and still not
    /// over the room, it is `sample_faint`: the feed is in step.
    func rawSample(id: String, startFrame: Int64, endFrame: Int64, voiced: [(start: Int64, end: Int64)],
                   acoustics: TurnAcoustics?, again: Bool = true) async -> RawSample {
        if let notYet = await findExpected(id: id, from: startFrame, until: endFrame) { return notYet }
        let span: RawSpan
        switch rawSpan(id: id, startFrame: startFrame, endFrame: endFrame) {
        case .none(let why): return why
        case .span(let s): span = s
        }
        let cut = Resampler.convert(span.audio, from: raw.sampleRate, to: rate)
        // The voiced runs are the processed tap's; the raw span is the same
        // instants (shifted by the tap alignment), so their offsets carry over.
        let spans = Ears.spans(voiced, from: startFrame, framesPerSample: processed.sampleRate / rate, count: cut.count)
        let ref = await echo.reference(hostStart: span.host, frames: cut.count, rate: rate)
        if feed != nil, ref.overlapMs == 0, !holdsSpeech(cut, spans) {
            guard again, await findNow(from: startFrame, until: endFrame) else {
                return .missing(VoiceSampleMissing(utteranceId: id, reason: again ? "slice_misaligned" : "sample_faint"))
            }
            return await rawSample(id: id, startFrame: startFrame, endFrame: endFrame, voiced: voiced,
                                   acoustics: acoustics, again: false)
        }
        return .sample(voiceSample(id: id, span: span, cut: cut, ref: ref, spans: spans, acoustics: acoustics))
    }

    /// The first turn after a restart of both clients: found at the start's
    /// delay or at the one before, in one search over both. nil once it may be
    /// cut; cut by a guess, it would be the room half the time.
    private func findExpected(id: String, from: Int64, until: Int64) async -> RawSample? {
        let s = config.audioSync
        guard let first = expectedMs.min(), let last = expectedMs.max(), let p = rawProbe(from: from, until: until),
              let needed = raw.frame(atHostTime: HostClock.add(seconds: (last + s.clearedTolMs) / 1000, to: p.endHost)) else { return nil }
        if needed > raw.framesWritten { return .behind(ms: Double(needed - raw.framesWritten) / raw.sampleRate * 1000) }
        if await findNow(p, near(first - s.searchMarginMs...last + s.searchMarginMs)) { return nil }
        return .missing(VoiceSampleMissing(utteranceId: id, reason: "slice_misaligned"))
    }

    /// Look for the span in what the raw feed holds already; true when it is found, and followed.
    private func findNow(from: Int64, until: Int64) async -> Bool {
        guard let p = rawProbe(from: from, until: until) else { return false }
        return await findNow(p, widely)
    }

    private func findNow(_ p: RawProbe, _ place: Where) async -> Bool {
        guard let (search, first) = rawSearch(p, in: raw, place) else { return false }
        let epoch = feedEpoch
        let found = await Task.detached(priority: .userInitiated) { search.run() }.value
        return probed(found, of: p, from: first, epoch: epoch)
    }

    /// Whether the voiced part of a cut stands over the room as speech does. A
    /// cut with nothing said to be voiced is not judged.
    private func holdsSpeech(_ cut: [Float], _ spans: [[Int]]) -> Bool {
        let s = config.rawFeed, hop = Int((s.envelopeHopMs / 1000 * rate).rounded())
        let voiced = spans.map { $0[0] / hop..<$0[1] / hop }
        guard let m = SliceSpeech.measure(cut: EnvelopeSearch.levels(cut, hop: hop),
                                          voiced: voiced, minSnrDb: s.minSnrDb) else { return true }
        return m.snrDb >= s.minSnrDb || m.fraction >= s.minSpeechFraction
    }

    /// The raw frames of a processed span, or why there are none.
    private func rawSpan(id: String, startFrame: Int64, endFrame: Int64) -> RawRead {
        func missing(_ reason: String) -> RawRead { .none(.missing(VoiceSampleMissing(utteranceId: id, reason: reason))) }
        guard let h0 = processed.hostTime(ofFrame: startFrame),
              let h1 = processed.hostTime(ofFrame: endFrame) else { return missing("no_processed_time") }
        // The raw tap has the same instant `tapAlignment` later (VPIO delays
        // the processed one: about -20.5 ms on the operator's Mac).
        let host = HostClock.add(seconds: tapAlignment, to: h0)
        guard raw.framesWritten > 0, let r0 = raw.frame(atHostTime: host),
              let r1 = raw.frame(atHostTime: HostClock.add(seconds: tapAlignment, to: h1)) else { return missing("raw_tap_silent") }
        guard r1 > r0 else { return missing("empty_span") }
        let (read, audio) = raw.copy(from: r0, count: Int(r1 - r0))
        switch read {
        case .ok: return .span(RawSpan(host: host, from: r0, audio: audio))
        case .notYet: return .none(.behind(ms: Double(r1 - raw.framesWritten) / raw.sampleRate * 1000))
        case .lost: return .none(.missing(lost(id: id, r0, r1)))
        }
    }

    /// A span the RAW ring could not give. Not a capture gap: the processed
    /// tap's history is whole (it said both for every one, 2026-11-25 13:15).
    private func lost(id: String, _ r0: Int64, _ r1: Int64) -> VoiceSampleMissing {
        if r0 < 0 { return VoiceSampleMissing(utteranceId: id, reason: "raw_before_tap_start", lostFrames: r1 - r0) }
        return VoiceSampleMissing(utteranceId: id, reason: "raw_overwritten", lostFrames: r1 - r0,
                                  readLagMs: Double(raw.framesWritten - r1) / raw.sampleRate * 1000,
                                  ringSeconds: Double(raw.capacity) / raw.sampleRate)
    }

    private func voiceSample(id: String, span: RawSpan, cut: [Float], ref: (samples: [Float], overlapMs: Double), spans: [[Int]],
                             acoustics: TurnAcoustics?) -> VoiceSample {
        let contamination = ref.overlapMs > 0
            ? EchoContaminationEstimator.estimate(raw: cut, reference: ref.samples, sampleRate: rate,
                                                  maxDelayMs: config.echoMaxDelayMs, overlapMs: ref.overlapMs)
            : .none()
        var cleanFrom = 0
        if ref.overlapMs > 0, let last = ref.samples.lastIndex(where: { $0 != 0 }) {
            cleanFrom = min(cut.count, last + 1 + Int((config.echoMaxDelayMs / 1000 * rate).rounded(.up)))
        }
        let skew = raw.hostTime(ofFrame: span.from).map { HostClock.seconds(from: span.host, to: $0) * 1000 }
        return VoiceSample(utteranceId: id, raw16k: cut, contamination: contamination, tapSkewMs: skew,
                           cleanFrom: cleanFrom, voicedSpans: spans, acoustics: acoustics)
    }
}
