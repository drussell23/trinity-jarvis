//  Diagnostics.swift
//  JARVISAudio
//
//  Operator-run measurements. Neither runs in a test: one opens the
//  microphone, the other needs the model weights.
//
//  `probe-split-tap` answers, on THIS Mac, what the two-client capture really
//  delivers: each tap's rate, whether the two clocks drift (frames counted
//  against the shared host clock), the constant offset between the taps
//  (cross-correlation of the processed and raw signals: VPIO's processing
//  delay), how similar they are (a raw tap identical to the processed one would
//  mean the second client is NOT unprocessed), and the output latency a stop
//  report must add.
//
//  `bench-models` times each model on synthetic audio: Silero per window,
//  Parakeet per chunk and its finish, Smart Turn per inference (p50/p95).

@preconcurrency import AVFoundation
import Accelerate
import Foundation

public enum SplitTapProbe {
    public static func run(config: AudioDaemonConfig, seconds: Double) async -> [String: Any] {
        guard await AudioGraph.microphoneAuthorized() else { return ["error": AudioGraphError.permissionDenied.description] }
        let q = DispatchQueue(label: "probe")
        let g = AudioGraph()
        let built: Result<GraphFormat, Error> = await withCheckedContinuation { k in q.async { k.resume(returning: Result { try g.build(config: config) }) } }
        guard case .success(let fmt) = built, let p = g.processed?.ring, let r = g.raw?.ring else {
            if case .failure(let e) = built { return ["error": String(describing: e)] }
            return ["error": "graph did not build"]
        }
        // Counters sampled through the run; rates come from a least-squares
        // fit over the STEADY window only. The first run on the operator's
        // Mac read drift -1000 ppm (48050 vs 48002 frames/s) and the second 0:
        // the start-up burst (the HAL delivering queued buffers as the two
        // clients start) lands inside a whole-run average. The steady window
        // begins once every later interval's rate agrees with the median to
        // within one render quantum per interval — the delivery jitter the
        // hardware itself imposes.
        var samples: [(t: Double, p: Int64, r: Int64)] = []
        let interval = 0.1
        let h0 = HostClock.now
        while HostClock.seconds(from: h0, to: HostClock.now) < seconds {
            samples.append((HostClock.seconds(from: h0, to: HostClock.now), p.framesWritten, r.framesWritten))
            try? await Task.sleep(nanoseconds: UInt64(interval * 1e9))
        }
        let (steadyFrom, pRate, rRate) = steadyRates(samples, quantum: Double(fmt.maxFramesPerCallback),
                                                    nominal: (p.sampleRate, r.sampleRate))
        let p1 = p.framesWritten
        let elapsed = (samples.last?.t ?? 0) - (samples[safe: steadyFrom]?.t ?? 0)
        let latency = g.processedEngine.outputNode.presentationLatency
        let inLatency = g.processedEngine.inputNode.presentationLatency
        q.sync { g.teardown() }
        let n = Int(min(p1, Int64(elapsed * p.sampleRate)) * 9 / 10)
        let start = p1 - Int64(n)
        let (_, ps) = p.copy(from: start, count: n)
        guard let hs = p.hostTime(ofFrame: start), let rs = r.frame(atHostTime: hs) else { return ["error": "no anchors"] }
        let rn = Int(Double(n) * r.sampleRate / p.sampleRate)
        let (_, rsamp) = r.copy(from: rs, count: rn)
        // The live learner's own estimator and widest search (TapAlignment.swift).
        let lagSamples = Int((config.voiceSampleWindowMs / 1000 * 16_000).rounded(.up))
        let a = Resampler.convert(ps, from: p.sampleRate, to: 16_000)
        let b = Resampler.convert(rsamp, from: r.sampleRate, to: 16_000)
        let found = GccPhat.estimate(reference: a, signal: b, maxLag: min(lagSamples, max(1, a.count / 2)))
        let lag = found?.lag ?? 0
        let peak = correlation(a, b, lag: lag)
        func db(_ x: [Float]) -> Double { var m: Float = 0; vDSP_measqv(x, 1, &m, vDSP_Length(max(1, x.count))); return 10 * log10(Double(max(m, 1e-12))) }
        return [
            "format": ["processed_rate": fmt.processedRate, "raw_rate": fmt.rawRate, "input_device": fmt.inputDevice,
                       "output_device": fmt.outputDevice, "max_frames_per_callback": fmt.maxFramesPerCallback],
            "seconds": seconds,
            "steady_window_s": [samples[safe: steadyFrom]?.t ?? 0, samples.last?.t ?? 0],
            "transient_discarded_s": samples[safe: steadyFrom]?.t ?? 0,
            "processed_rate_measured": pRate,
            "raw_rate_measured": rRate,
            "drift_ppm": (rRate / r.sampleRate - pRate / p.sampleRate) * 1e6,
            "raw_channel": fmt.rawChannel, "raw_channels": fmt.inputChannels,
            "raw_minus_processed_ms": Double(lag) / 16.0,
            "raw_processed_correlation": peak,
            "psr": found.map { $0.psr.isFinite ? $0.psr : -1 } ?? 0,
            "processed_rms_db": db(a), "raw_rms_db": db(b),
            "output_presentation_latency_ms": latency * 1000,
            "input_presentation_latency_ms": inLatency * 1000,
            "agc": config.voiceProcessingAGC,
            "reading": "sample-aligned ⇔ |drift_ppm| ≈ 0 and a stable raw_minus_processed_ms across runs; raw_processed_correlation well below 1 shows the raw tap is unprocessed.",
        ]
        .merging(SplitTapLedger.append(directory: config.runtimeDirectory, device: fmt.inputDevice,
                                        alignmentMs: Double(lag) / 16.0, driftPpm: (rRate / r.sampleRate - pRate / p.sampleRate) * 1e6,
                                        correlation: peak)) { a, _ in a }
    }

