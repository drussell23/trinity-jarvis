//  StubModels.swift
//  JARVISAudio
//
//  Deterministic stand-ins for the three models, for the tests and for
//  `jarvis-audiod run --offline` where weights are absent. They are never used
//  by a normal `run`: that fails fast when the verified store is incomplete.
//
//  The stub VAD is an energy detector with Silero's GEOMETRY (4096-sample
//  windows at 16 kHz), so the pre-roll derivation and the onset trace-back are
//  exercised with the same latencies the real model has.

import Foundation

public actor EnergyVAD: VoiceActivityModel {
    public nonisolated let geometry: VADGeometry
    /// Mean-square level that maps to probability 0.5.
    private let halfLevel: Float

    public init(windowSamples: Int = 4096, onsetWindows: Int = 1, halfLevel: Float = 1e-4) {
        geometry = VADGeometry(windowSamples: windowSamples, hopSamples: windowSamples, sampleRate: 16_000,
                               onsetWindows: onsetWindows)
        self.halfLevel = halfLevel
    }

    public func reset() async {}

    public func probability(_ window: [Float]) async throws -> Float {
        var e: Float = 0
        for v in window { e += v * v }
        e /= Float(max(1, window.count))
        return e / (e + halfLevel)            // 0.5 at halfLevel, → 1 when loud
    }
}

/// "Complete" once asked — the max-silence and probe paths are what tests drive.
public struct FixedTurn: TurnCompletionModel {
    public let inputSeconds: Double = 8
    public let probability: Float
    public init(probability: Float = 0.9) { self.probability = probability }
    public func completionProbability(_ audio: [Float]) async throws -> Float { probability }
}

/// Reports how much audio it heard, so tests can see the pre-roll reached STT.
public actor CountingTranscriber: StreamingTranscriber {
    public private(set) var samples = 0
    public private(set) var finished: [Int] = []
    public init() {}
    public func reset() async { samples = 0 }
    public func append(_ s: [Float]) async throws -> String { samples += s.count; return "" }
    public func finish() async throws -> String {
        finished.append(samples)
        let n = samples
        samples = 0
        return "<\(n) samples>"
    }
}
