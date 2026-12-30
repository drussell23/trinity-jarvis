//  PreRoll.swift
//  JARVISAudio
//
//  How far back from the VAD's trigger an utterance really began — derived,
//  never a constant.
//
//  THE DERIVATION
//  --------------
//  A VAD fires late by construction. With an analysis window of W samples, a
//  hop of H and K consecutive speech windows required, filling those K windows
//  takes W + (K − 1)·H after the onset — IF the onset lands on a window
//  boundary. It lands anywhere: an onset just before a window ends leaves that
//  window mostly silent, it does not fire, and the decision moves one hop
//  later. So the worst case the window grid itself imposes is
//
//      structural = W + K·H                        (in seconds, at the VAD's rate)
//
//  (measured in the tests: Silero's geometry, 4096/4096 at 16 kHz, produced a
//  290 ms delay — beyond W alone), plus whatever the model's own inference
//  took to answer. That is the floor
//  physics sets. On top of it, real onsets land anywhere inside the first
//  window and soft onsets (a breathy "h", a fricative) score below threshold
//  for a window or two, so the OBSERVED delay varies. Each trigger is followed
//  by a trace-back that finds where energy actually rose above the noise floor
//  (`OnsetTraceBack`); the difference between that onset and the trigger is one
//  observation of the delay.
//
//  Those observations feed the same estimator the repo already uses for a
//  deadline that has to track a path (`link_transport.RttEstimator`,
//  Jacobson/Karels — RFC 6298 gains): smoothed delay plus four deviations.
//  The pre-roll is then
//
//      max(floor, structural + inference, srtt + 4·rttvar)  clamped to ceiling
//
//  so the operator's 500 ms is a floor in configuration, the window geometry is
//  read from the model actually loaded, and the margin is learned.

import Foundation

/// The VAD geometry the derivation starts from — read from the loaded model.
public struct VADGeometry: Sendable, Equatable {
    public var windowSamples: Int
    public var hopSamples: Int
    public var sampleRate: Double
    public var onsetWindows: Int

    public init(windowSamples: Int, hopSamples: Int, sampleRate: Double, onsetWindows: Int) {
        self.windowSamples = windowSamples
        self.hopSamples = hopSamples
        self.sampleRate = sampleRate
        self.onsetWindows = max(1, onsetWindows)
    }

    /// W + K·H, in seconds: the window fill plus one hop of grid alignment.
    public var structuralLatency: Double {
        Double(windowSamples + onsetWindows * hopSamples) / sampleRate
    }
}

/// Jacobson/Karels over observed onset delays. Not thread-safe; owned by the
/// ears' actor.
public struct PreRollEstimator: Sendable {
    public private(set) var geometry: VADGeometry
    public let floorSeconds: Double
    public let ceilingSeconds: Double
    /// Observed onset delays (`JacobsonKarels`, RFC 6298 gains).
    public private(set) var delay = JacobsonKarels()
    public var srtt: Double? { delay.mean }
    public var rttvar: Double { delay.deviation }
    public var observations: Int { delay.observations }
    /// Smoothed model inference time per window (the VAD answers late by this too).
    public private(set) var inferenceSeconds: Double = 0

    public init(geometry: VADGeometry, floorMs: Double, ceilingMs: Double) {
        self.geometry = geometry
        floorSeconds = max(0, floorMs) / 1000
        ceilingSeconds = max(floorSeconds, ceilingMs / 1000)
    }

    public mutating func update(geometry g: VADGeometry) { geometry = g }

    /// One observed trigger delay (trigger time minus traced onset), seconds.
    public mutating func observe(delay: Double) {
        guard delay.isFinite, delay >= 0 else { return }
        // A delay past the ceiling is a trace-back that found the wrong onset
        // (speech that started inside an earlier utterance); feeding it would
        // inflate the margin for every later utterance.
        guard delay <= ceilingSeconds else { return }
        self.delay.observe(delay)
    }

    public mutating func observe(inference seconds: Double) {
        guard seconds.isFinite, seconds >= 0 else { return }
        let a = JacobsonKarels.alpha
        inferenceSeconds = inferenceSeconds == 0 ? seconds : (1 - a) * inferenceSeconds + a * seconds
    }

    /// The pre-roll to reach back, seconds.
    public var preRollSeconds: Double {
        let structural = geometry.structuralLatency + inferenceSeconds
        let learned = srtt.map { $0 + 4 * rttvar } ?? 0
        return min(ceilingSeconds, max(floorSeconds, structural, learned))
    }