    /// (index of the first steady sample, processed rate, raw rate) — rates by
    /// least squares over the steady window.
    static func steadyRates(_ s: [(t: Double, p: Int64, r: Int64)], quantum: Double,
                            nominal: (Double, Double)) -> (Int, Double, Double) {
        guard s.count >= 4 else { return (0, nominal.0, nominal.1) }
        func rates(_ k: KeyPath<(t: Double, p: Int64, r: Int64), Int64>) -> [Double] {
            (1..<s.count).map { Double(s[$0][keyPath: k] - s[$0 - 1][keyPath: k]) / max(1e-6, s[$0].t - s[$0 - 1].t) }
        }
        let rp = rates(\.p), rr = rates(\.r)
        func median(_ x: [Double]) -> Double { let y = x.sorted(); return y[y.count / 2] }
        let mp = median(rp), mr = median(rr)
        var start = 0
        for i in stride(from: rp.count - 1, through: 0, by: -1) {
            let dt = max(1e-6, s[i + 1].t - s[i].t)
            let tol = quantum / dt                      // one render quantum per interval
            if abs(rp[i] - mp) > tol || abs(rr[i] - mr) > tol { start = i + 1; break }
        }
        start = min(start, s.count - 3)
        func slope(_ k: KeyPath<(t: Double, p: Int64, r: Int64), Int64>) -> Double {
            let w = s[start...]
            let n = Double(w.count)
            let mt = w.reduce(0) { $0 + $1.t } / n
            let mv = w.reduce(0) { $0 + Double($1[keyPath: k]) } / n
            var num = 0.0, den = 0.0
            for x in w { num += (x.t - mt) * (Double(x[keyPath: k]) - mv); den += (x.t - mt) * (x.t - mt) }
            return den > 0 ? num / den : 0
        }
        return (start, slope(\.p), slope(\.r))
    }

