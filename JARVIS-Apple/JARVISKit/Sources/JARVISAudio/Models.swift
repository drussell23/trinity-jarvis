//  Models.swift
//  JARVISAudio
//
//  The three local models behind protocols, so the pipeline is tested with
//  stubs where weights are absent and runs the real ones where they are.
//
//    VAD   Silero v6.2.1 (FluidAudio's Core ML build, ANE)
//    STT   Parakeet realtime EOU 120M (FluidAudio, Core ML streaming, ANE)
//    Turn  Smart Turn v3.2 (ONNX Runtime; its only official release is ONNX —
//          pipecat-ai/smart-turn-v3. A third-party Core ML conversion exists
//          (aufklarer/Smart-Turn-v3.2-CoreML); it is not used, because its
//          provenance is not the model's authors. The execution provider is
//          configurable (cpu | coreml) so the two can be measured on this Mac:
//          `jarvis-audiod bench-models`.)
//
//  All three load from the verified local store (`ModelStore`) and fail fast
//  when it is incomplete. Nothing here downloads.

@preconcurrency import AVFoundation
@preconcurrency import CoreML
import FluidAudio
import Foundation
import OnnxRuntimeBindings

// MARK: - Protocols

public protocol VoiceActivityModel: Sendable {
    /// Window/hop at the model's rate (16 kHz).
    var geometry: VADGeometry { get }
    func reset() async
    /// Speech probability of one window of exactly `geometry.windowSamples`.
    func probability(_ window: [Float]) async throws -> Float
}

public protocol TurnCompletionModel: Sendable {
    /// Seconds of audio the model looks at (from its contract).
    var inputSeconds: Double { get }
    /// Probability that the turn is complete, given the turn's audio so far (16 kHz).
    func completionProbability(_ audio: [Float]) async throws -> Float
}

public protocol StreamingTranscriber: Sendable {
    func reset() async
    /// Feed 16 kHz mono samples; returns the current partial transcript.
    func append(_ samples: [Float]) async throws -> String
    /// Flush and return the final transcript; the transcriber is reset after.
    func finish() async throws -> String
    /// Phrases to favour (ContextBias.swift). Takes effect at the next
    /// `reset` — the VAD onset — so an utterance is decoded under ONE context,
    /// snapshotted when it began. nil: this transcriber cannot be biased.
    func setContext(_ context: SpeechContext) async -> SpeechContextReport?
    /// What the bias did in the utterance the last `finish` returned. nil:
    /// this transcriber is not biased, so nothing was considered.
    func lastBias() async -> BiasStats?
    /// How sure the recogniser was of the utterance the last `finish`
    /// returned, word by word, and what else it heard. nil: this transcriber
    /// does not say.
    func lastRecognition() async -> RecognitionEvidence?
}

extension StreamingTranscriber {
    public func setContext(_ context: SpeechContext) async -> SpeechContextReport? { nil }
    public func lastBias() async -> BiasStats? { nil }
    public func lastRecognition() async -> RecognitionEvidence? { nil }
}

/// The recogniser's own confidence in one utterance, from the scores its
/// decode already computed (`TokenEvidence`): per word, the probability of
/// its least sure token and the mean over its tokens, and the word as the
/// recogniser would have spelled it with each alternative at that token.
/// Probabilities, 0...1. `alternatives` are single substitutions at the
/// weakest token -- what the model nearly heard -- not a re-decoded beam.
public struct RecognitionEvidence: Sendable, Codable, Equatable {
    public struct Alternative: Sendable, Codable, Equatable {
        public var text: String
        /// How much less probable than the word heard, as a log-probability difference (<= 0).
        public var deltaLogProb: Double
        enum CodingKeys: String, CodingKey { case text, deltaLogProb = "delta_log_prob" }
    }
    public struct Word: Sendable, Codable, Equatable {
        public var text: String
        public var confidence: Double
        public var meanConfidence: Double
        public var alternatives: [Alternative]
        enum CodingKeys: String, CodingKey { case text, confidence, meanConfidence = "mean_confidence", alternatives }
    }
    public var words: [Word]
    /// exp(mean log-probability over every token of the utterance).
    public var confidence: Double
    /// The least sure word's confidence (1 with no words).
    public var minWordConfidence: Double
    enum CodingKeys: String, CodingKey { case words, confidence, minWordConfidence = "min_word_confidence" }
}

