//  Ears.swift
//  JARVISAudio
//
//  Listening: the processed tap → VAD → end of turn → STT, and the raw tap →
//  the biometric payload with its echo-contamination measure.
//
//  Runs as an actor on Swift concurrency, OFF the render thread. It reads the
//  capture rings by absolute frame index (they never block their writer),
//  polls at a quarter of the VAD's hop so a window is analysed within a
//  quarter-hop of becoming complete, and never sleeps on a lock.
//
//  STATE MACHINE
//  -------------
//      idle ──K speech windows──▶ speaking ──silence ≥ probe──▶ ask Smart Turn
//        ▲                           ▲  │                          │ complete (p ≥ bar)
//        │                           └──┼── speech again ◀─────────┤ incomplete
//        └──────── turn end ◀───────────┴── silence ≥ max, or length ≥ max
//
//  At the onset the utterance's start is set back by the derived pre-roll
//  (`PreRollEstimator`) — or further, to the traced onset, if the trace found
//  speech earlier — so STT and the voiceprint both get the first syllable.

@preconcurrency import AVFoundation
import Foundation

/// Daniel's reference over a host-time span, resampled to `rate`.
public protocol EchoReferenceProvider: Sendable {
    func reference(hostStart: UInt64, frames: Int, rate: Double) async -> (samples: [Float], overlapMs: Double)
    /// Is Daniel audible now?
    func isAudible() async -> Bool
    /// Was Daniel audible at any time since `hostStart`, or is he now? For a
    /// reader that needs only his silence, not his samples.
    func audible(since hostStart: UInt64) async -> Bool
    /// The state behind the reference over a span starting at `hostStart`,
    /// reported with an onset's decision (nil: this provider cannot tell).
    func referenceTrace(hostStart: UInt64) async -> ReferenceTrace?
}

extension EchoReferenceProvider {
    public func referenceTrace(hostStart: UInt64) async -> ReferenceTrace? { nil }
}

public enum EarEvent: Sendable {
    case speechStart(SpeechStart)
    case partial(utteranceId: String, text: String)
    /// The user took (true) or gave up (false) the floor: an utterance began,
    /// or ended -- with a turn, or dropped by a capture gap.
    case floor(held: Bool)
    case turnEnd(TurnEnd)
    case voiceSample(VoiceSample)
    /// A turn's estimate of the tap alignment, counted or not, and the
    /// alignment as it now stands (`TapAlignment.swift`). Numbers only.
    case tapAlignment(TapAlignmentReport)
    /// A turn whose raw audio could not be produced, and why. Sent in the
    /// sample's place (before the turn's `turnEnd`), never instead of silence.
    case voiceSampleMissing(VoiceSampleMissing)
    case gap(lostFrames: Int64)
    /// The raw tap has starved: its newest frame trails the processed tap's,
    /// in host time, by more than the two clients' delivery tolerance
    /// (`rawDeliveryAllowance`), or it never delivered while the processed
    /// tap did. Reported once per stall; the owner warm-restarts the raw tap
    /// (`replaceRaw`). Both taps hear one microphone on one clock, so only a
    /// dead client separates them by more than that.
    case rawTapStalled(RawTapStall)
    /// The canceller's state changed (mode, armed, seed); see `AECStatus`.
    case aec(AECStatus)
    /// An onset during playback was decided (DoubleTalk.swift). Reported when
    /// a run of consecutive speech windows starts or its verdict changes, not
    /// once per hop.
    case doubleTalk(DoubleTalkDecision)
    /// An onset during playback the signal could not decide, HELD (no
    /// utterance) for the backend's speaker match: `confirm` opens its
    /// utterance from the held start, `release` drops it.
    case candidate(BargeCandidate)
    /// An onset's last instants were louder than any echo-only instant (the
    /// edge, DoubleTalk.swift): Daniel is to be PAUSED now, reversibly, while
    /// the ears find out whether speech goes on without him.
    case softPause(SoftPause)
    /// The pause is over without a stop: nothing was heard once Daniel's echo
    /// had died (`silent_after_pause`), the speaker match heard someone else
    /// (`not_owner`) or could not tell (`undecided`), nobody answered
    /// (`no_verdict`), the pause never silenced him (`pause_not_effective`),
    /// or the capture lost its history (`capture_gap`). Daniel resumes.
    case softResume(id: String, reason: String)
    /// The PROCESSED tap's audio of a turn (what a barge-in's onset is heard
    /// through), sent before its `turnEnd` so the backend can learn how this
    /// tap moves the owner's voice (the tap shadow). Memory only.
    case processedSample(ProcessedSample)
}

/// A reversible pause asked for on an edge; `id` is also the candidate's and
/// the utterance's if speech goes on.
public struct SoftPause: Sendable, Equatable {
    public var id: String
    public var decision: DoubleTalkDecision
}

public struct ProcessedSample: Sendable, Equatable {
    public var utteranceId: String
    public var processed16k: [Float]
    /// Daniel was audible at some point in the turn.
    public var overlappedPlayback: Bool
}

/// A held onset awaiting the speaker match.
public struct BargeCandidate: Sendable, Equatable {
    /// Also the utterance id the onset gets if it is confirmed.
    public var id: String
    /// The processed 16 kHz audio from the held start to the trigger.
    public var onsetAudio: [Float]
    public var decision: DoubleTalkDecision
    /// Daniel is paused for it (it followed an edge, and speech went on once
    /// his echo had died): physically not his echo. He stays paused until
    /// the verdict.
    public var paused: Bool = false
}

/// How much of Daniel is left on the PROCESSED tap after echo cancellation,
/// and how an onset during his playback is decided (DoubleTalk.swift).
///
/// VPIO adapts: measured on the operator's Mac (probe-echo) the residual fell
/// 0.47 → 0.16 and settles around 0.2 — it never reaches zero. The echo-only
/// distribution of that residual is measured on live playback with the user
/// silent (seeded from the calibration for this input device), and each onset
/// during playback is compared with it. Every graph rebuild (new device, wake)
/// starts from the seed again.
public struct AECStatus: Sendable, Equatable, Codable {
    /// Barge-in is decided from the signal (mode `converged` or `doubletalk`);
    /// otherwise an onset during playback waits for the speaker match.
    public var armed: Bool
    /// Echo-only residual mean (echo-explained fraction of the processed tap
    /// while Daniel plays alone); nil before any is known.
    public var residual: Double?
    /// Live echo-only windows measured (since the seed).
    public var windows: Int
    /// The no-echo cut-off (`JARVIS_AUDIOD_AEC_READY_RESIDUAL`).
    public var readyAt: Double
    /// Onsets during playback that were not taken as the user (echo, or held).
    public var suppressedOnsets: Int
    /// `cold` | `converged` | `doubletalk` | `inseparable`
    public var mode: String = "cold"
    /// `none` | `seeded` | `learned`
    public var basis: String = "none"
    public var deviation: Double?
    public var userBelow: Double?
    public var k: Double = 0
    public var minWindows: Int = 0
    public var minFill: Double = 0
    public var windowMs: Double = 0
    /// `configured` | `seed` | `default`
    public var windowBasis: String = "default"
    /// The seed the backend sent, whether it applies to this input, and why.
    public var seedDevice: String?
    public var seedApplied: Bool = false
    public var seedReason: String = ""
    public var userOnsets: Int = 0
    public var echoOnsets: Int = 0
    public var unknownOnsets: Int = 0
    public var lastDecision: DoubleTalkDecision?
    /// The echo path as learned on live playback (both taps).
    public var echoPath: EchoPathStatus?
    /// Windows of playback NOT learned because an onset in them showed power
    /// the echo path does not predict (they may have held the user).
    public var withheldWindows: Int = 0

    enum CodingKeys: String, CodingKey {
        case echoPath = "echo_path"
        case armed, residual, windows, mode, basis, deviation, k
        case readyAt = "ready_at"
        case suppressedOnsets = "suppressed_onsets"
        case userBelow = "user_below"
        case minWindows = "min_windows"
        case minFill = "min_fill"
        case windowMs = "window_ms"
        case windowBasis = "window_basis"
        case seedDevice = "seed_device"
        case seedApplied = "seed_applied"
        case seedReason = "seed_reason"
        case userOnsets = "user_onsets"
        case echoOnsets = "echo_onsets"
        case unknownOnsets = "unknown_onsets"
        case lastDecision = "last_decision"
        case withheldWindows = "withheld_windows"
    }
}

/// The learned echo path: per tap, the echo-only unexplained-to-reference
/// energy (dB) and the echo-path gain (dB); the raw tap's echo-explained
/// fraction. `mean` / `deviation` are the gain's and fraction's smoothed mean
/// and deviation, and the energies' robust centre and deviation
/// (`EchoLevel`: what their bar is made of). nil fields are not learned yet.
public struct EchoPathStatus: Sendable, Equatable, Codable {
    public struct Stat: Sendable, Equatable, Codable {
        public var mean: Double
        public var deviation: Double
        public var windows: Int
    }
    public var residualDb: Stat?
    public var residualAboveDb: Double?
    public var gainDb: Stat?
    public var rawResidualDb: Stat?
    public var rawResidualAboveDb: Double?
    public var rawGainDb: Stat?
    public var rawFraction: Stat?

    enum CodingKeys: String, CodingKey {
        case residualDb = "residual_db", residualAboveDb = "residual_above_db", gainDb = "gain_db"
        case rawResidualDb = "raw_residual_db", rawResidualAboveDb = "raw_residual_above_db"
        case rawGainDb = "raw_gain_db", rawFraction = "raw_fraction"
    }