    /// The normalised correlation of `b` against `a` at `lag` (b[n + lag] with
    /// a[n]): how alike the taps are once aligned -- a raw tap identical to the
    /// processed one would mean the second client is not unprocessed.
    static func correlation(_ a: [Float], _ b: [Float], lag: Int) -> Double {
        let start = max(0, -lag), end = min(a.count, b.count - lag)
        guard end - start > 0 else { return 0 }
        var dot: Float = 0, ea: Float = 0, eb: Float = 0
        a.withUnsafeBufferPointer { pa in b.withUnsafeBufferPointer { pb in
            let x = pa.baseAddress! + start, y = pb.baseAddress! + start + lag, n = vDSP_Length(end - start)
            vDSP_dotpr(x, 1, y, 1, &dot, n)
            vDSP_svesq(x, 1, &ea, n); vDSP_svesq(y, 1, &eb, n)
        } }
        return Double(dot) / max(1e-12, sqrt(Double(ea) * Double(eb)))
    }
}

extension Array {
    subscript(safe i: Int) -> Element? { indices.contains(i) ? self[i] : nil }
}

/// The measured raw-vs-processed alignment, per input device: an append-only
/// ledger (`<runtime dir>/split_tap.jsonl`, schema `split_tap.1`) written by
/// `probe-split-tap` and read by the daemon when it builds its graph.
public enum SplitTapLedger {
    public static let name = "split_tap.jsonl"
    public static let schema = "split_tap.1"

    @discardableResult
    public static func append(directory: URL, device: String, alignmentMs: Double, driftPpm: Double,
                              correlation: Double) -> [String: Any] {
        let rec: [String: Any] = ["schema": schema, "at": ISO8601DateFormatter().string(from: Date()),
                                  "input_device": device, "raw_minus_processed_ms": alignmentMs,
                                  "drift_ppm": driftPpm, "correlation": correlation]
        let url = directory.appendingPathComponent(name)
        guard let d = try? JSONSerialization.data(withJSONObject: rec, options: [.sortedKeys]) else { return [:] }
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: url.path) { FileManager.default.createFile(atPath: url.path, contents: nil) }
        if let h = try? FileHandle(forWritingTo: url) { h.seekToEndOfFile(); h.write(d); h.write(Data("\n".utf8)); try? h.close() }
        return ["split_tap_ledger": url.path]
    }

    /// The latest alignment measured on `device`, or nil.
    public static func latestAlignmentMs(directory: URL, device: String) -> Double? {
        guard let text = try? String(contentsOf: directory.appendingPathComponent(name), encoding: .utf8) else { return nil }
        for line in text.split(separator: "\n").reversed() {
            guard let o = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any],
                  o["schema"] as? String == schema, o["input_device"] as? String == device,
                  let ms = o["raw_minus_processed_ms"] as? Double, ms.isFinite else { continue }
            return ms
        }
        return nil
    }
}

public enum ModelBench {
    static func pct(_ xs: [Double], _ p: Double) -> Double {
        guard !xs.isEmpty else { return 0 }
        let s = xs.sorted()
        return s[min(s.count - 1, Int(Double(s.count - 1) * p))]
    }

    static func synth(_ n: Int) -> [Float] {
        (0..<n).map { i in
            let t = Double(i) / 16_000
            return Float(0.2 * sin(2 * .pi * 180 * t) * (0.5 + 0.5 * sin(2 * .pi * 3 * t)) + 0.01 * sin(Double(i) * 12.9898))
        }
    }