/// What the backend asked the transcriber to favour.
public struct SpeechContext: Sendable, Equatable {
    /// Normalised phrases (lower-case words), ranked; already bounded.
    public var phrases: [String]
    /// Log-probability bonus per token of a phrase (0 disables).
    public var weightPerToken: Double
    public init(phrases: [String], weightPerToken: Double) {
        self.phrases = phrases
        self.weightPerToken = weightPerToken
    }
}

/// What the transcriber made of it.
public struct SpeechContextReport: Sendable, Equatable, Codable {
    /// Distinct phrases it can match.
    public var phrases: Int
    public var weightPerToken: Double
    /// The weight per letter the decoder applies (per token ÷ the vocabulary's
    /// mean letters per piece).
    public var perLetter: Double
    public var active: Bool

    enum CodingKeys: String, CodingKey {
        case phrases, active
        case weightPerToken = "weight_per_token", perLetter = "per_letter"
    }
}

// MARK: - Silero (FluidAudio)

public actor SileroVAD: VoiceActivityModel {
    public nonisolated let geometry: VADGeometry
    private let manager: VadManager
    private var state: VadStreamState

    public init(store: ModelStore, onsetWindows: Int, computeUnits: MLComputeUnits = .cpuAndNeuralEngine) async throws {
        let (model, root) = try store.verified(role: "vad")
        let cfg = MLModelConfiguration()
        cfg.computeUnits = computeUnits
        let ml = try await MLModel.load(contentsOf: store.loadURL(model, root: root), configuration: cfg)
        // The threshold is applied by the caller (`VoiceActivityGate`) so the
        // operator's setting is the one in force, not the library's default.
        manager = VadManager(config: VadConfig(defaultThreshold: 0.5, computeUnits: computeUnits), vadModel: ml)
        state = VadStreamState.initial()
        geometry = VADGeometry(windowSamples: VadManager.chunkSize, hopSamples: VadManager.chunkSize,
                               sampleRate: Double(VadManager.sampleRate), onsetWindows: onsetWindows)
    }

    public func reset() async { state = VadStreamState.initial() }

    public func probability(_ window: [Float]) async throws -> Float {
        let r = try await manager.processStreamingChunk(window, state: state)
        state = r.state
        return r.probability
    }
}

// MARK: - Parakeet EOU (FluidAudio models, our biased decode — ParakeetStream.swift)

