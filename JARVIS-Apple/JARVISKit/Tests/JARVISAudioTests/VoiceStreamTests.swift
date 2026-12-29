//  System voices rendered in memory for voiceprint calibration: the wire the
//  backend reads, and the conversion to the 16 kHz mono it embeds. Nothing is
//  synthesised here (no voice is rendered in a test); the wire and conversion
//  are exercised on synthetic buffers.

import AVFoundation
import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite struct VoiceStreamTests {
    let voice = VoiceCatalog.Variant(identifier: "com.apple.voice.test", name: "Test", language: "en-GB",
                                     quality: "default")

    @Test func aClipIsAHeaderLineThenItsFloat32Samples() throws {
        let samples: [Float] = [0, 0.5, -0.25, 1]
        let data = VoiceStreamWire.clip(voice: voice, phrase: 2, samples: samples)
        let nl = try #require(data.firstIndex(of: 0x0A))
        let header = try #require(try JSONSerialization.jsonObject(with: data[..<nl]) as? [String: Any])
        #expect(header["voice"] as? String == "com.apple.voice.test")
        #expect(header["phrase"] as? Int == 2)
        #expect(header["rate"] as? Int == 16_000)
        #expect(header["samples"] as? Int == 4)
        let body = data[(nl + 1)...]
        #expect(body.count == 16)
        let back: [Float] = stride(from: body.startIndex, to: body.endIndex, by: 4).map { i in
            Float(bitPattern: UInt32(littleEndian: body[i..<(i + 4)].withUnsafeBytes { $0.loadUnaligned(as: UInt32.self) }))
        }
        #expect(back == samples)
    }

    @Test func theStreamEndsWithADoneLine() throws {
        let d = VoiceStreamWire.header(["done": true, "clips": 3])
        #expect(d.last == 0x0A)
        let o = try #require(try JSONSerialization.jsonObject(with: d.dropLast()) as? [String: Any])
        #expect(o["done"] as? Bool == true && o["clips"] as? Int == 3)
    }

    @Test func synthesizerPcmBecomes16kMonoFloat() throws {
        let fmt = try #require(AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 22_050, channels: 1,
                                             interleaved: false))
        let n = 22_050
        let buf = try #require(AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(n)))
        buf.frameLength = AVAudioFrameCount(n)
        for i in 0..<n { buf.int16ChannelData![0][i] = Int16(sin(Double(i) * 2 * .pi * 200 / 22_050) * 16_000) }
        let out = VoiceStreamWire.mono16k([buf])
        #expect(abs(out.count - 16_000) <= 1)
        #expect((out.map { abs($0) }.max() ?? 0) <= 1.0)
        #expect((out.map { abs($0) }.max() ?? 0) > 0.3)
    }

    @Test func installedVoicesAreSortedAndComplete() {
        let all = SystemVoices.installed()
        #expect(all == all.sorted { ($0.name, $0.language, $0.identifier) < ($1.name, $1.language, $1.identifier) })
        #expect(all.allSatisfy { !$0.identifier.isEmpty })
    }
}
}
