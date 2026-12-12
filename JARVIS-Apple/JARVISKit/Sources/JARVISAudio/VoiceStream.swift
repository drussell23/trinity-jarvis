//  VoiceStream.swift
//  JARVISAudio
//
//  Installed system voices rendered IN MEMORY and streamed to the parent
//  process over a pipe, for the backend's voiceprint calibration (impostor
//  scores). Same licence as DanielVoice.swift: the macOS SLA (§2F) forbids
//  recording system voices, so nothing here writes a file. The samples are
//  rendered by `AVSpeechSynthesizer.write` (SpeechRenderer, the path Daniel
//  uses), converted to 16 kHz mono Float32 (Resampler), written to the
//  caller's stdout pipe, and dropped; the Python side embeds each clip as it
//  arrives and keeps only the embedding.
//
//  WIRE (stdout): per clip, one JSON header line
//      {"voice": identifier, "name", "language", "phrase": index, "rate": 16000, "samples": n}
//  followed by n Float32 little-endian samples; a voice that cannot be
//  rendered sends {"voice", "error"} with no samples; the stream ends with
//  {"done": true, "clips": count}.

@preconcurrency import AVFoundation
import Foundation

public enum SystemVoices {
    /// Every installed system voice, by name (``jarvis-audiod voices --json --all``).
    public static func installed(voices: [AVSpeechSynthesisVoice] = AVSpeechSynthesisVoice.speechVoices())
        -> [VoiceCatalog.Variant] {
        voices.map {
            VoiceCatalog.Variant(identifier: $0.identifier, name: $0.name, language: $0.language,
                                 quality: VoiceCatalog.label($0.quality))
        }.sorted { ($0.name, $0.language, $0.identifier) < ($1.name, $1.language, $1.identifier) }
    }
}

public enum VoiceStreamWire {
    public static let rate = 16_000.0

    /// One clip: its header line, then its samples.
    public static func clip(voice: VoiceCatalog.Variant, phrase: Int, samples: [Float]) -> Data {
        var d = header(["voice": voice.identifier, "name": voice.name, "language": voice.language,
                        "phrase": phrase, "rate": Int(rate), "samples": samples.count])
        samples.withUnsafeBufferPointer { buf in
            for s in buf { var le = s.bitPattern.littleEndian; withUnsafeBytes(of: &le) { d.append(contentsOf: $0) } }
        }
        return d
    }

    public static func header(_ o: [String: Any]) -> Data {
        var d = (try? JSONSerialization.data(withJSONObject: o, options: [.sortedKeys])) ?? Data("{}".utf8)
        d.append(0x0A)
        return d
    }

    /// PCM from the synthesizer (Float32 or Int16, any rate) as 16 kHz mono Float32.
    public static func mono16k(_ pieces: [AVAudioPCMBuffer]) -> [Float] {
        guard let first = pieces.first else { return [] }
        let from = first.format.sampleRate
        var out: [Float] = []
        for b in pieces {
            let n = Int(b.frameLength)
            if let f = b.floatChannelData {
                out.append(contentsOf: UnsafeBufferPointer(start: f[0], count: n))
            } else if let i = b.int16ChannelData {
                out.append(contentsOf: UnsafeBufferPointer(start: i[0], count: n).map { Float($0) / 32768 })
            }
        }
        return Resampler.convert(out, from: from, to: rate)
    }
}

@MainActor
public enum VoiceStream {
    /// Render each voice saying each phrase and hand every clip to `emit`
    /// (the caller writes it to its stdout pipe). Returns the clip count.
    public static func run(voices: [VoiceCatalog.Variant], phrases: [String],
                           emit: (Data) -> Void) async -> Int {
        var clips = 0
        for v in voices {
            // SpeechRenderer picks the best installed variant of this name and
            // language: the same render path as Daniel's.
            let renderer = SpeechRenderer(name: v.name, language: v.language)
            guard renderer.hasVoice else {
                emit(VoiceStreamWire.header(["voice": v.identifier, "error": "voice not installed"]))
                continue
            }
            for (i, text) in phrases.enumerated() {
                var buffers: [AVAudioPCMBuffer] = []
                var failed: String?
                for await piece in renderer.render(text) {
                    switch piece {
                    case .buffer(let b, _): buffers.append(b)
                    case .failed(let why): failed = why
                    default: break
                    }
                    if case .done = piece { break }
                    if failed != nil { break }
                }
                if let failed {
                    emit(VoiceStreamWire.header(["voice": v.identifier, "phrase": i, "error": failed]))
                    continue
                }
                let samples = VoiceStreamWire.mono16k(buffers)
                buffers.removeAll()
                emit(VoiceStreamWire.clip(voice: v, phrase: i, samples: samples))
                clips += 1
            }
        }
        emit(VoiceStreamWire.header(["done": true, "clips": clips]))
        return clips
    }
}