    public func preRollFrames(at rate: Double) -> Int { Int((preRollSeconds * rate).rounded(.up)) }

    public var snapshot: [String: Double] {
        ["preroll_ms": preRollSeconds * 1000,
         "structural_ms": geometry.structuralLatency * 1000,
         "inference_ms": inferenceSeconds * 1000,
         "srtt_ms": (srtt ?? 0) * 1000,
         "rttvar_ms": rttvar * 1000,
         "observations": Double(observations)]
    }
}

/// Where speech really began, traced back from a VAD trigger.
///
/// Short-term energy in frames of `frameSeconds`. The noise floor is the
/// median frame energy of the OLDEST part of the searched span that holds
/// sound (before speech can have started); onset is the first frame of the final run of frames that
/// stays above floor·10^(snr/10) up to the trigger. Pure function, tested on
/// synthetic signals.
public enum OnsetTraceBack {

    public struct Result: Sendable, Equatable {
        /// Offset of the onset from the start of `samples`.
        public var onsetIndex: Int
        /// The room's energy before the speech; nil when the speech rose out
        /// of silence -- no room was heard, and none is reported.
        public var noiseFloor: Float?
    }

    /// `silence`: the mean square under which a frame is digital silence (the
    /// policy's `noise_floor.digital_silence_dbfs`, linear) -- samples the
    /// capture never held, a muted device. Such a frame is no part of the
    /// room: the floor is read from the oldest of the frames that hold sound.
    /// (Read from every frame, a span that began before the capture did gave a
    /// floor of nothing: the onset was traced to the first sound of any kind,
    /// and the room was reported 300 dB under the speech.)
    public static func trace(_ samples: [Float], sampleRate: Double, snrDb: Double,
                             frameSeconds: Double = 0.01, floorFraction: Double = 0.25,
                             silence: Float = 0) -> Result? {
        let frame = max(1, Int(sampleRate * frameSeconds))
        let n = samples.count / frame
        guard n >= 4 else { return nil }
        let energy = frameEnergies(samples, frame: frame, count: n)
        let sound: (Float) -> Bool = { $0 > 0 && $0 >= silence }
        let heard = energy.filter(sound)
        guard !heard.isEmpty else { return nil }                // nothing but silence: no room, no onset
        let floorFrames = max(1, Int(Double(heard.count) * floorFraction))
        let floor = heard.prefix(floorFrames).sorted()[floorFrames / 2]
        let bar = floor * Float(pow(10, snrDb / 10))
        // Allow a short dip (a stop consonant's closure) inside the run.
        let dip = max(1, Int(0.03 / frameSeconds))
        if let onset = runStart(energy, dip: dip, loud: { $0 > bar }) {
            return Result(onsetIndex: onset * frame, noiseFloor: floor)
        }
        // No rise over what was heard: it was speech from its first frame.
        // Where silence stands before it the onset is where the sound begins
        // (and no room was heard); a span that began mid-speech has neither.
        guard let onset = runStart(energy, dip: dip, loud: sound), onset > 0 else { return nil }
        return Result(onsetIndex: onset * frame, noiseFloor: nil)
    }

    private static func frameEnergies(_ samples: [Float], frame: Int, count n: Int) -> [Float] {
        var energy = [Float](repeating: 0, count: n)
        samples.withUnsafeBufferPointer { p in
            for i in 0..<n {
                var e: Float = 0
                let b = i * frame
                for j in 0..<frame { let v = p[b + j]; e += v * v }
                energy[i] = e / Float(frame)
            }
        }
        return energy
    }

    /// The first frame of the final run of `loud` frames up to the trigger
    /// (the last frame), a dip of at most `dip` frames inside it allowed;
    /// nil when no frame is loud.
    private static func runStart(_ energy: [Float], dip: Int, loud: (Float) -> Bool) -> Int? {
        var i = energy.count - 1
        guard loud(energy[i]) else {
            // The trigger frame itself is quiet (a soft tail): find the last loud frame.
            guard let last = energy.lastIndex(where: loud) else { return nil }
            i = last
            while i > 0 && loud(energy[i - 1]) { i -= 1 }
            return i
        }
        var gap = 0
        var onset = i
        while i > 0 {
            i -= 1
            if loud(energy[i]) { onset = i; gap = 0 } else { gap += 1; if gap > dip { break } }
        }
        return onset
    }
}
