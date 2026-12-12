//  ParakeetStream.swift
//  JARVISAudio
//
//  The Parakeet realtime EOU 120M streaming pipeline, decoded by
//  `BiasedGreedyDecoder` (ContextBias.swift).
//
//  FluidAudio's `StreamingEouAsrManager` cannot be biased: its chunk step and
//  its `RnntDecoder` are private, and the decoder reads only the joint's
//  argmax. So this drives the same pieces from the outside — FluidAudio's
//  public NeMo-matching mel front end (`AudioMelSpectrogram`), its streaming
//  geometry (`StreamingChunkSize`), its tokenizer, and the same three Core ML
//  models from the verified store — with the reference's chunking (a chunk of
//  `chunkSamples`, advanced by `shiftSamples`, `validOutputLen` encoder frames
//  decoded per chunk, the encoder's caches looped back) and its greedy rule
//  (the joint's argmax, at most `JARVIS_AUDIOD_STT_MAX_SYMBOLS` symbols per
//  frame, stop the chunk at `<EOU>`). With no context the transcript is the
//  reference's. Cache and state shapes are read from the models' own input
//  descriptions, not restated.
//
//  One deliberate difference: the reference runs the prediction network on
//  EVERY step, also after a blank, with the same inputs; its output depends
//  only on the last emitted token and the LSTM state, so here it runs once per
//  emission and is reused — identical numbers, fewer dispatches.

@preconcurrency import CoreML
import FluidAudio
import Foundation

/// *body* in an autorelease pool of its own, drained when it returns. Every
/// Core ML prediction hands back autoreleased objects whose buffers are
/// IOSurfaces; a decode that never returns to a run loop (the bench's sweep:
/// clip after clip, weight after weight, in one task) kept all of them until
/// Core ML could allocate no more and aborted ("Failed to allocate memory
/// IOSurface object", 2026-11-30 and 2026-12-01: past ~300 decodes in one
/// process). What a call keeps is returned, retained; the rest is freed now.
@inline(__always)
func drained<T>(_ body: () throws -> T) rethrows -> T {
    try autoreleasepool(invoking: body)
}

enum ParakeetStreamError: Error, CustomStringConvertible {
    case missingOutput(String)
    case missingInput(String)

    var description: String {
        switch self {
        case .missingOutput(let n): return "Parakeet model produced no \(n)"
        case .missingInput(let n): return "Parakeet model has no input \(n)"
        }
    }
}

/// The EOU model's prediction network + joint as a `TransducerStepModel`.
final class ParakeetEouModel: TransducerStepModel {
    typealias Frame = MLMultiArray            // [1, D, 1]

    /// The prediction network's output for the last emitted token, and the
    /// LSTM state that output was computed in (what the next token is fed with).
    struct State {
        let decoderStep: MLMultiArray         // [1, H, 1]
        let h: MLMultiArray
        let c: MLMultiArray
    }

    private let decoder: MLModel
    private let joint: MLModel
    private let blank: Int
    private var initial: State?

    init(decoder: MLModel, joint: MLModel, blank: Int) {
        self.decoder = decoder
        self.joint = joint
        self.blank = blank
    }

    func initialState() throws -> State {
        if let initial { return initial }
        let h = try Self.zeros(decoder, "h_in"), c = try Self.zeros(decoder, "c_in")
        let s = try run(token: blank, h: h, c: c)
        initial = s
        return s
    }

    func advance(_ state: State, emitting token: Int) throws -> State {
        try run(token: token, h: state.h, c: state.c)
    }

    func scores(_ frame: MLMultiArray, _ state: State) throws -> JointScores {
        try drained { try scoresOnce(frame, state) }
    }

    private func scoresOnce(_ frame: MLMultiArray, _ state: State) throws -> JointScores {
        let out = try joint.prediction(from: MLDictionaryFeatureProvider(dictionary: [
            "encoder_step": MLFeatureValue(multiArray: frame),
            "decoder_step": MLFeatureValue(multiArray: state.decoderStep),
        ]))
        func array(_ n: String) throws -> MLMultiArray {
            guard let a = out.featureValue(for: n)?.multiArrayValue else { throw ParakeetStreamError.missingOutput(n) }
            return a
        }
        let best = try array("token_id")[0].intValue
        let prob = try array("token_prob")[0].floatValue
        let idsA = try array("top_k_ids"), logitsA = try array("top_k_logits")
        let k = min(idsA.count, logitsA.count)
        var ids = [Int](), logits = [Float]()
        ids.reserveCapacity(k); logits.reserveCapacity(k)
        for i in 0..<k { ids.append(idsA[i].intValue); logits.append(logitsA[i].floatValue) }
        // token_prob is the softmax of the argmax, so its log-probability is
        // log(token_prob) and the normaliser follows from its logit.
        let bestLogit = ids.firstIndex(of: best).map { logits[$0] } ?? (logits.max() ?? 0)
        let logZ = prob > 0 ? bestLogit - log(prob) : bestLogit
        return JointScores(ids: ids, logits: logits, best: best, logZ: logZ)
    }

