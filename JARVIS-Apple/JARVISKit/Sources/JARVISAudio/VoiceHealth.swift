//  VoiceHealth.swift
//  JARVISAudio
//
//  Whether JARVIS can speak, told apart from whether it can hear. Reported in
//  the daemon's status (`voice.health`) and never a reason to hold, close or
//  rebuild the microphone.

import Foundation

public struct VoiceHealth: Sendable, Codable, Equatable {
    public enum State: String, Sendable, Codable {
        /// The configured voice is not installed.
        case missing
        /// Not yet known to render: warming, or the warm-up was cut short.
        case starting
        /// The latest render gave audio, and ended as it should.
        case ready
        /// The latest render gave no audio, or had to be timed out. Every
        /// line is still tried, and one that works makes it `ready`.
        case degraded
    }
    public private(set) var state: State
    /// Why it is degraded.
    public private(set) var reason: String?
    /// How the latest render ended (`RenderEnding`).
    public private(set) var endedBy: RenderEnding?
    /// What the warm-up took, once it worked.
    public private(set) var warmMs: Double?
    enum CodingKeys: String, CodingKey { case state, reason, endedBy = "ended_by", warmMs = "warm_ms" }

    /// Why a voice that gave audio, but no sign of the line's end, is degraded.
    static let noEnd = "no_end_signal"

    init(installed: Bool) { state = installed ? .starting : .missing }

    /// A render ended. True when what this says of the voice changed.
    mutating func rendered(ending: RenderEnding?, failure: String?) -> Bool {
        let before = self
        if let failure {
            (state, reason) = (.degraded, failure)
        } else if ending == .watchdog {
            (state, reason) = (.degraded, Self.noEnd)
        } else if let ending, ending != .cancelled {
            (state, reason) = (.ready, nil)
        }
        endedBy = ending ?? endedBy
        return self != before
    }

    /// The warm-up ended, too.
    mutating func warmed(_ warmth: VoiceWarmth, ending: RenderEnding?) -> Bool {
        if warmth.failure == nil, let ending, ending != .cancelled { warmMs = warmth.seconds * 1000 }
        return rendered(ending: ending, failure: warmth.failure)
    }
}