public actor ParakeetTranscriber: StreamingTranscriber {
    private let stream: ParakeetEouStream
    /// Built when the backend sends a context; applied at the next reset.
    private var pending: BiasContext?
    /// What the bias did in the last finished utterance.
    public private(set) var lastStats = BiasStats()
    /// How sure the recogniser was of it.
    public private(set) var lastEvidence: RecognitionEvidence? = nil
    /// The vocabulary's mean letters per piece (per-token → per-letter weight).
    public nonisolated let vocabularyMeanLetters: Double

    public init(store: ModelStore, chunkMs: Int, maxSymbolsPerFrame: Int, maxAlternatives: Int = 0) async throws {
        let (model, root) = try store.verified(role: "stt") { $0.contract["chunk_ms"]?.double == Double(chunkMs) }
        let size: StreamingChunkSize
        switch chunkMs {
        case 320: size = .ms320
        case 1280: size = .ms1280
        default: size = .ms160
        }
        let cfg = MLModelConfiguration()
        cfg.computeUnits = .cpuAndNeuralEngine
        stream = try await ParakeetEouStream(directory: root, loads: model.loads, chunk: size, configuration: cfg,
                                             maxSymbolsPerFrame: maxSymbolsPerFrame, maxAlternatives: maxAlternatives)
        vocabularyMeanLetters = stream.vocabulary.meanLettersPerPiece
        try stream.reset(context: nil)
    }

    public func reset() async {
        try? stream.reset(context: pending)
    }

    public func append(_ samples: [Float]) async throws -> String {
        guard !samples.isEmpty else { return stream.text }
        return try stream.append(samples)
    }

    public func finish() async throws -> String {
        let text = try stream.finish()
        lastStats = stream.stats
        lastEvidence = stream.recognition
        await reset()
        return text
    }

    public func lastBias() async -> BiasStats? { lastStats }

    public func lastRecognition() async -> RecognitionEvidence? { lastEvidence }

    public func setContext(_ context: SpeechContext) async -> SpeechContextReport? {
        pending = BiasContext.make(phrases: context.phrases, weightPerToken: context.weightPerToken,
                                   vocabulary: stream.vocabulary)
        return SpeechContextReport(phrases: pending?.trie.count ?? BiasTrie(phrases: context.phrases).count,
                                   weightPerToken: context.weightPerToken,
                                   perLetter: pending?.perLetter ?? 0, active: pending != nil)
    }
}

// MARK: - Smart Turn v3 (ONNX Runtime)

public final class SmartTurnONNX: TurnCompletionModel, @unchecked Sendable {
    // @unchecked: the session is only ever run on `queue`, serially.

    public let inputSeconds: Double
    private let session: ORTSession
    private let inputName: String
    private let mel: WhisperLogMel
    private let queue = DispatchQueue(label: "com.jarvis.audiod.smartturn", qos: .userInitiated)

    public init(store: ModelStore, executionProvider: String) throws {
        let (model, root) = try store.verified(role: "turn")
        guard let seconds = model.contract["input_seconds"]?.double, seconds > 0,
              let rate = model.contract["sample_rate"]?.double, rate == 16_000 else {
            throw ModelStoreError.badContract("smart_turn contract needs input_seconds and a 16 kHz rate")
        }
        inputSeconds = seconds
        inputName = model.contract["input_name"]?.string ?? "input_features"
        let env = try ORTEnv(loggingLevel: .warning)
        let opts = try ORTSessionOptions()
        // The reference inference: sequential, one inter-op thread, full graph optimisation.
        try opts.setGraphOptimizationLevel(.all)
        try opts.setIntraOpNumThreads(1)
        if executionProvider == "coreml" {
            try opts.appendCoreMLExecutionProvider(with: ORTCoreMLExecutionProviderOptions())
        }
        session = try ORTSession(env: env, modelPath: store.loadURL(model, root: root).path, sessionOptions: opts)
        mel = WhisperLogMel(frames: Int((seconds * 16_000).rounded()) / 160)
    }

    public func completionProbability(_ audio: [Float]) async throws -> Float {
        try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Float, Error>) in
            queue.async { [self] in
                do {
                    var feats = mel.features(audio)
                    let data = NSMutableData(bytes: &feats, length: feats.count * MemoryLayout<Float>.size)
                    let input = try ORTValue(tensorData: data, elementType: .float,
                                             shape: [1, NSNumber(value: mel.nMels), NSNumber(value: mel.frames)])
                    let outNames = try session.outputNames()
                    let out = try session.run(withInputs: [inputName: input], outputNames: Set(outNames), runOptions: nil)
                    guard let first = outNames.first, let v = out[first] else {
                        throw ModelStoreError.badContract("smart_turn produced no output")
                    }
                    let d = try v.tensorData() as Data
                    let p = d.withUnsafeBytes { $0.load(as: Float.self) }
                    cont.resume(returning: p)
                } catch {
                    cont.resume(throwing: error)
                }
            }
        }
    }
}