    init(_ d: DoubleTalkDetector) {
        func st(_ e: JacobsonKarels) -> Stat? { e.mean.map { Stat(mean: $0, deviation: e.deviation, windows: e.observations) } }
        func tail(_ e: EchoLevel) -> Stat? {
            e.level(k: d.policy.k, minimum: d.policy.minWindows).map {
                Stat(mean: $0.center, deviation: $0.deviation, windows: e.observations)
            }
        }
        residualDb = tail(d.residualDb); residualAboveDb = d.residualAbove; gainDb = st(d.gainDb)
        rawResidualDb = tail(d.rawResidualDb); rawResidualAboveDb = d.rawResidualAbove
        rawGainDb = st(d.rawGainDb); rawFraction = st(d.rawFraction)
    }
}

public struct SpeechStart: Sendable, Codable, Equatable {
    public var utteranceId: String
    public var hostTime: UInt64
    public var duringPlayback: Bool
    public var preRollMs: Double
    public var onsetDelayMs: Double?
    /// The processed 16 kHz audio from the utterance start to the trigger —
    /// what a barge-in's fast speaker match is computed on.
    public var onsetAudio: [Float]
    /// How the onset was decided when Daniel was audible (nil: he was not).
    public var doubleTalk: DoubleTalkDecision? = nil
    /// The turn this utterance continues (it resumed within the speaker's
    /// learned pause window; it starts at that turn's start). TurnTiming.swift.
    public var continues: String? = nil

    enum CodingKeys: String, CodingKey {
        case utteranceId = "utterance_id", hostTime = "host_time", duringPlayback = "during_playback"
        case preRollMs = "preroll_ms", onsetDelayMs = "onset_delay_ms", onsetAudio = "onset_audio"
        case doubleTalk = "doubletalk", continues
    }
}

public struct TurnEnd: Sendable, Codable, Equatable {
    public var utteranceId: String
    public var text: String
    public var speechMs: Double
    /// `model` | `model_after_pause` | `max_silence` | `max_length`
    public var reason: String
    public var turnProbability: Double?
    public var overlappedPlayback: Bool
    /// The turn this one continues (its text includes that turn's; its voice
    /// sample is the resumption's own audio, cut from where the speaker went on).
    public var continues: String? = nil
    /// The voiced part: from the utterance's start to where the speech
    /// stopped (`speechMs` also counts the silence the end was decided in).
    public var voicedMs: Double? = nil
    /// The silence the end-of-turn decision waited through.
    public var endpointWaitMs: Double? = nil
    /// Why the words so far held the end back when it was decided
    /// (`FloorHold.reason`), nil when they did not.
    public var floor: String? = nil
    /// Host time (mach) the frames were captured where the speech stopped
    /// and where the end was decided -- read at emission into how long ago
    /// each was (`ended_ago_ms`, `finalize_ms`): durations, so no clock is
    /// shared with the backend.
    public var speechEndedHost: UInt64? = nil
    public var decidedHost: UInt64? = nil
    /// What the recogniser's bias considered in this utterance (which context
    /// phrases the audio was also read as, and how close each came). nil when
    /// the recogniser is not biased or its final pass failed.
    public var bias: BiasStats? = nil
    /// How sure the recogniser was of the text, word by word, and what else
    /// it nearly heard (`RecognitionEvidence`). nil as `bias` is.
    public var recognition: RecognitionEvidence? = nil
    /// The turn's own audio, in numbers (AdaptiveFrontEnd.swift): its
    /// speech-active SNR, the opening window against the room's floor (a
    /// clipped onset), and the bars it began under.
    public var acoustics: TurnAcoustics? = nil

    enum CodingKeys: String, CodingKey {
        case utteranceId = "utterance_id", text, reason, continues, bias, recognition, acoustics
        case speechMs = "speech_ms", turnProbability = "turn_probability", overlappedPlayback = "overlapped_playback"
        case voicedMs = "voiced_ms", endpointWaitMs = "endpoint_wait_ms", floor
    }
}

/// One turn's look at the tap alignment (numbers only: no audio, no words).
public struct TapAlignmentReport: Sendable, Equatable {
    public var route: String
    /// The alignment now in force (ms, raw minus processed) and where it came from.
    public var alignmentMs: Double
    public var basis: TapAlignmentBasis
    /// This turn's estimate beyond the alignment it was cut with, and how sure it was.
    public var residualMs: Double?
    public var psr: Double?
    public var atEdge: Bool
    /// The alignment moved on this turn.
    public var moved: Bool
    public var agreeing: Int
    public var refused: Int
    /// The taps' reported input latencies apart (ms): Core Audio's view, for comparison.
    public var priorMs: Double
}

public struct VoiceSample: Sendable, Equatable {
    public var utteranceId: String
    /// RAW (unprocessed) microphone audio of the utterance, 16 kHz mono Float32.
    public var raw16k: [Float]
    public var contamination: EchoContamination
    /// Offset between the taps observed for this segment (host time), ms.
    public var tapSkewMs: Double?
    /// First sample of the raw audio after Daniel had stopped AND his echo
    /// could have died away (last audible reference sample + the longest echo
    /// path). 0 when he never played in the segment; `raw16k.count` when he
    /// played to its end. A barge-in turn's voiceprint is scored on
    /// `raw16k[cleanFrom...]` when that is long enough for the verifier.
    public var cleanFrom: Int = 0
    /// Where in `raw16k` the speaker was speaking: half-open [start, end)
    /// sample ranges, in order, from the turn's own speech decisions (speech
    /// from a window the VAD put at or above the start bar until the first
    /// below the continue bar). The rest is pause and trailing silence; the
    /// verifier is given only these.
    public var voicedSpans: [[Int]] = []
    /// The speech heard so far against the room's floor, as the turn's own
    /// (`AdaptiveFrontEnd.acoustics`): at the window's cut for a sample sent
    /// while the user still speaks, the turn's for one read at its end.
    public var acoustics: TurnAcoustics? = nil
}

/// Each tap's delivery, and how far the raw tap's newest frame trails the
/// processed tap's in host time after the tap alignment (positive: behind).
public struct TapProgress: Sendable, Codable, Equatable {
    public struct Tap: Sendable, Codable, Equatable {
        public var frames: Int64
        public var rate: Double
        public var largestDeliveryMs: Double
        enum CodingKeys: String, CodingKey { case frames, rate, largestDeliveryMs = "largest_delivery_ms" }
    }
    public var processed: Tap
    public var raw: Tap
    public var rawTrailsMs: Double?
    public var pendingTurn: Bool
    /// Turns sent without their voice sample since the daemon started, by
    /// reason (`VoiceSampleMissing.reason`).
    public var sampleDrops: [String: Int] = [:]
    enum CodingKeys: String, CodingKey {
        case processed, raw, rawTrailsMs = "raw_trails_ms", pendingTurn = "pending_turn", sampleDrops = "sample_drops"
    }
}

/// A raw tap found starved by the differential watchdog (`EarEvent.rawTapStalled`).
public struct RawTapStall: Sendable, Equatable {
    /// How far the raw tap's newest frame trails the processed tap's, in host
    /// time after the tap alignment; nil when the raw tap never delivered.
    public var trailsMs: Double?
    /// How long the processed tap has delivered since the raw tap last did
    /// (the watchdog's measure); nil when the raw tap never delivered.
    public var silentMs: Double?
    /// The tolerance it exceeded (`rawDeliveryAllowance`), ms.
    public var allowanceMs: Double
    public var rawFrames: Int64
    public var processedFrames: Int64
}

/// Why a turn has no voice sample.
public struct VoiceSampleMissing: Sendable, Equatable {
    public var utteranceId: String
    /// `no_processed_time` the processed tap has no time for the span;
    /// `raw_tap_silent` the raw tap has delivered nothing;
    /// `empty_span` the span is empty on the raw tap;
    /// `raw_before_tap_start` the span began before the raw tap's first frame
    /// (a turn already under way when the tap started or restarted);
    /// `raw_overwritten` the raw ring overwrote the span before it was read
    /// (with how long after the span's end it was read, and how long the ring
    /// holds -- the two that decide it);
    /// `raw_tap_behind` the raw tap stopped delivering short of the span's end.
    public var reason: String
    public var lostFrames: Int64 = 0
    /// How far short of the span's end the raw tap was (`raw_tap_behind`), ms.
    public var rawBehindMs: Double? = nil
    /// `raw_overwritten`: how long after the span's end the read came, ms.
    public var readLagMs: Double? = nil
    /// `raw_overwritten`: how much the raw ring holds, seconds.
    public var ringSeconds: Double? = nil
}

