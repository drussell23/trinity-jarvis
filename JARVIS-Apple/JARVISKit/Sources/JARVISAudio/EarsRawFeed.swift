//
//  EarsRawFeed.swift
//  JARVISAudio
//
//  The ears' use of the raw feed: cutting a turn's voice sample from it,
//  finding the turn in it again however far behind it is, and saying when it
//  must be restarted. The judgements are `RawFeed.swift`'s.
//
//  Everything here runs on the ears' own timeline or off the actor; nothing
//  waits on a clock, and nothing is written to disk.

import Foundation

extension Ears {
    enum RawSample { case sample(VoiceSample), missing(VoiceSampleMissing), behind(ms: Double) }

    /// A turn to find in the raw feed, once the feed has delivered far enough past it.
    struct RawProbe {
        var startHost: UInt64
        /// The latest instant the search may look at.
        var untilHost: UInt64
        var reference: [Float]
    }

    /// A stretch of the raw feed, and the host time asked for its first frame.
    private struct RawSpan { var host: UInt64; var from: Int64; var audio: [Float] }
    private enum RawRead { case span(RawSpan), none(RawSample) }

    // MARK: - the feed

    /// Measure this route's raw feed from here on (`transport` picks its
    /// bound). `priorSeconds` (the taps' reported latencies apart) is only
    /// reported: Core Audio does not know the voice-processing unit's delay.
    public func configureRawFeed(route: String, transport: String, priorSeconds: Double) {
        feedRoute = route
        feedTransport = transport
        feedPriorMs = priorSeconds * 1000
        feed = RawFeedTracker(policy: config.rawFeed.policy(transport: transport), startMs: config.tapAlignmentMs)
        startFeed()
    }

    /// A new raw feed: what was measured on the last one says nothing of it.
    func startFeed() {
        feedEpoch += 1
        probe = nil
        fault = nil
        faultTold = false
        guard feed != nil else { return }
        feed = RawFeedTracker(policy: config.rawFeed.policy(transport: feedTransport), startMs: config.tapAlignmentMs)
        tapAlignment = config.tapAlignmentMs / 1000
    }

    /// A delay measured on this feed: in force from now, and judged. A fault is
    /// told once, until the feed is in step again or a restart may be asked for.
    func follow(_ lagMs: Double) {
        fault = feed?.observe(lagMs)
        if fault == nil { faultTold = false }
        tapAlignment = lagMs / 1000
    }

    /// Say that the raw feed must be restarted -- between turns only: a
    /// restart in the middle of one would cut the speech being recorded.
    func tellRawFault() {
        guard let fault, !faultTold, !speaking, consecutive == 0, pendingTurn == nil else { return }
        faultTold = true
        emit.yield(.rawFeedFault(fault))
    }

    /// A restart that had to wait may be asked for again, if it is still needed.
    public func askForRawFeedAgain() {
        faultTold = false
        rawStallReported = false
    }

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
        return RawProbe(startHost: h0, untilHost: HostClock.add(seconds: config.rawFeed.searchMs / 1000, to: h1), reference: reference)
    }

    /// Look for the remembered turn, off the actor, once all of it can be there.
    func lookForRawFeed() async {
        guard let p = probe, let end = raw.frame(atHostTime: p.untilHost), end <= raw.framesWritten else { return }
        probe = nil
        guard let (search, from) = rawSearch(p) else { return }
        let epoch = feedEpoch
        Task.detached(priority: .utility) { [weak self] in
            let found = search.run()
            await self?.probed(found, of: p, from: from, epoch: epoch)
        }
    }

    /// The search for `p` in all the raw feed holds within `search_ms` of it.
    private func rawSearch(_ p: RawProbe) -> (RawFeedSearch, from: Int64)? {
        let s = config.rawFeed
        guard let first = raw.frame(atHostTime: HostClock.add(seconds: -s.searchMs / 1000, to: p.startHost)),
              let last = raw.frame(atHostTime: p.untilHost) else { return nil }
        let from = max(raw.oldestFrame, first), until = min(raw.framesWritten, last)
        guard until > from else { return nil }
        let (read, audio) = raw.copy(from: from, count: Int(until - from))
        guard read == .ok else { return nil }
        return (RawFeedSearch(reference: p.reference, signal: audio, signalRate: raw.sampleRate, modelRate: rate,
                              hopMs: s.envelopeHopMs, minCorrPsr: s.minCorrPsr, minPsr: config.tapAlignmentMinPsr), from)
    }

    /// What a search found, in force and reported; false when it found nothing,
    /// or was made of a feed that has been restarted since.
    @discardableResult
    func probed(_ found: RawFeedSearch.Found?, of p: RawProbe, from: Int64, epoch: Int) -> Bool {
        guard epoch == feedEpoch else { return false }
        let before = tapAlignment * 1000
        let lag = found.flatMap { lagMs($0, from: from, startHost: p.startHost) }
        if let lag { follow(lag) }
        emit.yield(.tapAlignment(TapAlignmentReport(
            route: feedRoute, alignmentMs: tapAlignment * 1000, baselineMs: feed?.baselineMs,
            residualMs: lag.map { $0 - before }, psr: found.flatMap { $0.psr.isFinite ? $0.psr : nil },
            priorMs: feedPriorMs, raw: raw.deliveryClock, processed: processed.deliveryClock)))
        return lag != nil
    }

    /// How far behind `startHost` the raw feed says the found place is (ms).
    private func lagMs(_ found: RawFeedSearch.Found, from: Int64, startHost: UInt64) -> Double? {
        let whole = found.frame.rounded(.down)
        return raw.hostTime(ofFrame: from + Int64(whole)).map {
            (HostClock.seconds(from: startHost, to: $0) + (found.frame - whole) / raw.sampleRate) * 1000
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

    /// Look for the span in what the raw feed holds already; true when it is found, and followed.
    private func findNow(from: Int64, until: Int64) async -> Bool {
        guard let p = rawProbe(from: from, until: until), let (search, first) = rawSearch(p) else { return false }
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
