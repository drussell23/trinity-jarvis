import AVFoundation

/// The "heard" cue: one short non-verbal pulse.
///
/// WHY. Between the end of what the user said and JARVIS's first word there
/// is silence -- half a second usually, ten seconds once (2026-11-23) -- and
/// nothing told the user their request had been taken. A word ("On it.")
/// before the answer to a question is noise; a pulse of a twentieth of a
/// second is not.
///
/// WHAT. A sine at `frequencyHz`, `milliseconds` long, under a raised-cosine
/// (Hann) envelope: it starts and ends at exactly zero, so it has no click,
/// and its peak is `levelDb` below full scale. Built in the format the
/// player is already connected for (the voice's own), so playing it never
/// reconnects the graph. It goes through the Mouth like any utterance: the
/// echo canceller has its reference, and the ears are not surprised by it.
public enum CueTone {
    /// The pulse as one buffer in `format`, or nil when the format is not
    /// one that can be written as floats (the player's are).
    public static func buffer(format: AVAudioFormat, frequencyHz: Double, milliseconds: Double,
                              levelDb: Double) -> AVAudioPCMBuffer? {
        let rate = format.sampleRate
        let frames = Int((rate * milliseconds / 1000).rounded())
        guard rate > 0, frames >= 2, frequencyHz > 0, frequencyHz < rate / 2,
              let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames)),
              let data = buffer.floatChannelData else { return nil }
        buffer.frameLength = AVAudioFrameCount(frames)
        let peak = Float(pow(10, min(levelDb, 0) / 20))
        let channels = Int(format.channelCount)
        let step = format.isInterleaved ? channels : 1
        for i in 0..<frames {
            let envelope = 0.5 * (1 - cos(2 * Double.pi * Double(i) / Double(frames - 1)))
            let sample = peak * Float(envelope * sin(2 * Double.pi * frequencyHz * Double(i) / rate))
            if format.isInterleaved {
                for c in 0..<channels { data[0][i * step + c] = sample }
            } else {
                for c in 0..<channels { data[c][i] = sample }
            }
        }
        return buffer
    }
}