    private func run(token: Int, h: MLMultiArray, c: MLMultiArray) throws -> State {
        try drained { try runOnce(token: token, h: h, c: c) }
    }

    private func runOnce(token: Int, h: MLMultiArray, c: MLMultiArray) throws -> State {
        let targets = try MLMultiArray(shape: [1, 1], dataType: .int32)
        targets[0] = NSNumber(value: Int32(token))
        let length = try MLMultiArray(shape: [1], dataType: .int32)
        length[0] = 1
        let out = try decoder.prediction(from: MLDictionaryFeatureProvider(dictionary: [
            "targets": MLFeatureValue(multiArray: targets),
            "target_length": MLFeatureValue(multiArray: length),
            "h_in": MLFeatureValue(multiArray: h),
            "c_in": MLFeatureValue(multiArray: c),
        ]))
        guard let d = out.featureValue(for: "decoder")?.multiArrayValue else { throw ParakeetStreamError.missingOutput("decoder") }
        guard let hOut = out.featureValue(for: "h_out")?.multiArrayValue else { throw ParakeetStreamError.missingOutput("h_out") }
        guard let cOut = out.featureValue(for: "c_out")?.multiArrayValue else { throw ParakeetStreamError.missingOutput("c_out") }
        // The decoder emits [1, H, T]; NeMo (and the reference) use the last frame.
        return State(decoderStep: try Self.frame(d, at: d.shape[2].intValue - 1), h: hOut, c: cOut)
    }

    /// Column `t` of a [1, D, T] array as a fresh [1, D, 1] Float32 array (stride-aware).
    static func frame(_ a: MLMultiArray, at t: Int) throws -> MLMultiArray {
        let d = a.shape[1].intValue
        let out = try MLMultiArray(shape: [1, NSNumber(value: d), 1], dataType: .float32)
        let s1 = a.strides[1].intValue, s2 = a.strides[2].intValue
        let dst = out.dataPointer.bindMemory(to: Float.self, capacity: d)
        switch a.dataType {
        case .float32:
            let src = a.dataPointer.bindMemory(to: Float.self, capacity: a.count)
            for i in 0..<d { dst[i] = src[i * s1 + t * s2] }
        default:
            for i in 0..<d { dst[i] = a[[0, NSNumber(value: i), NSNumber(value: t)]].floatValue }
        }
        return out
    }

    /// A zero array of the model input's own shape and type.
    static func zeros(_ m: MLModel, _ input: String) throws -> MLMultiArray {
        guard let c = m.modelDescription.inputDescriptionsByName[input]?.multiArrayConstraint else {
            throw ParakeetStreamError.missingInput(input)
        }
        let a = try MLMultiArray(shape: c.shape, dataType: c.dataType)
        a.withUnsafeMutableBytes { bytes, _ in
            if let base = bytes.baseAddress { memset(base, 0, bytes.count) }
        }
        return a
    }
}

/// One streaming utterance at a time: audio in, (biased) transcript out.
final class ParakeetEouStream {
    let tokenizer: Tokenizer
    let vocabulary: TransducerVocabulary
    private let encoder: MLModel
    private let chunk: StreamingChunkSize
    private let mel = AudioMelSpectrogram()
    private let decoder: BiasedGreedyDecoder<ParakeetEouModel>
    private var buffer: [Float] = []
    private var preCache: MLMultiArray
    private var cacheChannel: MLMultiArray
    private var cacheTime: MLMultiArray
    private var cacheLen: MLMultiArray

