//  The biased decode against FluidAudio's own `StreamingEouAsrManager`, on
//  the REAL models when the verified store is installed on this Mac (skipped
//  otherwise). Speech is Daniel rendered offline by the synthesizer — nothing
//  reaches a speaker, nothing opens the microphone.
//
//  With no context the transcript must be the reference's, token for token;
//  with a context the synthetic speech (which the model already hears right)
//  must not change.

@preconcurrency import AVFoundation
@preconcurrency import CoreML
import FluidAudio
import Foundation
import Testing
@testable import JARVISAudio

enum Weights {
    static var config: AudioDaemonConfig { AudioDaemonConfig.load() }
    static var installed: Bool {
        (try? ModelStore.open(config.modelsDirectory).verified(role: "stt") {
            $0.contract["chunk_ms"]?.double == Double(config.sttChunkMs)
        }) != nil
    }
}

@MainActor
func danielSays(_ text: String) async throws -> [Float] {
    let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
    try #require(renderer.hasVoice, "Daniel is not installed on this Mac")
    var rate = 0.0, out: [Float] = []
    for await p in renderer.render(text) {
        if case .format(let f) = p { rate = f.sampleRate }
        if case .buffer(let b, _) = p, let d = b.floatChannelData {
            out += Array(UnsafeBufferPointer(start: d[0], count: Int(b.frameLength)))
        }
    }
    try #require(rate > 0)
    // Half a second of silence either side, as a VAD-bounded utterance has.
    let pad = [Float](repeating: 0, count: Int(rate / 2))
    return Resampler.convert(pad + out + pad, from: rate, to: 16_000)
}

func fluidReference(_ audio: [Float], root: URL) async throws -> String {
    let cfg = MLModelConfiguration()
    cfg.computeUnits = .cpuAndNeuralEngine
    let m = StreamingEouAsrManager(configuration: cfg, chunkSize: .ms160)
    try await m.loadModels(from: root)
    let fmt = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16_000, channels: 1, interleaved: false)!
    let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(audio.count))!
    buf.frameLength = AVAudioFrameCount(audio.count)
    audio.withUnsafeBufferPointer { buf.floatChannelData![0].update(from: $0.baseAddress!, count: audio.count) }
    _ = try await m.process(audioBuffer: buf)
    return try await m.finish()
}

extension OneAtATime {
@Suite(.serialized, .enabled(if: Weights.installed && Weights.config.sttChunkMs == 160,
                             "the verified 160 ms Parakeet store is not installed"))
struct ParakeetParityTests {
    @Test func unbiasedDecodeIsTheReferenceAndContextDoesNotDisturbCleanSpeech() async throws {
        let cfg = Weights.config
        let store = try ModelStore.open(cfg.modelsDirectory)
        let (_, root) = try store.verified(role: "stt") { $0.contract["chunk_ms"]?.double == 160 }
        let ours = try await ParakeetTranscriber(store: store, chunkMs: 160, maxSymbolsPerFrame: cfg.sttMaxSymbolsPerFrame)
        let phrases = ["hey jarvis", "jarvis", "safari", "karen", "visual studio code", "notes", "messages"]
        for sentence in ["Hey JARVIS, open Safari.", "The weather looks fine so far today.",
                         "Please read me the latest messages from the team."] {
            let audio = try await danielSays(sentence)
            let reference = try await fluidReference(audio, root: root)
            let (plain, _) = try await BiasBench.transcribe(ours, audio, phrases: [], weight: 0)
            #expect(plain == reference, "\(sentence)")
            // Streaming in Ears-sized pieces gives the same text as one append.
            await ours.reset()
            var i = 0
            while i < audio.count { _ = try await ours.append(Array(audio[i..<min(audio.count, i + 1_365)])); i += 1_365 }
            #expect(try await ours.finish() == reference)
            let (biased, stats) = try await BiasBench.transcribe(ours, audio, phrases: phrases,
                                                                weight: AudioDaemonConfig.defaultSttBiasWeight)
            print("[parity] \(sentence) → reference=\(reference.debugDescription) biased=\(biased.debugDescription) stats=\(stats)")
            if !BiasBench.words(sentence).contains("safari") {
                #expect(biased == reference, "false insertion on \(sentence)")
            }
        }
    }
}
}
