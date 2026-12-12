//  BiasBench.swift
//  JARVISAudio
//
//  `jarvis-audiod bench-bias` (OPERATOR-RUN, needs the weights; never the
//  microphone): measures the contextual-biasing weight on the operator's own
//  recordings, and the calibration ledger the daemon reads it back from.
//
//    jarvis-audiod bench-bias --phrase "hey jarvis" --phrase safari \
//        hey1.m4a="hey jarvis open safari" chat.m4a="so far so good" [--record]
//
//  `--target T` (repeatable) names what a POSITIVE must recall, when that is
//  not every phrase the decode is biased with: the wake calibration biases
//  with the live phrase list ("hey jarvis" among them) and judges on the name
//  alone, so a clip that drops "hey" but hears "jarvis" counts as heard.
//  Without it, the targets are the phrases.
//
//  Each FILE (anything AVAudioFile reads — a QuickTime voice memo will do) is
//  transcribed with no bias and then at every weight of the sweep (`--weights`,
//  default: the weight in force and a doubling ladder around it). A file whose
//  expected text contains a phrase is a POSITIVE: it is recalled when every
//  such phrase appears in the transcript. A file whose expected text contains
//  none is a NEGATIVE: it must come out exactly as it did unbiased — a change
//  is a false insertion. The recommendation is the smallest weight with the
//  best recall and no false insertion; `--record` appends it to
//  `<runtime dir>/asr_bias.jsonl` (append-only, schema `asr_bias.1`, keyed by
//  the input device's acoustic profile, `BiasCalibrationLedger.profile`), which
//  the daemon uses when the operator has not set
//  `JARVIS_AUDIOD_STT_BIAS_WEIGHT`. A record is written only when at least one
//  positive and one negative were measured: an unchecked weight is not a
//  calibration.

@preconcurrency import AVFoundation
import Foundation

public enum BiasCalibrationLedger {
    public static let name = "asr_bias.jsonl"
    public static let schema = "asr_bias.2"
    /// Records keyed by the device's name alone; still read when no record of
    /// the device's profile exists.
    static let legacySchema = "asr_bias.1"

    /// The acoustic profile a weight is measured for: the input device (its
    /// Core Audio UID, else its name, marked so the two cannot collide), how it
    /// is attached, and the rate its hardware runs at. The same headset on its
    /// hands-free link runs at a narrowband rate: a different profile, measured
    /// on its own. One rule, read by the daemon, the bench and (through the
    /// daemon's status) the backend.
    public static func profile(device: String, uid: String, transport: String, rate: Double) -> String {
        let id = uid.isEmpty ? "name:\(device)" : uid
        let hz = rate.isFinite && rate > 0 ? String(Int(rate.rounded())) : "?"
        return "\(id)|\(transport.isEmpty ? "?" : transport)|\(hz)"
    }

    public static func profile(of g: GraphFormat) -> String {
        profile(device: g.inputDevice, uid: g.inputDeviceUID, transport: g.inputTransport, rate: g.rawRate)
    }

    @discardableResult
    public static func append(directory: URL, record: [String: Any]) -> URL? {
        var rec = record
        rec["schema"] = schema
        rec["at"] = ISO8601DateFormatter().string(from: Date())
        guard let d = try? JSONSerialization.data(withJSONObject: rec, options: [.sortedKeys]) else { return nil }
        let url = directory.appendingPathComponent(name)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: url.path) { FileManager.default.createFile(atPath: url.path, contents: nil) }
        guard let h = try? FileHandle(forWritingTo: url) else { return nil }
        h.seekToEndOfFile(); h.write(d); h.write(Data("\n".utf8)); try? h.close()
        return url
    }

    /// The latest recommended weight measured for `profile`; failing that, the
    /// latest measured on a device of that name without a profile; else nil.
    public static func latestWeight(directory: URL, profile: String?, device: String) -> Double? {
        guard let text = try? String(contentsOf: directory.appendingPathComponent(name), encoding: .utf8) else { return nil }
        var byName: Double?
        for line in text.split(separator: "\n").reversed() {
            guard let o = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any],
                  let sc = o["schema"] as? String, sc == schema || sc == legacySchema,
                  let w = o["weight_per_token"] as? Double, w.isFinite, w >= 0 else { continue }
            if let p = profile, o["profile"] as? String == p { return w }
            if byName == nil, o["profile"] == nil, o["input_device"] as? String == device { byName = w }
        }
        return byName
    }
}

public enum BiasBench {
    public struct Sample: Sendable {
        public var path: String
        public var expected: String?
        public init(path: String, expected: String?) { self.path = path; self.expected = expected }
    }

    /// Lower-case words, as the backend's registry normalises phrases.
    static func words(_ s: String) -> [String] {
        s.lowercased().precomposedStringWithCanonicalMapping
            .split(whereSeparator: { !($0.isLetter || $0.isNumber || $0 == "'") }).map(String.init)
    }

    static func contains(_ hay: [String], _ needle: [String]) -> Bool {
        guard !needle.isEmpty, needle.count <= hay.count else { return false }
        return (0...(hay.count - needle.count)).contains { Array(hay[$0..<$0 + needle.count]) == needle }
    }