public actor Ears {
    public let events: AsyncStream<EarEvent>
    private let emit: AsyncStream<EarEvent>.Continuation

    private var config: AudioDaemonConfig
    private let vad: VoiceActivityModel
    private let turn: TurnCompletionModel
    private let stt: StreamingTranscriber
    private let processed: CaptureRing
    /// Replaced on a warm restart of the raw tap (`replaceRaw`).
    private var raw: CaptureRing
    /// The differential watchdog's stall, once reported (cleared when the
    /// raw tap delivers again, or is replaced).
    private var rawStallReported = false
    /// Where both taps' write heads were when the raw tap last advanced: how
    /// long the processed tap has gone on alone is the raw tap's silence.
    private var rawAdvance: (raw: Int64, processed: Int64) = (0, 0)
    /// A turn that has ended but whose raw audio the raw tap has not delivered
    /// yet; completed in `step`, before anything after it is reported. Its
    /// span is held as PROCESSED-RING frames, which a resync does not renumber.
    private struct PendingTurn {
        var turn: TurnEnd; var startFrame: Int64; var endFrame: Int64
        /// The turn as the processed tap heard it (nil: not wanted).
        var processed16k: [Float]?
        /// Its voiced runs, closed (`voicedRuns`): a next utterance may begin
        /// before its raw audio is read.
        var voiced: [(start: Int64, end: Int64)] = []
    }
    private var pendingTurn: PendingTurn?
    /// The open utterance's voice sample: from its onset (a resumed turn's
    /// own resumption) to `voiceSampleWindowMs` after, in PROCESSED-RING
    /// frames, with the model index at which that window is all captured.
    /// Cut the moment it is (`sampleEarly`) -- 2026-11-25: read once the turn
    /// was decided, 20 s turns came 6-12 s late to a 25 s raw ring and had
    /// no sample. `sent`: it went; the turn's end does not read the ring again.
    private struct EarlySample { var id: String; var fromFrame: Int64; var untilFrame: Int64; var untilIndex: Int64
                                 var sent = false }
    private var earlySample: EarlySample?
    private let echo: EchoReferenceProvider
    public private(set) var preRoll: PreRollEstimator

    private let rate: Double                 // the models' rate (16 kHz)
    private let toModel: Resampler
    private var cursor: Int64                // next processed-ring frame to read
    /// Recent processed audio at the model rate. `base` is the absolute 16 kHz
    /// index of `buf[0]`; index 0 corresponds to processed frame `origin`.
    private var buf: [Float] = []
    private var base: Int64 = 0
    private var produced: Int64 = 0
    private var origin: Int64
    private var vadNext: Int64 = 0
    private var keep: Int

    // the adaptive front end (AdaptiveFrontEnd.swift)
    private var frontEnd: AdaptiveFrontEnd
    /// The microphone its quiet baseline is kept under (nil: kept nowhere --
    /// offline, tests).
    private let frontEndKey: String?
    /// The current turn's speech-active windows' energies (dBFS), and the bars it began under.
    private var speechWindowsDb: [Double] = []
    private var turnBars: (start: Double, cont: Double) = (0, 0)
    /// The room's energy floor the current turn is measured against, and the
    /// floor its onset trace read (learned as the turn begins).
    private var turnAmbientDb: Double?
    private var pendingNoiseFloor: Float?

    // utterance state
    private var consecutive = 0
    private var speaking = false
    private var uttId = ""
    private var uttStart: Int64 = 0
    private var sttFed: Int64 = 0
    private var silenceStart: Int64?
    /// The open utterance's speech, as PROCESSED-RING frames: a run opens at
    /// the utterance's start and where speech comes back after a silence, and
    /// closes where a silence starts (`silenceStart`); the open one has no end.
    private var voicedRuns: [(start: Int64, end: Int64?)] = []
    private var probedAt: Int64?
    private var lastTurnP: Double?
    /// Smart Turn's first answer in the silence now open (TurnTiming learns
    /// from it once it is known whether the speaker spoke again).
    private var firstAnswer: Double?
    private var overlapped = false
    private var lastPartial = ""
    /// Why the words so far are not a finished turn (TurnClause.swift), read
    /// each time the transcript changes; nil without a lexicon.
    private var floorHold: FloorHold?
    private var clauses: ClauseJudge?
    private var continuesId: String?
    /// Smart Turn asked again once the silence passed the learned pause bound.
    private var pauseProbed = false

    // turn timing, learned from this speaker (TurnTiming.swift)
    public private(set) var turnTiming: TurnTiming
    /// `p`: Smart Turn's first answer in the silence that ended it (nil: not
    /// asked). `judged`: its outcome has been learned.
    private struct LastTurn { var id: String; var start: Int64; var speechEnd: Int64; var end: Int64; var p: Double?
                              var reason: String; var judged = false }
    private var lastTurn: LastTurn?
    /// Daniel was audible since the last turn ended (a reply came: what
    /// follows answers it, it does not continue the turn).
    private var danielSinceTurn = false

    // the canceller's echo-only residual and the per-onset decision
    public let inputDevice: String
    public private(set) var doubleTalk: DoubleTalkDetector
    private var seedWhy: String
    private var aecStart: Int64?
    private var aecSuppressed = 0
    private var userOnsets = 0, echoOnsets = 0, unknownOnsets = 0
    private var lastDecision: DoubleTalkDecision?
    /// The verdict reported for the current run of speech windows (nil: the
    /// VAD has dropped since).
    private var runVerdict: DoubleTalkVerdict?
    /// Counts the runs (every change of `runVerdict`), so a verdict on a held
    /// onset is applied to the run it was held in and no other.
    private var runSerial = 0
    /// The speaker match heard this run and it was clearly not the owner: its
    /// windows are not suspect (they are what the canceller leaves of Daniel,
    /// or a voice JARVIS does not answer to), so they teach the echo path.
    private var runCleared = false
    /// The held onset awaiting the speaker match (at most one).
    private struct Held { var id: String; var start: Int64; var trigger: Int64; var onsetDelay: Double?
                          var decision: DoubleTalkDecision; var run: Int; var paused: Bool = false }
    private var held: Held?
    /// An edge Daniel was asked to pause for, until it is known whether
    /// speech goes on without him. `quietFrom`: the first analysed sample
    /// from which nothing of his (reference or echo path) was left.
    private struct Edge { var id: String; var start: Int64; var trigger: Int64; var onsetDelay: Double?
                          var decision: DoubleTalkDecision; var quietFrom: Int64? }
    private var edge: Edge?
    /// Daniel was asked to resume, and is not audible again yet. The run of
    /// speech he was paused for is still going on, and it was NOT taken as a
    /// turn: it must not become one in the instant before he speaks again
    /// (speech with Daniel silent opens a turn). Until he is audible, or
    /// that run of speech ends, it is passed over.
    private var resumingRun = false
    /// Soft pauses and resumes asked for so far (a consumer that acts on
    /// them can tell when it has seen them all).
    public private(set) var pendingPauseEvents = 0
    /// Windows measured while an onset was held, with whether an onset in
    /// them showed power the echo path does not predict (`suspect`): dropped
    /// when it is confirmed (they held the owner's voice); when it is released
    /// the suspect ones teach only if the match said the speech was NOT the
    /// owner's — "could not tell" is not evidence of echo.
    private struct Deferred { var window: DoubleTalkDetector.Window; var suspect: Bool }
    private var deferred: [Deferred] = []
    /// An onset in the window now being measured showed another source.
    private var aecSuspect = false
    private var aecWithheld = 0
    private var published: (mode: DoubleTalkDetector.Mode, armed: Bool, basis: String)?
    /// Raw-minus-processed alignment, seconds: learned on this route, else
    /// the probe's measurement, else configured (`configureTapAlignment`).
    public private(set) var tapAlignment: Double = 0
    /// The learning of it, on this route (nil: not learned -- offline, tests).
    public var tapAlignmentLearner: TapAlignmentLearner? { alignment }
    private var alignment: TapAlignmentLearner?
    private var alignmentRoute = ""
    /// The taps' reported input latencies apart (ms): reported, never searched within.
    private var alignmentPriorMs = 0.0

    public init(config: AudioDaemonConfig, vad: VoiceActivityModel, turn: TurnCompletionModel,
                stt: StreamingTranscriber, processed: CaptureRing, raw: CaptureRing, echo: EchoReferenceProvider,
                inputDevice: String = "", turnTiming: TurnTiming? = nil, frontEndKey: String? = nil) {
        self.config = config
        self.frontEndKey = frontEndKey
        frontEnd = AdaptiveFrontEnd(settings: config.frontEndSettings,
                                    baseline: frontEndKey.flatMap { FrontEndBaselineStore.load(config.runtimeDirectory)[$0] }
                                        ?? .init())
        var t = turnTiming ?? TurnTiming(config: config)
        t.update(config: config)
        self.turnTiming = t
        self.inputDevice = inputDevice
        let seed = DoubleTalkDetector.Seed.from(config: config, device: inputDevice, rate: vad.geometry.sampleRate)
        doubleTalk = DoubleTalkDetector(policy: DoubleTalkPolicy(config: config), seed: seed.seed)
        seedWhy = seed.why
        self.vad = vad
        self.turn = turn
        self.stt = stt
        self.processed = processed
        self.raw = raw
        self.echo = echo
        rate = vad.geometry.sampleRate
        toModel = Resampler(from: processed.sampleRate, to: vad.geometry.sampleRate)!
        preRoll = PreRollEstimator(geometry: vad.geometry, floorMs: config.preRollFloorMs, ceilingMs: config.preRollCeilingMs)
        cursor = processed.framesWritten
        origin = cursor
        keep = Int((config.maxUtteranceSeconds + config.preRollCeilingMs / 1000 + 1) * vad.geometry.sampleRate)
        var c: AsyncStream<EarEvent>.Continuation!
        events = AsyncStream(bufferingPolicy: .bufferingNewest(1024)) { c = $0 }
        emit = c
    }

    public func setTapAlignment(ms: Double) { tapAlignment = ms / 1000 }

    /// Learn the tap alignment of `route` from here, starting at `ms` (from
    /// `basis`). `priorSeconds` (the taps' reported input latencies apart) is
    /// reported, not searched within: Core Audio does not report the
    /// voice-processing unit's own delay, which is what is learned.
    public func configureTapAlignment(route: String, ms: Double, basis: TapAlignmentBasis, priorSeconds: Double,
                                      quantumFrames: Int) {
        tapAlignment = ms / 1000
        alignmentRoute = route
        alignmentPriorMs = priorSeconds * 1000
        // One capture quantum: the delivery granularity the hardware imposes.
        let quantum = Double(max(1, quantumFrames)) / processed.sampleRate
        alignment = TapAlignmentLearner(
            policy: TapAlignmentPolicy(minPsr: config.tapAlignmentMinPsr, agreeing: config.tapAlignmentAgreeing),
            toleranceMs: quantum * 1000, alignmentMs: ms, basis: basis)
    }

    /// A voice sample's raw audio (cut at the alignment in force) against the
    /// processed tap's audio of the same span: the delay left between them,
    /// searched over the whole sample (any lag up to half of it), estimated
    /// off the actor at utility priority, then learned (`alignmentEstimated`).
    /// NEVER on the capture path: both are what the callbacks already wrote.
    private func estimateAlignment(startFrame: Int64, raw16: [Float]) {
        // Turns come seconds apart and an estimate takes milliseconds; each is
        // learned on this actor in the order it ends.
        guard alignment != nil, raw16.count > 1 else { return }
        let reference = slice(Int64((Double(startFrame - origin) * rate / processed.sampleRate).rounded()), raw16.count)
        Task.detached(priority: .utility) { [weak self] in
            let e = GccPhat.estimate(reference: reference, signal: raw16, maxLag: raw16.count / 2)
            await self?.alignmentEstimated(e)
        }
    }

    private func alignmentEstimated(_ e: GccPhat.Estimate?) {
        guard var learner = alignment, let e else { return }
        let moved = learner.observe(e, sampleRate: rate)
        alignment = learner
        if let ms = moved {
            tapAlignment = ms / 1000
            let dir = config.runtimeDirectory, route = alignmentRoute, turns = learner.policy.agreeing
            Task.detached(priority: .utility) { TapAlignmentStore.save(dir, route: route, alignmentMs: ms, turns: turns) }
        }
        emit.yield(.tapAlignment(TapAlignmentReport(
            route: alignmentRoute, alignmentMs: learner.alignmentMs, basis: learner.basis,
            residualMs: Double(e.lag) / rate * 1000, psr: e.psr.isFinite ? e.psr : nil, atEdge: e.atEdge,
            moved: moved != nil, agreeing: learner.recent.count, refused: learner.refused,
            priorMs: alignmentPriorMs)))
    }

    /// The words a turn's completeness is read by (the backend's turn
    /// lexicon); nil: on sound alone. False when the lexicon is not one this
    /// judge reads (its schema), and then nothing changes.
    @discardableResult
    public func setClauseLexicon(_ lexicon: ClauseLexicon?) -> Bool {
        guard let lexicon else { clauses = nil; floorHold = nil; return true }
        guard let judge = ClauseJudge(lexicon) else { return false }
        clauses = judge
        floorHold = speaking ? judge.hold(lastPartial) : nil
        return true
    }

    /// The lexicon the ears read turns by now (nil: on sound alone).
    public var clauseLexicon: ClauseLexicon? { clauses?.lexicon }

    /// The speaking state, and the floor event when it changes.
    private func setSpeaking(_ value: Bool) {
        guard value != speaking else { return }
        speaking = value
        emit.yield(.floor(held: value))
    }

    public var aecStatus: AECStatus {
        let dt = doubleTalk
        return AECStatus(armed: dt.armed, residual: dt.fraction.mean, windows: dt.liveWindows,
                         readyAt: config.aecReadyResidual, suppressedOnsets: aecSuppressed,
                         mode: dt.mode.rawValue, basis: dt.basis,
                         deviation: dt.fraction.mean == nil ? nil : dt.fraction.deviation,
                         userBelow: dt.userBelow, k: dt.policy.k, minWindows: dt.policy.minWindows,
                         minFill: dt.policy.minFill, windowMs: Double(measurementWindow) / rate * 1000,
                         windowBasis: DoubleTalkDetector.window(config: config, rate: rate).basis,
                         seedDevice: config.aecSeedDevice, seedApplied: dt.seed != nil, seedReason: seedWhy,
                         userOnsets: userOnsets, echoOnsets: echoOnsets, unknownOnsets: unknownOnsets,
                         lastDecision: lastDecision,
                         echoPath: EchoPathStatus(dt), withheldWindows: aecWithheld)
    }

    /// How far apart the two taps' newest frames may be, in host time, while
    /// both are alive: each client's largest callback as measured on this
    /// device, plus the tap alignment. The one tolerance for "the raw tap is
    /// late" -- the pending turn's wait and the differential watchdog both
    /// read it.
    private var rawDeliveryAllowance: Double {
        raw.largestDeliverySeconds + processed.largestDeliverySeconds + abs(tapAlignment)
    }

    /// Track where the raw tap last advanced (both write heads at that moment).
    private func noteRawProgress() {
        let r = raw.framesWritten
        if r != rawAdvance.raw { rawAdvance = (r, processed.framesWritten) }
    }

    /// How long, on the processed tap's clock, the raw tap has delivered
    /// nothing. A raw client that trails but keeps delivering stays near zero;
    /// a starved one grows with every processed callback.
    private var rawSilence: Double {
        Double(processed.framesWritten - rawAdvance.processed) / processed.sampleRate
    }

    /// The differential timestamp watchdog, run on the audio timeline (every
    /// `step`): the processed tap's elapsed time since the raw tap last
    /// advanced. Both taps hear one microphone on one clock, so a gap that
    /// GROWS past `rawDeliveryAllowance` is a starved client whatever its
    /// engine reports -- while a constant lag (a raw client a few callbacks
    /// late) is not. A raw tap that never delivered is judged from when its
    /// engine was started against this device's measured client start-up (the
    /// processed tap's own start-to-first-callback); unarmed, it is not judged.
    /// One `rawTapStalled` per stall.
    private func watchRawDelivery() {
        noteRawProgress()
        let tolerance = rawDeliveryAllowance
        let starved: Bool
        if raw.framesWritten == 0 {
            guard let armed = raw.armedHostTime, let startup = processed.startLatencySeconds,
                  let newest = processed.hostTime(ofFrame: processed.framesWritten) else { return }
            starved = HostClock.seconds(from: armed, to: newest) > startup + tolerance
        } else {
            starved = rawSilence > tolerance
        }
        if !starved {
            rawStallReported = false
            return
        }
        guard !rawStallReported else { return }
        rawStallReported = true
        emit.yield(.rawTapStalled(RawTapStall(trailsMs: raw.framesWritten == 0 ? nil : tapProgress.rawTrailsMs,
                                              silentMs: raw.framesWritten == 0 ? nil : rawSilence * 1000,
                                              allowanceMs: tolerance * 1000,
                                              rawFrames: raw.framesWritten, processedFrames: processed.framesWritten)))
    }

    /// A warm restart of the raw tap: its new ring replaces the starved one.
    /// The processed tap, the utterance in progress and STT carry on; a
    /// pending turn whose span the new ring does not hold completes saying so
    /// (its raw audio went with the old client).
    public func replaceRaw(_ ring: CaptureRing) {
        raw = ring
        rawStallReported = false
        rawAdvance = (0, processed.framesWritten)     // the new client's silence starts now
    }

    /// What each tap has delivered (see `TapProgress`). A raw tap that never
    /// delivers, or trails, shows here.
    public var tapProgress: TapProgress {
        func tap(_ r: CaptureRing) -> TapProgress.Tap {
            .init(frames: r.framesWritten, rate: r.sampleRate, largestDeliveryMs: r.largestDeliverySeconds * 1000)
        }
        var trails: Double? = nil
        if processed.framesWritten > 0, raw.framesWritten > 0,
           let ph = processed.hostTime(ofFrame: processed.framesWritten), let rh = raw.hostTime(ofFrame: raw.framesWritten) {
            trails = HostClock.seconds(from: rh, to: HostClock.add(seconds: tapAlignment, to: ph)) * 1000
        }
        return TapProgress(processed: tap(processed), raw: tap(raw), rawTrailsMs: trails, pendingTurn: pendingTurn != nil,
                           sampleDrops: sampleDrops)
    }

    /// One window of the echo-only distribution and of an onset alike.
    private var measurementWindow: Int { DoubleTalkDetector.window(config: config, rate: rate).samples }

    /// Both taps over the processed span [from, from + count), each against
    /// Daniel's exact reference for its own host-time span (the raw tap hears
    /// the same instant `tapAlignment` earlier), and how much of the window he
    /// filled. nil when the span is not (or no longer) in the buffer; the raw
    /// part is nil when the raw ring no longer holds it.
    private func measure(from: Int64, count: Int) async -> DoubleTalkDetector.Window? {
        guard from >= base, from + Int64(count) <= produced,
              let host = processed.hostTime(ofFrame: processedFrame(from)) else { return nil }
        let ref = await echo.reference(hostStart: host, frames: count, rate: rate)
        let fill = ref.overlapMs / (Double(count) / rate * 1000)
        let x = slice(from, count)
        let c = contamination(x, ref)
        let edges = DoubleTalkDetector.edgeLevels(processed: x, reference: ref.samples, micro: microWindow,
                                                  lead: echoLead, minFill: config.aecMinFill)
        var rawC: EchoContamination? = nil
        let r0h = HostClock.add(seconds: tapAlignment, to: host)
        if let seg = rawAudio(from: r0h, to: HostClock.add(seconds: Double(count) / rate, to: r0h)), !seg.samples.isEmpty {
            let n = min(count, seg.samples.count)
            let rref = await echo.reference(hostStart: r0h, frames: n, rate: rate)
            rawC = contamination(Array(seg.samples.prefix(n)), rref)
        }
        return .init(processed: c, raw: rawC, fill: fill, edge: edges)
    }

    /// The edge's micro-window, and the longest echo path, in model samples.
    private var microWindow: Int { max(1, Int((config.edgeWindowMs / 1000 * rate).rounded())) }
    private var echoLead: Int { Int((config.echoMaxDelayMs / 1000 * rate).rounded(.up)) }

    /// Nothing of Daniel's can be in [from, to): his reference is silent over
    /// it and over the longest echo path before it.
    private func danielSilent(from: Int64, to: Int64) async -> Bool {
        guard let (a, host) = echoReach(from), to > a else { return false }
        return await echo.reference(hostStart: host, frames: Int(to - a), rate: rate).overlapMs == 0
    }

    /// Where Daniel's echo into a span starting at `from` could begin: the
    /// longest echo path before it (frame, and its host time).
    private func echoReach(_ from: Int64) -> (frame: Int64, host: UInt64)? {
        let a = max(base, from - Int64(echoLead))
        return processed.hostTime(ofFrame: processedFrame(a)).map { (a, $0) }
    }

    private func contamination(_ x: [Float], _ ref: (samples: [Float], overlapMs: Double)) -> EchoContamination {
        ref.overlapMs > 0
            ? EchoContaminationEstimator.estimate(raw: x, reference: ref.samples, sampleRate: rate,
                                                  maxDelayMs: config.echoMaxDelayMs, overlapMs: ref.overlapMs)
            : .none()
    }

    /// The raw tap between two host times, at the model rate, with the skew
    /// between the requested start and the raw frame found. nil when the raw
    /// ring does not hold the span.
    private func rawAudio(from r0h: UInt64, to r1h: UInt64) -> (samples: [Float], r0: Int64, r1: Int64, ok: Bool)? {
        guard let r0 = raw.frame(atHostTime: r0h), let r1 = raw.frame(atHostTime: r1h), r1 > r0 else { return nil }
        let (res, seg) = raw.copy(from: r0, count: Int(r1 - r0))
        guard res == .ok else { return ([], r0, r1, false) }
        return (Resampler.convert(seg, from: raw.sampleRate, to: rate), r0, r1, true)
    }

    /// Measure the residual on one window of playback, and learn it if it is
    /// echo and nothing else. Not while an utterance is open; while a held
    /// onset awaits the speaker match the window is deferred until its
    /// verdict. A window in which an onset showed power the echo path does not
    /// predict (`aecSuspect`) may have held the user: it is withheld —
    /// learning it is how a missed talk-over raised the bar under the next.
    private func measureResidual() async {
        guard !speaking else { aecStart = nil; aecSuspect = false; return }
        let window = measurementWindow
        guard await echo.isAudible() else { aecStart = nil; aecSuspect = false; return }
        let start = aecStart ?? produced
        aecStart = start
        guard produced - start >= Int64(window) else { return }
        aecStart = produced
        let suspect = aecSuspect
        aecSuspect = false
        guard let m = await measure(from: start, count: window) else { return }
        if held != nil { deferred.append(Deferred(window: m, suspect: suspect)); return }
        learn([Deferred(window: m, suspect: suspect)], notOwner: false)
    }

    /// Teach the echo-only distribution the windows that are echo: those with
    /// no suspect onset — and the suspect ones too when the speaker match
    /// said the speech in them was not the owner's (`notOwner`).
    private func learn(_ ws: [Deferred], notOwner: Bool) {
        var changed = false
        for w in ws {
            if w.suspect, !notOwner { aecWithheld += 1; continue }
            if doubleTalk.observe(echoOnly: w.window) { changed = true }
        }
        if changed { publishIfChanged() }
    }

    /// The held onset was not confirmed: what was measured meanwhile.
    private func learnDeferred(notOwner: Bool) {
        let ws = deferred
        deferred = []
        learn(ws, notOwner: notOwner)
    }

    /// Report the canceller's state when what it means for barge-in changed.
    private func publishIfChanged() {
        let now = (doubleTalk.mode, doubleTalk.armed, doubleTalk.basis)
        if let p = published, p.mode == now.0, p.armed == now.1, p.basis == now.2 { return }
        published = now
        emit.yield(.aec(aecStatus))
    }

    public func update(config c: AudioDaemonConfig) {
        let window = measurementWindow
        config = c
        var g = vad.geometry
        g.onsetWindows = c.vadOnsetWindows
        preRoll.update(geometry: g)
        keep = Int((c.maxUtteranceSeconds + c.preRollCeilingMs / 1000 + 1) * rate)
        turnTiming.update(config: c)
        let seed = DoubleTalkDetector.Seed.from(config: c, device: inputDevice, rate: rate)
        seedWhy = seed.why
        if measurementWindow != window {
            // A different window is a different statistic: start over.
            aecStart = nil
            doubleTalk.reset(seed: seed.seed)
        }
        doubleTalk.update(policy: DoubleTalkPolicy(config: c), seed: seed.seed)
        publishIfChanged()
    }

    /// Decide an onset whose trigger is `trigger` while Daniel is audible.
    private func decideOnset(trigger: Int64) async -> DoubleTalkDecision {
        let w = measurementWindow
        let m = await measure(from: trigger - Int64(w), count: w)
        var d = doubleTalk.decide(onset: m)
        // Why the window held the reference it did: said with every onset.
        if let host = processed.hostTime(ofFrame: processedFrame(trigger - Int64(w))) {
            d.reference = await echo.referenceTrace(hostStart: host)
        }
        switch d.verdict {
        case .user: d.action = config.bargeInEnabled ? "stop" : "listen"
        case .echo: d.action = "ignore"
        case .unknown:
            // Undecidable from the signal: only the speaker match may stop
            // Daniel. Without it (barge-in or the check disabled) the onset is
            // held, as an echo would be.
            d.action = config.bargeInEnabled && config.bargeInSpeakerCheck ? "verify" : "hold"
        }
        // The edge: the onset's last instants are louder than any echo-only
        // instant, whatever the long window (which averages them away) says.
        // Fast evidence, so a reversible act: pause, then listen. Not for a
        // run the match already heard and found not to be the owner, nor
        // while Daniel is already paused for one.
        if d.verdict != .user, d.edge, config.bargeInEnabled, config.edgePauseEnabled, !runCleared,
           edge == nil, held?.paused != true {
            d.action = "pause"
        }
        return d
    }

    /// Run until cancelled.
    public func run() async {
        let hopSeconds = Double(vad.geometry.hopSamples) / rate
        let pollNs = UInt64(max(0.005, hopSeconds / 4) * 1e9)
        while !Task.isCancelled {
            await step()
            try? await Task.sleep(nanoseconds: pollNs)
        }
    }

    /// One pass: ingest what the ring has, analyse every complete window.
    public func step() async {
        ingest()
        watchRawDelivery()
        if pendingTurn != nil {
            await completePendingTurn()
            if pendingTurn != nil { return }      // nothing after the turn is reported before it
        }
        let g = vad.geometry
        while vadNext + Int64(g.windowSamples) <= produced {
            let window = slice(vadNext, g.windowSamples)
            let t0 = HostClock.now
            let p = (try? await vad.probability(window)) ?? 0
            preRoll.observe(inference: HostClock.seconds(from: t0, to: HostClock.now))
            let windowEnd = vadNext + Int64(g.windowSamples)
            await analyse(probability: Double(p), windowStart: vadNext, windowEnd: windowEnd)
            vadNext += Int64(g.hopSamples)
        }
        expireHeld()
        await sampleEarly()
        if lastTurn != nil, !danielSinceTurn, !speaking, await echo.isAudible() { danielSinceTurn = true }
        await measureResidual()
        if speaking { await feedSTT(upTo: produced) }
    }

    /// A held onset nobody answered for (an older backend, a lost verdict)
    /// stops holding after the verdict bound — on the audio timeline the ears
    /// live on — so learning resumes.
    private func expireHeld() {
        guard let h = held, Double(produced - h.trigger) / rate * 1000 > config.bargeInVerdictCapMs else { return }
        held = nil
        if h.paused { askResume(h.id, "no_verdict") }
        learnDeferred(notOwner: false)
    }

    private func askPause(_ p: SoftPause) {
        pendingPauseEvents += 1
        emit.yield(.softPause(p))
    }

    private func askResume(_ id: String, _ reason: String) {
        resumingRun = true
        pendingPauseEvents += 1
        emit.yield(.softResume(id: id, reason: reason))
    }

    /// Daniel was asked to pause for an edge. Until his reference and its
    /// echo path are silent, nothing heard says anything; from then on it is
    /// not him. Speech that goes on is held (he stays paused) for the speaker
    /// match; one micro-window of silence means the edge was his own, and he
    /// resumes. A pause that never silences him is given up after the verdict
    /// bound.
    private func follow(edge e: Edge, probability p: Double, windowStart: Int64, windowEnd: Int64) async {
        consecutive = 0
        guard await danielSilent(from: windowStart, to: windowEnd) else {
            if Double(windowEnd - e.trigger) / rate * 1000 > config.bargeInVerdictCapMs {
                edge = nil
                askResume(e.id, "pause_not_effective")
            }
            return
        }
        let quietFrom = e.quietFrom ?? windowStart
        edge?.quietFrom = quietFrom
        if p >= frontEnd.startThreshold(windowDb: windowDb(windowStart, windowEnd)) {
            edge = nil
            var d = e.decision
            d.action = "paused"
            held = Held(id: e.id, start: e.start, trigger: windowEnd, onsetDelay: e.onsetDelay, decision: d,
                        run: runSerial, paused: true)
            emit.yield(.candidate(BargeCandidate(id: e.id, onsetAudio: slice(e.start, Int(windowEnd - e.start)),
                                                 decision: d, paused: true)))
        } else if windowEnd - quietFrom >= Int64(microWindow) {
            edge = nil
            askResume(e.id, "silent_after_pause")
        }
    }

    /// The speaker match confirmed a held onset as the owner: its utterance
    /// opens from the held start (pre-roll included), and STT catches up.
    /// False when it is no longer held, an utterance is already open, or its
    /// audio has left the buffer.
    @discardableResult
    public func confirm(candidate id: String) async -> Bool {
        guard let h = held, h.id == id else { return false }
        held = nil
        deferred = []
        guard !speaking, h.start >= base else { return false }
        if let d = h.onsetDelay { preRoll.observe(delay: d) }
        var decision = h.decision
        decision.action = "verified"
        await begin(id: id, start: h.start, trigger: h.trigger, onsetDelay: h.onsetDelay, decision: decision)
        return true
    }

    /// The speaker match did not confirm a held onset: it is dropped.
    /// `notOwner`: the match heard someone who is clearly not the owner — so
    /// what was measured meanwhile, and the rest of the run it was held in,
    /// is not the owner's voice and teaches the echo path. False when it
    /// could not tell: that is not evidence the user was silent.
    public func release(candidate id: String, notOwner: Bool = false) {
        guard let h = held, h.id == id else { return }
        held = nil
        if notOwner, h.run == runSerial, runVerdict != nil {
            runCleared = true
            aecSuspect = false
        }
        if h.paused { askResume(h.id, notOwner ? "not_owner" : "undecided") }
        learnDeferred(notOwner: notOwner)
    }

    /// The verdict of the current run of speech windows (nil: the VAD
    /// dropped). True when it changed: a new run, which nothing has cleared.
    @discardableResult
    private func setRun(_ v: DoubleTalkVerdict?) -> Bool {
        guard runVerdict != v else { return false }
        runVerdict = v
        runSerial += 1
        runCleared = false
        return true
    }

    private func ingest() {
        let w = processed.framesWritten
        if cursor < processed.oldestFrame {
            // We fell behind the ring (the process was descheduled for longer
            // than the ring holds). The history is not contiguous any more:
            // say so, end any utterance honestly, and resync.
            let lost = processed.oldestFrame - cursor
            emit.yield(.gap(lostFrames: lost))
            resync(at: w)
            return
        }
        let n = Int(w - cursor)
        guard n > 0 else { return }
        let (r, chunk) = processed.copy(from: cursor, count: n)
        guard r == .ok else { resync(at: processed.framesWritten); return }
        cursor = w
        let out = toModel.process(chunk)
        buf.append(contentsOf: out)
        produced += Int64(out.count)
        if buf.count > keep + 4 * vad.geometry.windowSamples {
            let drop = buf.count - keep
            buf.removeFirst(drop)
            base += Int64(drop)
        }
    }

    private func resync(at frame: Int64) {
        toModel.reset()
        cursor = frame
        origin = frame
        buf.removeAll()
        base = 0; produced = 0; vadNext = 0
        consecutive = 0
        // Indices into the old history mean nothing now: a pause that
        // depended on them ends, so Daniel is never left paused.
        if let e = edge { edge = nil; askResume(e.id, "capture_gap") }
        if let h = held, h.paused { held = nil; deferred = []; askResume(h.id, "capture_gap") }
        if speaking { setSpeaking(false); floorHold = nil; Task { await stt.reset() } }
        earlySample = nil                                 // its utterance ended without a turn
        Task { await vad.reset() }
    }

    /// The front end as it stands (status, tests): the bars, and the floors learned.
    public var frontEndState: (start: Double, cont: Double, speechFloor: Double?, energyFloorDb: Double?) {
        (frontEnd.roomStart, frontEnd.continueThreshold, frontEnd.speechFloor.value, frontEnd.energyFloorDb.value)
    }

    /// One window's energy, dBFS.
    private func windowDb(_ from: Int64, _ to: Int64) -> Double {
        meanSquareDb(slice(from, Int(max(1, to - from)))[...])
    }

    /// An IDLE window teaches the room's speech floor: no turn open, no onset
    /// held or followed, past the post-turn hangover, and JARVIS's own voice
    /// silent over it -- neither the user nor JARVIS is ever learned as the room.
    private func sampleRoom(probability p: Double, windowStart: Int64, windowEnd: Int64) async {
        guard !speaking, edge == nil, held == nil, !resumingRun else { return }
        if let last = lastTurn, Double(windowStart - last.end) / rate * 1000 < config.floorHangoverMs { return }
        // His silence over the window and the longest echo path before it,
        // asked in O(1) (`audible(since:)`): this runs on every idle window,
        // and rebuilding his reference on the mouth's queue each time held
        // that queue's playback work behind it.
        guard let (_, host) = echoReach(windowStart), !(await echo.audible(since: host)) else { return }
        if frontEnd.observeIdle(probability: p) { keepBaseline() }
    }

    /// The device's quiet baseline changed: kept for the next boot.
    private func keepBaseline() {
        guard let key = frontEndKey else { return }
        FrontEndBaselineStore.save(frontEnd.baseline, key: key, directory: config.runtimeDirectory)
    }

    private func slice(_ from: Int64, _ count: Int) -> [Float] {
        let a = Int(max(from, base) - base)
        let b = min(buf.count, a + count)
        guard a < b else { return [Float](repeating: 0, count: count) }
        var out = Array(buf[a..<b])
        if out.count < count { out = [Float](repeating: 0, count: count - out.count) + out }
        return out
    }

    /// Processed-ring frame of model index `i`.
    private func processedFrame(_ i: Int64) -> Int64 {
        origin + Int64((Double(i) * processed.sampleRate / rate).rounded())
    }

    private func analyse(probability p: Double, windowStart: Int64, windowEnd: Int64) async {
        let energy = windowDb(windowStart, windowEnd)
        let on = frontEnd.startThreshold(windowDb: energy)
        let off = frontEnd.continueThreshold
        if speaking, p >= off { speechWindowsDb.append(energy) }
        if !speaking {
            if let e = edge {
                await follow(edge: e, probability: p, windowStart: windowStart, windowEnd: windowEnd)
                return
            }
            // Daniel is paused for a held onset: what is said meanwhile waits
            // in the buffer for its verdict (it opens from the held start).
            if held?.paused == true { consecutive = 0; return }
            if resumingRun {
                if p < on { resumingRun = false }
                else if await echo.isAudible() { resumingRun = false }
                else { consecutive = 0; return }
            }
            if p >= on {
                consecutive += 1
                if consecutive >= max(1, config.vadOnsetWindows) {
                    // While Daniel plays, an onset on the processed tap may be
                    // his residual echo: decided on this onset's own window
                    // against the echo-only distribution (DoubleTalk.swift).
                    guard await echo.isAudible() else { await onset(trigger: windowEnd, doubleTalk: nil); return }
                    let d = await decideOnset(trigger: windowEnd)
                    lastDecision = d
                    switch d.verdict {
                    case .user: userOnsets += 1
                    case .echo: echoOnsets += 1
                    case .unknown: unknownOnsets += 1
                    }
                    // Re-decided every hop (the user may start inside a run
                    // of echo), reported when the run's verdict changes.
                    let fresh = setRun(d.verdict)
                    // Power the echo path does not predict: the window being
                    // measured may hold the user — unless the match already
                    // heard this run and it was not the owner.
                    if d.showsAnotherSource, !runCleared { aecSuspect = true }
                    if fresh { emit.yield(.doubleTalk(d)) }
                    switch d.action {
                    case "stop", "listen":
                        setRun(nil)
                        await onset(trigger: windowEnd, doubleTalk: d)
                    case "pause":
                        consecutive = 0
                        aecSuppressed += 1
                        held = nil                             // a pause supersedes a hold he spoke through
                        let (start, delay) = utteranceStart(trigger: windowEnd)
                        let id = UUID().uuidString
                        edge = Edge(id: id, start: start, trigger: windowEnd, onsetDelay: delay, decision: d)
                        askPause(SoftPause(id: id, decision: d))
                    case "verify" where fresh && held == nil:
                        consecutive = 0
                        aecSuppressed += 1
                        hold(trigger: windowEnd, decision: d)
                    default:                                  // ignore, hold, or already held
                        consecutive = 0
                        aecSuppressed += 1
                    }
                }
            } else {
                consecutive = 0
                setRun(nil)
                await sampleRoom(probability: p, windowStart: windowStart, windowEnd: windowEnd)
            }
            return
        }
        if p >= on {
            // Speech again: the silence was a pause inside the turn.
            // Whatever Smart Turn answered in it, the speaker went on.
            if let s = silenceStart {
                turnTiming.observe(pause: Double(windowStart - s) / rate)
                turnTiming.observe(wentOnAt: firstAnswer)
                voicedRuns.append((processedFrame(windowStart), nil))
            }
            silenceStart = nil
            probedAt = nil
            pauseProbed = false
            firstAnswer = nil
        } else if p < off, silenceStart == nil {
            silenceStart = windowStart
            if let last = voicedRuns.indices.last, voicedRuns[last].end == nil {
                voicedRuns[last].end = processedFrame(windowStart)
            }
        }
        let lengthS = Double(windowEnd - uttStart) / rate
        if lengthS >= config.maxUtteranceSeconds { await end(at: windowEnd, reason: "max_length"); return }
        guard let s = silenceStart else { return }
        let silenceMs = Double(windowEnd - s) / rate * 1000
        // The words so far may hold the floor (TurnClause.swift): the bound
        // on the silence is then the held one, and the model's ends wait --
        // all of them for a "hold", the early one for an "extend".
        let held = floorHold
        let ceiling = held == nil ? config.turnMaxSilenceMs : max(config.turnMaxSilenceMs, config.turnHeldMaxSilenceMs)
        if silenceMs >= ceiling { await end(at: windowEnd, reason: held == nil ? "max_silence" : "held_max_silence"); return }
        // First probe: Smart Turn ends the turn at once only above the bar its
        // own false ends for this speaker set (the configured p until learned).
        // Its answer is learned from whatever the words say.
        if silenceMs >= config.turnProbeSilenceMs, probedAt == nil {
            probedAt = windowEnd
            if let prob = await completion(upTo: windowEnd) {
                firstAnswer = prob
                if held == nil, turnTiming.endsEarly(prob, configured: config.turnCompleteProbability) {
                    await end(at: windowEnd, reason: "model"); return
                }
            }
        }
        // Past the longest pause this speaker makes inside a turn: ask again
        // (with the longer silence in its context); the silence is evidence
        // too, so the answer needs the configured p at most. Words that only
        // EXTEND the turn ("yes I can" may end on "can") allow this end.
        if let bound = turnTiming.pauseBound, probedAt != nil, !pauseProbed, silenceMs >= bound * 1000 {
            pauseProbed = true
            if held?.strength != .hold, let prob = await completion(upTo: windowEnd),
               turnTiming.endsAfterPause(prob, configured: config.turnCompleteProbability) {
                await end(at: windowEnd, reason: "model_after_pause")
            }
        }
    }

    private func completion(upTo windowEnd: Int64) async -> Double? {
        let audio = slice(uttStart, Int(windowEnd - uttStart))
        guard let prob = try? await turn.completionProbability(audio) else { return nil }
        lastTurnP = Double(prob)
        return Double(prob)
    }

    /// Where the utterance triggered at `trigger` began: the derived pre-roll
    /// back, or the traced onset if earlier (with the traced delay).
    /// Never before the last turn's end: the pre-roll must not re-transcribe
    /// the turn just answered (a continuation is decided separately).
    private func utteranceStart(trigger: Int64) -> (start: Int64, onsetDelay: Double?) {
        let ceiling = Int64(preRoll.ceilingSeconds * rate)
        let floor = max(base, trigger - ceiling, lastTurn?.end ?? base)
        let searchFrom = floor
        let span = slice(searchFrom, Int(trigger - searchFrom))
        var onsetDelay: Double? = nil
        var start = trigger - Int64(preRoll.preRollSeconds * rate)
        if let tr = OnsetTraceBack.trace(span, sampleRate: rate, snrDb: config.onsetSnrDb,
                                         silence: config.noiseFloorBounds.silenceMeanSquare) {
            // The room's energy floor, as the trace read it before the speech
            // (learned as the turn begins). The trace reports only a rise of
            // onsetSnrDb above its oldest quarter, so its floor lies below the
            // speech; a span that began mid-speech has no rise, and no floor.
            pendingNoiseFloor = tr.noiseFloor
            let traced = searchFrom + Int64(tr.onsetIndex)
            onsetDelay = Double(trigger - traced) / rate
            start = min(start, traced)
        }
        return (max(start, floor), onsetDelay)
    }

    /// Hold an undecided onset for the speaker match (no utterance yet).
    private func hold(trigger: Int64, decision: DoubleTalkDecision) {
        let (start, delay) = utteranceStart(trigger: trigger)
        let id = UUID().uuidString
        held = Held(id: id, start: start, trigger: trigger, onsetDelay: delay, decision: decision, run: runSerial)
        emit.yield(.candidate(BargeCandidate(id: id, onsetAudio: slice(start, Int(trigger - start)), decision: decision)))
    }

    private func onset(trigger: Int64, doubleTalk decision: DoubleTalkDecision?) async {
        let (start, onsetDelay) = utteranceStart(trigger: trigger)
        if let d = onsetDelay { preRoll.observe(delay: d) }
        // Resumed within the speaker's pause window after the last turn, with
        // no reply in between: the same turn, from its start.
        // (Not after max_length: that turn is as long as a turn may be.)
        if config.turnContinuation, decision == nil, let last = lastTurn, !danielSinceTurn, last.start >= base,
           last.reason != "max_length" {
            let resumed = onsetDelay.map { trigger - Int64($0 * rate) } ?? start
            let gap = Double(max(0, resumed - last.speechEnd)) / rate
            if gap <= turnTiming.continuationWindow(maxSilenceSeconds: config.turnMaxSilenceMs / 1000) {
                turnTiming.observe(continuationAfter: gap, firstAnswer: last.p)
                lastTurn?.judged = true
                // Its words go on from the last turn's start; its voice
                // sample is the resumption's own (that start's audio is what
                // the ring overwrites first).
                await begin(id: UUID().uuidString, start: last.start, trigger: trigger, onsetDelay: onsetDelay,
                            decision: nil, continues: last.id, sampleFrom: start)
                return
            }
        }
        // Not a continuation, and not spoken over Daniel (an interruption may
        // be either): the last turn was over. Its first answer is one of a
        // finished turn's. (Not after max_length: nothing ended that turn.)
        if decision == nil, let last = lastTurn, !last.judged, last.reason != "max_length" {
            turnTiming.observe(finishedAt: last.p)
            lastTurn?.judged = true
        }
        await begin(id: UUID().uuidString, start: start, trigger: trigger, onsetDelay: onsetDelay, decision: decision)
    }

    private func begin(id: String, start: Int64, trigger: Int64, onsetDelay: Double?, decision: DoubleTalkDecision?,
                       continues: String? = nil, sampleFrom: Int64? = nil) async {
        consecutive = 0
        setSpeaking(true)
        floorHold = nil
        continuesId = continues
        pauseProbed = false
        held = nil
        deferred = []                                  // an utterance: the user may be in them
        uttId = id
        silenceStart = nil; probedAt = nil; lastTurnP = nil; firstAnswer = nil; lastPartial = ""
        uttStart = start
        // Speech from where the onset trace found it (the pre-roll before it is
        // margin for the recogniser, not voice); from the start when untraced.
        let spoken = onsetDelay.map { max(start, trigger - Int64(($0 * rate).rounded())) } ?? start
        voicedRuns = [(processedFrame(spoken), nil)]
        sttFed = start
        let from = sampleFrom ?? start
        let until = from + Int64((config.voiceSampleWindowMs / 1000 * rate).rounded(.up))
        earlySample = EarlySample(id: id, fromFrame: processedFrame(from), untilFrame: processedFrame(until),
                                  untilIndex: until)
        speechWindowsDb = []
        turnBars = (frontEnd.roomStart, frontEnd.continueThreshold)
        // The floor this onset's trace read just before the speech, then the
        // turn is measured against the floor as it now stands.
        if let f = pendingNoiseFloor, frontEnd.observeNoiseFloor(meanSquare: f) { keepBaseline() }
        pendingNoiseFloor = nil
        turnAmbientDb = frontEnd.energyFloorDb.value
        await stt.reset()
        let playing = decision != nil ? true : await echo.isAudible()
        overlapped = playing
        let host = processed.hostTime(ofFrame: processedFrame(trigger)) ?? HostClock.now
        emit.yield(.speechStart(SpeechStart(
            utteranceId: uttId, hostTime: host, duringPlayback: playing,
            preRollMs: Double(trigger - start) / rate * 1000,
            onsetDelayMs: onsetDelay.map { $0 * 1000 },
            onsetAudio: slice(start, Int(trigger - start)), doubleTalk: decision, continues: continues)))
    }

    private func feedSTT(upTo end: Int64) async {
        guard end > sttFed else { return }
        let chunk = slice(sttFed, Int(end - sttFed))
        sttFed = end
        if let text = try? await stt.append(chunk), text != lastPartial, !text.isEmpty {
            lastPartial = text
            floorHold = clauses?.hold(text)
            emit.yield(.partial(utteranceId: uttId, text: text))
        }
        if !overlapped, await echo.isAudible() { overlapped = true }
    }

    private func end(at endIndex: Int64, reason: String) async {
        let speechEnd = silenceStart ?? endIndex
        await feedSTT(upTo: endIndex)
        // The bias report belongs to the pass that produced the text: when the
        // final pass fails, the partial stands and no report is claimed for it.
        let finished = try? await stt.finish()
        let bias = finished == nil ? nil : await stt.lastBias()
        let recognition = finished == nil ? nil : await stt.lastRecognition()
        let text = (finished ?? lastPartial).trimmingCharacters(in: .whitespacesAndNewlines)
        let heldBy = floorHold
        floorHold = nil
        setSpeaking(false)
        consecutive = 0
        let id = uttId, start = uttStart
        lastTurn = LastTurn(id: id, start: start, speechEnd: silenceStart ?? endIndex, end: endIndex,
                            p: firstAnswer, reason: reason)
        danielSinceTurn = false
        // The voice sample goes FIRST: the backend's gate needs the audio of
        // the turn before the turn's command runs, and the channel is ordered.
        // The raw tap is a second HAL client with its own callbacks, so when
        // the processed tap ends the turn the raw tap may not have delivered
        // its last instant yet. Read then, the span is "not yet written"; that
        // was reported as lost, and every turn reached the backend without its
        // audio. The turn now completes once the raw tap has delivered it, on
        // the audio timeline (`step`), never by waiting on a clock.
        pendingTurn = PendingTurn(
            turn: TurnEnd(utteranceId: id, text: text, speechMs: Double(endIndex - start) / rate * 1000,
                          reason: reason, turnProbability: lastTurnP, overlappedPlayback: overlapped,
                          continues: continuesId,
                          voicedMs: Double(speechEnd - start) / rate * 1000,
                          endpointWaitMs: Double(endIndex - speechEnd) / rate * 1000,
                          floor: heldBy?.reason,
                          // Both on the audio's own timeline (when those frames
                          // were captured), read against the clock once, as the
                          // turn leaves: finalize_ms is then everything after the
                          // deciding frame -- processing, the recogniser's final
                          // pass, the raw tap's catch-up.
                          speechEndedHost: processed.hostTime(ofFrame: processedFrame(speechEnd)),
                          decidedHost: processed.hostTime(ofFrame: processedFrame(endIndex)),
                          bias: bias, recognition: recognition,
                          acoustics: speechAcoustics()),
            startFrame: processedFrame(start), endFrame: processedFrame(endIndex),
            // Only the speaker match on a barge-in's onset reads this tap.
            processed16k: config.bargeInSpeakerCheck || config.processedTurnAudio
                ? slice(start, Int(endIndex - start)) : nil,
            voiced: closedRuns(at: processedFrame(endIndex)))
        await completePendingTurn()
    }

    /// Emit the pending turn's voice sample (or why it has none), then the
    /// turn, once the raw tap covers its span. While the raw tap is late but
    /// still delivering, the turn waits. Only a raw tap that has STOPPED --
    /// nothing delivered while the processed tap delivered more than either
    /// client's largest callback (as measured on this device) plus the tap
    /// alignment -- sends the turn without its audio, saying why.
    private func completePendingTurn() async {
        guard let p = pendingTurn else { return }
        let early = earlySample?.id == p.turn.utteranceId ? earlySample : nil
        if early?.sent != true {
            // A turn shorter than the window: its sample is the window cut
            // at the turn's end (the whole turn, or the resumption's part).
            let from = early?.fromFrame ?? p.startFrame
            let until = min(p.endFrame, early?.untilFrame ?? p.endFrame)
            switch await rawSample(id: p.turn.utteranceId, startFrame: from, endFrame: until, voiced: p.voiced,
                                   acoustics: p.turn.acoustics) {
            case .sample(let v):
                emit.yield(.voiceSample(v))
            case .missing(let m):
                sendMissing(m)
            case .behind(let ms):
                // Late but delivering is waited for; only a raw tap silent for
                // longer than the tolerance sends the turn without its audio.
                noteRawProgress()
                if rawSilence <= rawDeliveryAllowance { return }
                sendMissing(VoiceSampleMissing(utteranceId: p.turn.utteranceId, reason: "raw_tap_behind", rawBehindMs: ms))
            }
        }
        if early != nil { earlySample = nil }
        pendingTurn = nil
        if let x = p.processed16k, !x.isEmpty {
            emit.yield(.processedSample(ProcessedSample(utteranceId: p.turn.utteranceId, processed16k: x,
                                                        overlappedPlayback: p.turn.overlappedPlayback)))
        }
        emit.yield(.turnEnd(p.turn))
    }

    private enum RawSample { case sample(VoiceSample), missing(VoiceSampleMissing), behind(ms: Double) }

    /// The open utterance's speech so far against the room's floor.
    private func speechAcoustics() -> TurnAcoustics {
        frontEnd.acoustics(speechWindowsDb: speechWindowsDb,
                           opening: slice(uttStart, max(1, Int(config.boundaryMs / 1000 * rate)))[...],
                           ambientDb: turnAmbientDb,
                           startThreshold: turnBars.start, continueThreshold: turnBars.cont)
    }

    /// The open utterance's voiced runs, each closed, the open one at `frame`.
    private func closedRuns(at frame: Int64) -> [(start: Int64, end: Int64)] {
        voicedRuns.map { ($0.start, $0.end ?? max($0.start, frame)) }
    }

    /// `runs` (processed-ring frames) within the sample that begins at
    /// `startFrame`, as [start, end) offsets into its `count` samples at the
    /// model rate (the sample's length is its span's, so `count` clips both ends).
    static func spans(_ runs: [(start: Int64, end: Int64)], from startFrame: Int64,
                      framesPerSample: Double, count: Int) -> [[Int]] {
        runs.compactMap { r in
            let s = Int((Double(max(r.start, startFrame) - startFrame) / framesPerSample).rounded())
            let e = min(count, Int((Double(r.end - startFrame) / framesPerSample).rounded()))
            return e > s ? [s, e] : nil
        }
    }

    /// The open utterance's voice sample, sent as soon as its window has been
    /// captured and the raw tap has delivered it -- before the turn is
    /// decided, so the backend can judge who is speaking while they still
    /// are. A raw tap still delivering it is waited for on the next pass; a
    /// window the ring cannot give is left to the turn's end, which says why.
    private func sampleEarly() async {
        guard speaking, let e = earlySample, e.id == uttId, !e.sent, produced >= e.untilIndex else { return }
        switch await rawSample(id: e.id, startFrame: e.fromFrame, endFrame: e.untilFrame,
                               voiced: closedRuns(at: e.untilFrame), acoustics: speechAcoustics()) {
        case .sample(let v):
            emit.yield(.voiceSample(v))
            earlySample?.sent = true
        case .behind:
            return
        case .missing:
            earlySample?.untilIndex = .max                 // not again: the turn's end reads it, and reports
        }
    }

    /// Turns sent without their voice sample, by reason: actor state, so
    /// counted without a lock, and reported with the taps (`tapProgress`).
    private var sampleDrops: [String: Int] = [:]

    private func sendMissing(_ m: VoiceSampleMissing) {
        sampleDrops[m.reason, default: 0] += 1
        emit.yield(.voiceSampleMissing(m))
    }

    /// The raw tap's copy of the processed-ring span [startFrame, endFrame),
    /// found by HOST TIME, with its contamination measured against Daniel's
    /// reference over the same span;
    /// `behind` while the raw tap has not delivered the span's end yet.
    private func rawSample(id: String, startFrame: Int64, endFrame: Int64,
                           voiced: [(start: Int64, end: Int64)], acoustics: TurnAcoustics?) async -> RawSample {
        func missing(_ reason: String, lost: Int64 = 0) -> RawSample {
            .missing(VoiceSampleMissing(utteranceId: id, reason: reason, lostFrames: lost))
        }
        guard let h0 = processed.hostTime(ofFrame: startFrame),
              let h1 = processed.hostTime(ofFrame: endFrame) else { return missing("no_processed_time") }
        // VPIO delays the processed tap: the raw tap hears the same instant
        // `tapAlignment` earlier (probe-split-tap measured -20.5 ms on the
        // operator's Mac), so the raw span is shifted by it.
        let r0h = HostClock.add(seconds: tapAlignment, to: h0)
        let r1h = HostClock.add(seconds: tapAlignment, to: h1)
        guard raw.framesWritten > 0, let r0 = raw.frame(atHostTime: r0h), let r1 = raw.frame(atHostTime: r1h)
        else { return missing("raw_tap_silent") }
        guard r1 > r0 else { return missing("empty_span") }
        let behindMs = { Double(r1 - self.raw.framesWritten) / self.raw.sampleRate * 1000 }
        if r1 > raw.framesWritten { return .behind(ms: behindMs()) }
        let (res, seg) = raw.copy(from: r0, count: Int(r1 - r0))
        switch res {
        case .ok: break
        case .notYet: return .behind(ms: behindMs())
        case .lost:
            // Not a capture gap (the processed tap's history is whole): this
            // span of the RAW ring could not be read. It said "capture gap"
            // as well as "no voice sample" for every one (2026-11-25 13:15).
            if r0 < 0 {
                return missing("raw_before_tap_start", lost: r1 - r0)
            }
            let lagMs = Double(raw.framesWritten - r1) / raw.sampleRate * 1000
            return .missing(VoiceSampleMissing(utteranceId: id, reason: "raw_overwritten", lostFrames: r1 - r0,
                                               readLagMs: lagMs, ringSeconds: Double(raw.capacity) / raw.sampleRate))
        }
        let raw16 = Resampler.convert(seg, from: raw.sampleRate, to: rate)
        let ref = await echo.reference(hostStart: r0h, frames: raw16.count, rate: rate)
        let contamination = ref.overlapMs > 0
            ? EchoContaminationEstimator.estimate(raw: raw16, reference: ref.samples, sampleRate: rate,
                                                  maxDelayMs: config.echoMaxDelayMs, overlapMs: ref.overlapMs)
            : .none()
        var cleanFrom = 0
        if ref.overlapMs > 0, let last = ref.samples.lastIndex(where: { $0 != 0 }) {
            cleanFrom = min(raw16.count, last + 1 + Int((config.echoMaxDelayMs / 1000 * rate).rounded(.up)))
        }
        let skew = raw.hostTime(ofFrame: r0).map { HostClock.seconds(from: r0h, to: $0) * 1000 }
        // The voiced runs are the processed tap's; the raw span is the same
        // instants (shifted by the tap alignment), so their offsets carry over.
        let spans = Ears.spans(voiced, from: startFrame,
                               framesPerSample: processed.sampleRate / rate, count: raw16.count)
        // Both taps heard the same speech, and only the user's (JARVIS was not
        // playing: with him, the processed tap has his echo removed and the raw
        // has it): what the alignment is learned from.
        if ref.overlapMs == 0, !spans.isEmpty {
            estimateAlignment(startFrame: startFrame, raw16: raw16)
        }
        return .sample(VoiceSample(utteranceId: id, raw16k: raw16, contamination: contamination,
                                   tapSkewMs: skew, cleanFrom: cleanFrom, voicedSpans: spans, acoustics: acoustics))
    }
}