    init(directory: URL, loads: [String], chunk: StreamingChunkSize, configuration: MLModelConfiguration,
         maxSymbolsPerFrame: Int, maxAlternatives: Int = 0) async throws {
        func url(_ name: String) throws -> URL {
            // Only files the verified lock lists are opened.
            guard loads.contains(name) else { throw ModelStoreError.badContract("stt lock does not list \(name)") }
            return directory.appendingPathComponent(name)
        }
        encoder = try await MLModel.load(contentsOf: url("streaming_encoder.mlmodelc"), configuration: configuration)
        let dec = try await MLModel.load(contentsOf: url("decoder.mlmodelc"), configuration: configuration)
        let joint = try await MLModel.load(contentsOf: url("joint_decision.mlmodelc"), configuration: configuration)
        tokenizer = try Tokenizer(vocabPath: url("vocab.json"))
        vocabulary = TransducerVocabulary(pieces: tokenizer.vocabulary)
        self.chunk = chunk
        decoder = try BiasedGreedyDecoder(model: ParakeetEouModel(decoder: dec, joint: joint, blank: vocabulary.blank),
                                          vocabulary: vocabulary, maxSymbolsPerFrame: maxSymbolsPerFrame,
                                          maxAlternatives: maxAlternatives)
        preCache = try ParakeetEouModel.zeros(encoder, "pre_cache")
        cacheChannel = try ParakeetEouModel.zeros(encoder, "cache_last_channel")
        cacheTime = try ParakeetEouModel.zeros(encoder, "cache_last_time")
        cacheLen = try ParakeetEouModel.zeros(encoder, "cache_last_channel_len")
    }

    var stats: BiasStats { decoder.stats }
    var text: String { tokenizer.decode(ids: decoder.tokens) }
    /// The utterance's recognition evidence, word by word (see `RecognitionEvidence.make`).
    var recognition: RecognitionEvidence {
        RecognitionEvidence.make(evidence: decoder.evidence, vocabulary: vocabulary) { tokenizer.decode(ids: $0) }
    }

    func reset(context: BiasContext?) throws {
        buffer.removeAll()
        preCache = try ParakeetEouModel.zeros(encoder, "pre_cache")
        cacheChannel = try ParakeetEouModel.zeros(encoder, "cache_last_channel")
        cacheTime = try ParakeetEouModel.zeros(encoder, "cache_last_time")
        cacheLen = try ParakeetEouModel.zeros(encoder, "cache_last_channel_len")
        try decoder.reset(context: context)
    }

    func append(_ samples: [Float]) throws -> String {
        buffer.append(contentsOf: samples)
        while buffer.count >= chunk.chunkSamples {
            try process(Array(buffer.prefix(chunk.chunkSamples)))
            buffer.removeFirst(min(chunk.shiftSamples, buffer.count))
        }
        return text
    }

    /// The final transcript: what is left is zero-padded to one chunk and
    /// decoded (as the reference does); an open phrase branch is abandoned.
    func finish() throws -> String {
        if !buffer.isEmpty {
            let padded = buffer + [Float](repeating: 0, count: max(0, chunk.chunkSamples - buffer.count))
            try process(Array(padded.prefix(chunk.chunkSamples)))
            buffer.removeAll()
        }
        decoder.finish()
        return text
    }

    private func process(_ samples: [Float]) throws {
        try drained { try processOnce(samples) }
    }

    private func processOnce(_ samples: [Float]) throws {
        let (flat, melLength, frames) = mel.computeFlat(audio: samples)
        guard frames > 0 else { return }
        let nMels = flat.count / frames
        let m = try MLMultiArray(shape: [1, NSNumber(value: nMels), NSNumber(value: frames)], dataType: .float32)
        m.dataPointer.bindMemory(to: Float.self, capacity: flat.count).update(from: flat, count: flat.count)
        let len = try MLMultiArray(shape: [1], dataType: .int32)
        len[0] = NSNumber(value: melLength)
        let out = try encoder.prediction(from: MLDictionaryFeatureProvider(dictionary: [
            "audio_signal": MLFeatureValue(multiArray: m),
            "audio_length": MLFeatureValue(multiArray: len),
            "pre_cache": MLFeatureValue(multiArray: preCache),
            "cache_last_channel": MLFeatureValue(multiArray: cacheChannel),
            "cache_last_time": MLFeatureValue(multiArray: cacheTime),
            "cache_last_channel_len": MLFeatureValue(multiArray: cacheLen),
        ]))
        if let v = out.featureValue(for: "new_pre_cache")?.multiArrayValue { preCache = v }
        if let v = out.featureValue(for: "new_cache_last_channel")?.multiArrayValue { cacheChannel = v }
        if let v = out.featureValue(for: "new_cache_last_time")?.multiArrayValue { cacheTime = v }
        if let v = out.featureValue(for: "new_cache_last_channel_len")?.multiArrayValue { cacheLen = v }
        guard let encoded = out.featureValue(for: "encoded_output")?.multiArrayValue else {
            throw ParakeetStreamError.missingOutput("encoded_output")
        }
        let valid = min(chunk.validOutputLen, encoded.shape[2].intValue)
        try decoder.decode((0..<valid).map { try ParakeetEouModel.frame(encoded, at: $0) })
    }
}