    /// 16 kHz mono (channel mean) of any file AVAudioFile reads.
    static func load(_ path: String) throws -> [Float] {
        let f = try AVAudioFile(forReading: URL(fileURLWithPath: path))
        let fmt = f.processingFormat
        guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(f.length)) else { return [] }
        try f.read(into: buf)
        let n = Int(buf.frameLength), ch = Int(fmt.channelCount)
        guard let data = buf.floatChannelData, n > 0, ch > 0 else { return [] }
        var mono = [Float](repeating: 0, count: n)
        for c in 0..<ch { for i in 0..<n { mono[i] += data[c][i] / Float(ch) } }
        return Resampler.convert(mono, from: fmt.sampleRate, to: 16_000)
    }

    static func transcribe(_ t: ParakeetTranscriber, _ audio: [Float], phrases: [String], weight: Double) async throws
        -> (String, BiasStats) {
        _ = await t.setContext(SpeechContext(phrases: phrases, weightPerToken: weight))
        await t.reset()
        _ = try await t.append(audio)
        let text = try await t.finish()
        return (text, await t.lastStats)
    }

    public static func run(config: AudioDaemonConfig, phrases: [String], samples: [Sample], weights: [Double]?,
                           record: Bool, device: String, profile: String? = nil,
                           targets: [String]? = nil) async throws -> [String: Any] {
        let store = try ModelStore.open(config.modelsDirectory)
        let t = try await ParakeetTranscriber(store: store, chunkMs: config.sttChunkMs,
                                              maxSymbolsPerFrame: config.sttMaxSymbolsPerFrame)
        let inForce = config.sttBiasWeight
            ?? BiasCalibrationLedger.latestWeight(directory: config.runtimeDirectory, profile: profile, device: device)
            ?? AudioDaemonConfig.defaultSttBiasWeight
        let sweep = (weights ?? [0.25, 0.5, 1, 2, 4].map { $0 * inForce }).filter { $0 > 0 }.sorted()
        // What a positive is judged on: the targets, else the phrases.
        let phraseWords = (targets.flatMap { $0.isEmpty ? nil : $0 } ?? phrases).map(words).filter { !$0.isEmpty }

        var audio: [[Float]] = []
        var baseline: [String] = []
        var files: [[String: Any]] = []
        for s in samples {
            let a = try load(s.path)
            audio.append(a)
            let (text, _) = try await transcribe(t, a, phrases: [], weight: 0)
            baseline.append(text)
            let exp = s.expected.map(words)
            let wanted = exp.map { e in phraseWords.filter { contains(e, $0) } } ?? []
            files.append(["file": s.path, "seconds": Double(a.count) / 16_000, "expected": s.expected ?? NSNull(),
                          "role": s.expected == nil ? "observed" : (wanted.isEmpty ? "negative" : "positive"),
                          "unbiased": text])
        }
        let positives = files.indices.filter { files[$0]["role"] as? String == "positive" }
        let negatives = files.indices.filter { files[$0]["role"] as? String == "negative" }

        var rows: [[String: Any]] = []
        var best: (w: Double, hits: Int)?
        for w in sweep {
            var hits = 0, inserted = 0
            var outs: [[String: Any]] = []
            for i in files.indices {
                let (text, stats) = try await transcribe(t, audio[i], phrases: phrases, weight: w)
                var o: [String: Any] = ["file": samples[i].path, "text": text, "forks": stats.forks,
                                        "accepted": stats.accepted, "rejected": stats.rejected,
                                        "abandoned": stats.abandoned, "deficits_per_letter": stats.deficitsPerLetter,
                                        // Every reading of the audio as a phrase, judged: what a
                                        // sound-based decision is measured from.
                                        "completions": stats.completions.map { c in
                                            ["phrase": c.phrase, "accepted": c.accepted,
                                             "deficit_per_letter": c.deficitPerLetter, "at_token": c.atToken,
                                             "start_frame": c.startFrame, "end_frame": c.endFrame] as [String: Any]
                                        }]
                if positives.contains(i), let e = samples[i].expected {
                    let wanted = phraseWords.filter { contains(words(e), $0) }
                    let ok = wanted.allSatisfy { contains(words(text), $0) }
                    o["recalled"] = ok
                    if ok { hits += 1 }
                }
                if negatives.contains(i) {
                    let changed = text != baseline[i]
                    o["false_insertion"] = changed
                    if changed { inserted += 1 }
                }
                outs.append(o)
            }
            rows.append(["weight_per_token": w, "recalled": hits, "positives": positives.count,
                         "false_insertions": inserted, "negatives": negatives.count, "files": outs])
            // A weight that recalls nothing is not a recommendation.
            if inserted == 0, hits > (best?.hits ?? 0) { best = (w, hits) }
        }
        let baselineHits = positives.filter { i in
            let wanted = phraseWords.filter { contains(words(samples[i].expected ?? ""), $0) }
            return wanted.allSatisfy { contains(words(baseline[i]), $0) }
        }.count

        var out: [String: Any] = ["phrases": phrases, "targets": targets ?? phrases,
                                  "input_device": device, "profile": profile ?? NSNull(),
                                  "weight_in_force": inForce,
                                  "files": files, "sweep": rows, "unbiased_recalled": baselineHits,
                                  "per_letter_divisor": t.vocabularyMeanLetters]
        if let b = best {
            out["recommended_weight_per_token"] = b.w
            out["recommended_recalled"] = b.hits
        } else {
            out["recommended_weight_per_token"] = NSNull()
        }
        if record {
            if let b = best, !positives.isEmpty, !negatives.isEmpty {
                var rec: [String: Any] = [
                    "input_device": device, "weight_per_token": b.w, "recalled": b.hits, "positives": positives.count,
                    "negatives": negatives.count, "unbiased_recalled": baselineHits, "phrases": phrases,
                ]
                if let p = profile { rec["profile"] = p }
                if let t = targets, !t.isEmpty { rec["targets"] = t }
                let url = BiasCalibrationLedger.append(directory: config.runtimeDirectory, record: rec)
                out["ledger"] = url?.path ?? NSNull()
            } else {
                out["ledger"] = NSNull()
                out["not_recorded"] = "a calibration needs at least one positive and one negative file, and a weight that recalls a phrase with no false insertion"
            }
        }
        return out
    }
}
