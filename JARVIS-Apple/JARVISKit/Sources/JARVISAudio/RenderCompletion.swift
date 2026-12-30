//  RenderCompletion.swift
//  JARVISAudio
//
//  When is a rendered line complete? Decided here, from the signals the
//  synthesizer gives and the time; nothing here waits, plays or calls back
//  (`SpeechRenderer.Sink` drives it).
//
//  WHAT THE SYNTHESIZER SAYS -- MEASURED
//  -------------------------------------
//    macOS 26.6.2   an EMPTY closing buffer (twice), and `didFinish`
//    macOS 27.3.1   `didFinish` alone: 12 lines of 4 to 600 characters, no
//                   closing buffer in any; didFinish at most 0.1 ms after the
//                   last buffer, no buffer after it, and at most 12 ms between
//                   two buffers of a line (2026-12-27)
//
//  A renderer that waited for BOTH never ended a line on 27.3.1. The daemon
//  warmed the voice before it opened the microphone, so JARVIS was deaf.
//
//  SO A LINE ENDS, ONCE, AT THE FIRST OF
//    closed       both came: at once (every word mark comes before didFinish)
//    quiet        didFinish alone, then `postFinishQuiesceSeconds` with no
//                 audio: a buffer still on its way restarts that wait, so the
//                 line's last sound is never cut off
//    unfinished   the closing buffer alone: within the line's own length (the
//                 next line could not start playing sooner)
//    watchdog     neither: within a budget made from the line's length, so a
//                 one-word warm-up and a long reply are both bounded
//    cancelled    abandoned (barge-in, shutdown)
//
//  This is the end of the RENDER. When a line has been HEARD is another
//  question, answered from the player's own sample clock (`Mouth.poll`).

import Foundation

/// The bounds a line's end is decided by (policy `audio_speech`).
public struct RenderCompletionPolicy: Sendable, Equatable {
    /// Quiet, after `didFinish`, that ends a line with no closing buffer.
    public var postFinishQuiesceSeconds: Double
    /// The watchdog's budget is never under this.
    public var watchdogMinSeconds: Double
    /// The slowest rendering counted as working (characters a second)...
    public var watchdogMinCharactersPerSecond: Double
    /// ...past what a cold synthesizer takes to begin.
    public var watchdogStartupGraceSeconds: Double

    public init(postFinishQuiesceSeconds: Double, watchdogMinSeconds: Double,
                watchdogMinCharactersPerSecond: Double, watchdogStartupGraceSeconds: Double) {
        self.postFinishQuiesceSeconds = postFinishQuiesceSeconds
        self.watchdogMinSeconds = watchdogMinSeconds
        self.watchdogMinCharactersPerSecond = watchdogMinCharactersPerSecond
        self.watchdogStartupGraceSeconds = watchdogStartupGraceSeconds
    }

    /// For a renderer run on its own (tests, benches): the backend passes the
    /// policy file's (`mac_audio_daemon.speech_env`).
    public static let standard = RenderCompletionPolicy(
        postFinishQuiesceSeconds: 0.04, watchdogMinSeconds: 8,
        watchdogMinCharactersPerSecond: 20, watchdogStartupGraceSeconds: 5)

    /// The longest a line of this many characters may take to render.
    public func budget(characters: Int) -> Double {
        max(watchdogMinSeconds, Double(max(0, characters)) / watchdogMinCharactersPerSecond + watchdogStartupGraceSeconds)
    }
}

/// How a line's render ended.
public enum RenderEnding: String, Sendable, Codable, Equatable {
    case closed, quiet, unfinished, watchdog, cancelled
}

/// One line's render, from its start to its one end. Times are seconds on any
/// one monotonic clock.
struct RenderCompletion {
    let policy: RenderCompletionPolicy
    let startedAt: Double
    let budget: Double
    private(set) var audioSeconds = 0.0
    private(set) var ending: RenderEnding?
    private var lastAudioAt: Double?
    private var closedAt: Double?
    private var finishedAt: Double?

    init(characters: Int, policy: RenderCompletionPolicy, startedAt: Double) {
        self.policy = policy
        self.startedAt = startedAt
        budget = policy.budget(characters: characters)
    }

    /// The synthesizer delivered *seconds* of audio.
    mutating func audio(seconds: Double, at now: Double) {
        audioSeconds += seconds
        lastAudioAt = now
    }

    /// The empty closing buffer (it comes twice; the first counts).
    mutating func closed(at now: Double) { closedAt = closedAt ?? now }

    /// The delegate's `didFinish`.
    mutating func finished(at now: Double) { finishedAt = finishedAt ?? now }

    /// When this line ends if nothing more arrives, and how.
    var due: (at: Double, ending: RenderEnding) {
        let bound = (at: startedAt + budget, ending: RenderEnding.watchdog)
        guard let signalled, signalled.at < bound.at else { return bound }
        return signalled
    }

    private var signalled: (at: Double, ending: RenderEnding)? {
        switch (closedAt, finishedAt) {
        case let (c?, f?): return (max(c, f), .closed)
        case let (nil, f?): return (max(f, lastAudioAt ?? f) + policy.postFinishQuiesceSeconds, .quiet)
        case let (c?, nil): return (c + audioSeconds, .unfinished)
        case (nil, nil): return nil
        }
    }

    /// The line's end, the one time it is reached (nil before, and after).
    mutating func settle(at now: Double) -> RenderEnding? {
        guard ending == nil, now >= due.at else { return nil }
        ending = due.ending
        return ending
    }

    /// Abandon the line. False when it had already ended.
    mutating func cancel() -> Bool {
        guard ending == nil else { return false }
        ending = .cancelled
        return true
    }
}