    public static func run(_ m: ModelSet) async -> [String: Any] {
        var out: [String: Any] = [:]
        let win = m.vad.geometry.windowSamples
        let audio = synth(16_000 * 8)
        var vad: [Double] = []
        for i in 0..<30 {
            let w = Array(audio[(i * win) % (audio.count - win) ..< (i * win) % (audio.count - win) + win])
            let t0 = HostClock.now; _ = try? await m.vad.probability(w); vad.append(HostClock.seconds(from: t0, to: HostClock.now) * 1000)
        }
        out["vad_ms"] = ["p50": pct(vad, 0.5), "p95": pct(vad, 0.95), "window_ms": Double(win) / 16]
        var turn: [Double] = []
        for _ in 0..<20 {
            let t0 = HostClock.now; _ = try? await m.turn.completionProbability(audio); turn.append(HostClock.seconds(from: t0, to: HostClock.now) * 1000)
        }
        out["smart_turn_ms"] = ["p50": pct(turn, 0.5), "p95": pct(turn, 0.95)]
        var stt: [Double] = []
        let chunk = 2_560
        await m.stt.reset()
        for i in 0..<40 {
            let c = Array(audio[i * chunk ..< (i + 1) * chunk])
            let t0 = HostClock.now; _ = try? await m.stt.append(c); stt.append(HostClock.seconds(from: t0, to: HostClock.now) * 1000)
        }
        let t0 = HostClock.now; _ = try? await m.stt.finish()
        out["stt_ms"] = ["append_p50": pct(stt, 0.5), "append_p95": pct(stt, 0.95), "chunk_ms": Double(chunk) / 16,
                         "finish": HostClock.seconds(from: t0, to: HostClock.now) * 1000]
        out["models"] = m.description
        return out
    }
}

/// `probe-echo` (OPERATOR-RUN: plays Daniel through the speakers and listens).
///
/// The UNCERTAIN cut-off for echo contamination is DERIVED from this room and
/// this microphone, not chosen. Two distributions of the same estimator:
///
///   * NULL — Daniel rendered but SILENT: the raw tap against a reference that
///     never played. Whatever the estimator reads here is its own floor on this
///     mic's noise (finite-sample bias, the room's hum): no real echo exists.
///   * SPEAKING — Daniel through the speakers, the operator silent: pure echo.
///
/// Every window's value is appended, with the devices it was measured on, to
/// the calibration LEDGER `<runtime dir>/echo_calibration.jsonl` (append-only,
/// one JSON record per run, schema `echo_calibration.1`). The backend
/// (`backend/audio/echo_calibration.py`) computes the cut-off from the latest
/// record for the current input device: above the null distribution's upper
/// envelope, and only if that still separates from the speaking distribution.
public enum EchoCalibrationProbe {
    public static let schema = "echo_calibration.1"
    public static let ledgerName = "echo_calibration.jsonl"

