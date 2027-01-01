//  AudioLink.swift
//  JARVISAudio
//
//  What is the audio daemon's own on the shared channel (JARVISLink): its
//  name and protocol, and its binary payload.

import Foundation
@_exported import JARVISLink

extension LinkIdentity {
    /// The Python twin is `backend/audio/mac_audio_link.py`'s `PROTOCOL`.
    public static let audiod = LinkIdentity(program: "jarvis-audiod", version: 1)
}

public enum PCM {
    /// Float32 little-endian — the binary payload of audio frames.
    public static func data(_ samples: [Float]) -> Data {
        samples.withUnsafeBufferPointer { Data(buffer: $0) }
    }
}