    @MainActor
    public static func run(config: AudioDaemonConfig, rounds: Int, text: String) async -> [String: Any] {
        guard await AudioGraph.microphoneAuthorized() else { return ["error": AudioGraphError.permissionDenied.description] }
        let renderer = SpeechRenderer(name: config.voiceName, language: config.voiceLanguage)
        guard renderer.hasVoice else { return ["error": "voice not installed", "help": VoiceCatalog.installHelp] }
        _ = await renderer.warm()
        let q = DispatchQueue(label: "probe-echo")
        let g = AudioGraph()
        let built: Result<GraphFormat, Error> = await withCheckedContinuation { k in q.async { k.resume(returning: Result { try g.build(config: config) }) } }
        guard case .success(let fmt) = built, let raw = g.raw?.ring, let processed = g.processed?.ring else {
            if case .failure(let e) = built { return ["error": String(describing: e)] }
            return ["error": "graph did not build"]
        }
        let mouth = Mouth(surface: g.playback, queue: q, referenceTailSeconds: 2)
        let poller = Task { while !Task.isCancelled { q.async { mouth.poll() }; try? await Task.sleep(nanoseconds: 5_000_000) } }
        let rate = 16_000.0
        let window = EchoContaminationEstimator.blockLength(maxDelayMs: config.echoMaxDelayMs, sampleRate: rate) * 4
        var null: [Double] = [], speaking: [Double] = [], residual: [Double] = []

        func windows(_ x: [Float], _ r: [Float], into out: inout [Double]) {
            var i = 0
            while i + window <= min(x.count, r.count) {
                let c = EchoContaminationEstimator.estimate(raw: Array(x[i..<i + window]), reference: Array(r[i..<i + window]),
                                                            sampleRate: rate, maxDelayMs: config.echoMaxDelayMs, overlapMs: 1)
                if c.basis == "measured" { out.append(c.coherentFraction) }
                i += window
            }
        }

        func capture(_ ring: CaptureRing, from h0: UInt64, seconds: Double) -> [Float] {
            guard let f0 = ring.frame(atHostTime: h0) else { return [] }
            let (r, s) = ring.copy(from: f0, count: Int(seconds * ring.sampleRate))
            return r == .ok ? Resampler.convert(s, from: ring.sampleRate, to: rate) : []
        }

        for _ in 0..<max(1, rounds) {
            // Render once (nothing plays), keep it as the reference.
            var buffers: [AVAudioPCMBuffer] = [], refFmt: AVAudioFormat?
            for await p in renderer.render(text) {
                if case .buffer(let b, _) = p { buffers.append(b) }
                if case .format(let f) = p { refFmt = f }
            }
            guard let rf = refFmt else { continue }
            var ref: [Float] = []
            for b in buffers { ref += Array(UnsafeBufferPointer(start: b.floatChannelData![0], count: Int(b.frameLength))) }
            let ref16 = Resampler.convert(ref, from: rf.sampleRate, to: rate)
            let seconds = Double(ref.count) / rf.sampleRate
            // NULL: the same span of silence.
            let h0 = HostClock.now
            try? await Task.sleep(nanoseconds: UInt64((seconds + 0.2) * 1e9))
            windows(capture(raw, from: h0, seconds: seconds), ref16, into: &null)
            // SPEAKING: play it, then read the reference as it left the speaker.
            let track = q.sync { mouth.enqueue(requestId: "calibration", text: text) }
            q.sync {
                try? mouth.add(format: rf, to: track)
                for b in buffers { mouth.add(buffer: b, to: track) }
                mouth.finishRender(track)
            }
            try? await Task.sleep(nanoseconds: UInt64(0.3 * 1e9))
            let s0 = HostClock.now
            try? await Task.sleep(nanoseconds: UInt64((seconds + 0.5) * 1e9))
            let played = q.sync { mouth.reference(hostStart: s0, seconds: seconds - 0.3, chunkSeconds: 0.005) }
            let played16 = Resampler.convert(played.samples, from: played.rate, to: rate)
            windows(capture(raw, from: s0, seconds: seconds - 0.3), played16, into: &speaking)
            windows(capture(processed, from: s0, seconds: seconds - 0.3), played16, into: &residual)
            try? await Task.sleep(nanoseconds: UInt64(0.5 * 1e9))
        }
        poller.cancel()
        q.sync { g.teardown() }
        let record: [String: Any] = [
            "schema": schema, "at": ISO8601DateFormatter().string(from: Date()),
            "input_device": fmt.inputDevice, "output_device": fmt.outputDevice,
            "raw_rate": fmt.rawRate, "processed_rate": fmt.processedRate, "agc": config.voiceProcessingAGC,
            "window_samples": window, "sample_rate": rate, "echo_max_delay_ms": config.echoMaxDelayMs,
            "null": null, "speaking": speaking, "processed_residual": residual,
        ]
        let ledger = config.runtimeDirectory.appendingPathComponent(ledgerName)
        if let d = try? JSONSerialization.data(withJSONObject: record, options: [.sortedKeys]) {
            try? FileManager.default.createDirectory(at: config.runtimeDirectory, withIntermediateDirectories: true)
            if !FileManager.default.fileExists(atPath: ledger.path) { FileManager.default.createFile(atPath: ledger.path, contents: nil) }
            if let h = try? FileHandle(forWritingTo: ledger) {
                h.seekToEndOfFile(); h.write(d); h.write(Data("\n".utf8)); try? h.close()
            }
        }
        var out = record
        out["ledger"] = ledger.path
        return out
    }
}
