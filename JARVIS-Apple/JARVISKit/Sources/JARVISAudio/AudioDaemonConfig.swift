//  AudioDaemonConfig.swift
//  JARVISAudio
//
//  Every threshold, window, timeout and bound the daemon uses, from ONE
//  surface shared with the Python side.
//
//  The names are environment variable names, and they mean the same thing on
//  both sides of the channel: the daemon reads them from its environment at
//  boot, and the backend sends the same names in its `welcome` frame
//  (`backend/audio/mac_audio_link.py::daemon_config`) so the operator's
//  settings in `.env` reach the daemon without a second file. Backend values
//  win over the daemon's environment for the tunables; paths are boot facts and
//  only the environment can set them (a daemon cannot move its socket after it
//  has bound it).
//
//  Conventions copied from the Python side (`barge_in_policy._setting`): an
//  unset value takes the default, an invalid one takes the default AND is
//  reported — a typo never breaks listening, and never passes silently.
//
//  Nothing here is a sample count or a frame size. Those are derived at run
//  time from the hardware format and the models' own input shapes; this file
//  holds only what is a genuine choice.

import Foundation
import JARVISKit

public struct AudioDaemonConfig: Sendable, Equatable {

    // MARK: Paths (boot facts — environment only)

    /// Socket and channel key live here (0700). `JARVIS_AUDIOD_RUNTIME_DIR`.
    public var runtimeDirectory: URL
    /// Model weights, installed by `scripts/voice/setup_audio_models.py`.
    /// `JARVIS_AUDIOD_MODELS_DIR`.
    public var modelsDirectory: URL

    // MARK: Pre-roll

    /// Floor of the derived pre-roll. The operator's 500 ms; the derivation
    /// may only lengthen it. `JARVIS_AUDIOD_PREROLL_FLOOR_MS`.
    public var preRollFloorMs: Double
    /// Ceiling of the derived pre-roll — bounds the adaptive margin, so a run
    /// of pathological onsets cannot grow it without limit.
    /// `JARVIS_AUDIOD_PREROLL_MAX_MS`.
    public var preRollCeilingMs: Double
    /// Level above the measured noise floor at which a frame counts as the
    /// start of speech when the true onset is traced back from the VAD's
    /// trigger. `JARVIS_AUDIOD_ONSET_SNR_DB`.
    public var onsetSnrDb: Double

    // MARK: Utterances

    /// Longest utterance kept for STT and the voiceprint; also sizes the
    /// capture rings (plus the pre-roll ceiling). `JARVIS_AUDIOD_MAX_UTTERANCE_S`.
    public var maxUtteranceSeconds: Double
    /// How much of an utterance, from its onset, its voice sample holds. It
    /// is cut from the raw ring as soon as that much has been captured (not
    /// once the turn is decided), so neither the turn's length nor the
    /// recogniser's final pass can outlast the ring first. The backend passes
    /// it from the policy's `audio_frontend`. `JARVIS_AUDIOD_VOICE_SAMPLE_WINDOW_MS`.
    public var voiceSampleWindowMs: Double

    // MARK: Voice activity (Silero)

    /// The adaptive front end's bounds (AdaptiveFrontEnd.swift). The backend
    /// passes them from the policy file's `audio_frontend` section
    /// (`mac_audio_daemon.daemon_env`); these readers' defaults serve a
    /// daemon run on its own (tests, benches).
    ///
    /// A turn STARTS above clamp(idle-room VAD floor + margin, min, max):
    /// `JARVIS_AUDIOD_VAD_MIN_START`, `_VAD_MAX_START`, `_VAD_MARGIN`; it
    /// CONTINUES above max(release_min, start − gap): `_VAD_HYSTERESIS_GAP`,
    /// `_VAD_RELEASE_MIN`.
    public var vadMinStart: Double
    public var vadMaxStart: Double
    public var vadMargin: Double
    public var vadHysteresisGap: Double
    public var vadReleaseMin: Double
    /// The floors' asymmetric tracker: fraction of the gap closed per
    /// observation when rising / falling. `JARVIS_AUDIOD_FLOOR_RISE`, `_FLOOR_FALL`.
    public var floorRise: Double
    public var floorFall: Double
    /// After a turn ends, how long the room is not sampled (its tail is not
    /// the room). `JARVIS_AUDIOD_FLOOR_HANGOVER_MS`.
    public var floorHangoverMs: Double
    /// A window this far above the room's energy floor starts at the minimum
    /// bar (the user at the microphone). `JARVIS_AUDIOD_NEARFIELD_DB`.
    public var nearFieldBreakthroughDb: Double
    /// A turn's opening window, and the SNR over the floor at which it counts
    /// as already speech (a clipped onset). `JARVIS_AUDIOD_BOUNDARY_MS`, `_CLIP_SNR_DB`.
    public var boundaryMs: Double
    public var clipSnrDb: Double
    /// What the room's energy floor may be, dBFS (`NoiseFloorBounds`; the
    /// policy's `audio_frontend.noise_floor`): no room is quieter than
    /// `JARVIS_AUDIOD_NOISE_FLOOR_MIN_DBFS` nor louder than `_MAX_DBFS`; a
    /// reading under `_DIGITAL_SILENCE_DBFS` is not a room; and one turn
    /// moves the floor at most `_MAX_STEP_DB`.
    public var noiseFloorMinDbfs: Double
    public var noiseFloorMaxDbfs: Double
    public var noiseFloorDigitalSilenceDbfs: Double
    public var noiseFloorMaxStepDb: Double

    public var noiseFloorBounds: NoiseFloorBounds {
        NoiseFloorBounds(minDbfs: noiseFloorMinDbfs, maxDbfs: noiseFloorMaxDbfs,
                         digitalSilenceDbfs: noiseFloorDigitalSilenceDbfs, maxStepDbPerTurn: noiseFloorMaxStepDb)
    }

    public var frontEndSettings: FrontEndSettings {
        FrontEndSettings(minStart: vadMinStart, maxStart: vadMaxStart, margin: vadMargin,
                         hysteresisGap: vadHysteresisGap, releaseMin: vadReleaseMin, floorRise: floorRise,
                         floorFall: floorFall, hangoverMs: floorHangoverMs, breakthroughDb: nearFieldBreakthroughDb,
                         boundaryMs: boundaryMs, clipSnrDb: clipSnrDb, noiseFloor: noiseFloorBounds)
    }
    /// Consecutive speech windows before an onset is declared.
    /// `JARVIS_AUDIOD_VAD_ONSET_WINDOWS`.
    public var vadOnsetWindows: Int

    // MARK: End of turn (Smart Turn v3)

    /// Silence after speech before Smart Turn is asked. `JARVIS_AUDIOD_TURN_PROBE_SILENCE_MS`.
    public var turnProbeSilenceMs: Double
    /// Probability of "complete" at which the turn ends. `JARVIS_AUDIOD_TURN_COMPLETE_P`.
    public var turnCompleteProbability: Double
    /// Silence after which the turn ends whatever the model says — the bound
    /// that keeps a model that always says "incomplete" from holding the turn
    /// open forever. `JARVIS_AUDIOD_TURN_MAX_SILENCE_MS`.
    public var turnMaxSilenceMs: Double
    /// An utterance that resumes within the speaker's pause window, with no
    /// reply between, continues the last turn (its text and audio include that
    /// turn's). Off for a session that reads separate lines -- the wake
    /// calibration -- where nothing replies between them and every prompt
    /// said promptly would run on from the one before.
    /// `JARVIS_AUDIOD_TURN_CONTINUATION`.
    public var turnContinuation: Bool
    /// What the speaker's turns teach (`TurnTiming`) is kept for the next boot
    /// (`turn_timing.json`). Off for a session whose turns are not the
    /// speaker's conversation (read-aloud prompts, a probe), so they never
    /// become what live turns are timed by. `JARVIS_AUDIOD_TURN_TIMING_PERSIST`.
    public var turnTimingPersist: Bool
    /// The same bound while the words so far hold the floor (a dangling head,
    /// an open clause: TurnClause.swift) -- never below `turnMaxSilenceMs`.
    /// `JARVIS_AUDIOD_TURN_HELD_MAX_SILENCE_MS`.
    public var turnHeldMaxSilenceMs: Double
    /// Deviations of margin on the speaker's learned within-turn pauses and on
    /// Smart Turn's probabilities at ends the speaker continued (TurnTiming.swift).
    /// Default 4, the repo's Jacobson/Karels margin. `JARVIS_AUDIOD_TURN_K`.
    public var turnK: Double
    /// Observations before a learned turn statistic is used (≥ 2: one has no
    /// spread). `JARVIS_AUDIOD_TURN_MIN_OBSERVATIONS`.
    public var turnMinObservations: Int
    /// `cpu` or `coreml` (ONNX Runtime execution provider). `JARVIS_AUDIOD_SMART_TURN_EP`.
    public var smartTurnExecutionProvider: String

    // MARK: STT (Parakeet EOU)

    /// 160, 320 or 1280 — the streaming chunk the installed Parakeet build was
    /// exported for. `JARVIS_AUDIOD_STT_CHUNK_MS`.
    public var sttChunkMs: Int
    /// Symbols the greedy RNN-T decode may emit per encoder frame — NeMo's
    /// `max_symbols`, 2 in the reference decoder FluidAudio ships.
    /// `JARVIS_AUDIOD_STT_MAX_SYMBOLS`.
    public var sttMaxSymbolsPerFrame: Int
    /// How many of a step's other top-k tokens the recogniser keeps beside
    /// each token it emits, for the turn's recognition evidence (0: none).
    /// `JARVIS_AUDIOD_STT_ALTERNATIVES`.
    public var sttAlternatives: Int
    /// Contextual-biasing weight: log-probability bonus per token of a context
    /// phrase (ContextBias.swift). nil when the operator has not set it: the
    /// latest `bench-bias` calibration for this machine is used, else
    /// `defaultSttBiasWeight`. 0 disables biasing. `JARVIS_AUDIOD_STT_BIAS_WEIGHT`.
    public var sttBiasWeight: Double?
    /// Most context phrases the decoder takes (the backend ranks and bounds
    /// to this; the daemon enforces it). `JARVIS_AUDIOD_STT_BIAS_MAX_PHRASES`.
    public var sttBiasMaxPhrases: Int

    // MARK: Echo

    /// Longest acoustic echo path expected (speaker → room → mic). Sizes the
    /// coherence analysis window. `JARVIS_AUDIOD_ECHO_MAX_DELAY_MS`.
    public var echoMaxDelayMs: Double
    /// AGC on the processed path. Off by default: the onset trace-back and the
    /// VAD read levels, and AGC rewrites them. `JARVIS_AUDIOD_VP_AGC`.
    public var voiceProcessingAGC: Bool
    /// Which channel of a multichannel raw input feeds the voiceprint (one
    /// transducer, never a mix — see CaptureSink). `JARVIS_AUDIOD_RAW_CHANNEL`.
    public var rawChannel: Int
    /// The raw-minus-processed alignment (ms) a feed starts with, until its
    /// first turn is measured. `JARVIS_AUDIOD_TAP_ALIGNMENT_MS`.
    public var tapAlignmentMs: Double
    /// The peak-to-sidelobe ratio a turn's alignment estimate needs to count
    /// (`TapAlignment.swift`): above what audio the two taps do not share
    /// reaches (`TapAlignmentTests.unrelatedAudioStaysUnderThePolicyBar`).
    /// Policy `audio_frontend.tap_alignment_min_psr`.
    public var tapAlignmentMinPsr: Double
    /// The raw feed's bounds, search and restarts (`RawFeed.swift`).
    /// Policy `audio_frontend.raw_feed`.
    public var rawFeed: RawFeedSettings
    /// Restarting both microphone clients, and the wait for raw audio
    /// (`AudioSync.swift`). Policy `audio_frontend.audio_sync`.
    public var audioSync: AudioSyncSettings
    /// The microphone's no-echo cut-off: an echo-explained fraction at or
    /// below it is indistinguishable from no echo at all. The backend sends
    /// the calibrated contamination cut-off (the raw tap's null envelope).
    /// Barge-in is NOT gated on the processed residual reaching it (that
    /// residual, Daniel speaking, sits above it on a real canceller): only an
    /// echo-only distribution wholly below it counts as a canceller that
    /// leaves nothing of Daniel (DoubleTalk.swift). `JARVIS_AUDIOD_AEC_READY_RESIDUAL`.
    public var aecReadyResidual: Double
    /// Live echo-only windows before an unseeded echo-only distribution is
    /// believed, and the batch its spread is first measured over (at least
    /// two: one window has no spread); also the fewest a calibration seed
    /// needs, backend side. `JARVIS_AUDIOD_AEC_MIN_WINDOWS`.
    public var aecMinWindows: Int
    /// Share of a window Daniel must have filled for it to measure the
    /// canceller (or to be compared with what was measured).
    /// `JARVIS_AUDIOD_AEC_MIN_FILL`.
    public var aecMinFill: Double
    /// How many (Jacobson/Karels mean absolute) deviations from the learned
    /// echo-only statistics an onset must lie to count as evidence of the user
    /// (unexplained energy above, coherence below). Default 4: the margin the
    /// repo puts on every Jacobson/Karels estimate (srtt + 4·rttvar — the
    /// pre-roll, the link deadline, the barge-in verdict wait).
    /// `JARVIS_AUDIOD_DOUBLETALK_K`.
    public var doubleTalkK: Double
    /// Welch blocks of the coherence estimator per measurement window (the
    /// echo-only windows and the onset window alike). nil: the calibration
    /// seed's window (so seed and live windows are the same statistic — the
    /// estimator's finite-block bias depends on the block count), else
    /// `defaultDoubleTalkBlocks`. `JARVIS_AUDIOD_DOUBLETALK_BLOCKS`.
    public var doubleTalkBlocks: Int?
    /// The calibration's echo-only processed residual for one input device
    /// (`probe-echo`'s `processed_residual`), sent by the backend: mean, mean
    /// absolute deviation, windows, the window length it was measured over,
    /// and the device — used only when that is the current input and the
    /// window is this daemon's. `JARVIS_AUDIOD_AEC_SEED_MEAN`, `_DEVIATION`,
    /// `_WINDOWS`, `_WINDOW_MS`, `_DEVICE`.
    public var aecSeedMean: Double?
    public var aecSeedDeviation: Double?
    public var aecSeedWindows: Int?
    public var aecSeedWindowMs: Double?
    public var aecSeedDevice: String?
    /// How much the voice-processing unit ducks other apps' audio:
    /// `min` | `mid` | `max`. `JARVIS_AUDIOD_DUCKING`.
    public var otherAudioDucking: String

    // MARK: Barge-in (shared with backend/core/barge_in_policy.py)

    /// `JARVIS_BARGE_IN_ENABLED` — the same master switch the page and the
    /// host detector use.
    public var bargeInEnabled: Bool
    /// `JARVIS_BARGEIN_COOLDOWN_MS` — shared with barge_in_controller.
    public var bargeInCooldownMs: Double
    /// Whether a barge-in's onset audio is sent for the backend's fast speaker
    /// match (which decides whether the user's speech becomes a new turn;
    /// Daniel is stopped either way). `JARVIS_AUDIOD_BARGE_IN_SPEAKER_CHECK`.
    public var bargeInSpeakerCheck: Bool
    /// Send each turn's processed (echo-cancelled) audio before its turn_end,
    /// for the backend's second hearing of an unsure turn, whatever the
    /// barge-in shadow wants. `JARVIS_AUDIOD_PROCESSED_TURN_AUDIO`.
    public var processedTurnAudio: Bool
    /// How long an unconfirmed barge-in (no echo-only distribution to decide
    /// on) waits for the backend's speaker match before a late "stop" is
    /// refused. The same name and bound as the backend's verdict wait.
    /// `JARVIS_AUDIOD_BARGE_IN_VERDICT_CAP_MS`.
    public var bargeInVerdictCapMs: Double
    /// Whether an onset whose LAST instants are louder than any echo-only
    /// instant pauses Daniel at once, reversibly, before the slower evidence
    /// is in (DoubleTalk.swift, "THE EDGE"). `JARVIS_AUDIOD_EDGE_PAUSE_ENABLED`.
    public var edgePauseEnabled: Bool
    /// The length of that instant: the micro-window whose level is compared
    /// with the echo-only micro-windows'. Short, so the start of speech is
    /// not averaged away with what preceded it as it is in the measurement
    /// window. `JARVIS_AUDIOD_EDGE_WINDOW_MS`.
    public var edgeWindowMs: Double

    // MARK: Playback cushion (Mouth: renders that reach the player late)

    /// How many recent utterances' measured gaps the playback cushion is
    /// learned from (`JARVIS_AUDIOD_PLAYBACK_CUSHION_UTTERANCES`): the
    /// largest of them is scheduled ahead, and a clean run lets it go.
    public var playbackCushionUtterances: Int
    /// The most the cushion may delay speech
    /// (`JARVIS_AUDIOD_PLAYBACK_CUSHION_MAX_MS`): beyond it, waiting would be
    /// worse than the gap it prevents.
    public var playbackCushionMaxMs: Double
    /// How long Daniel's voice takes to reach silence when he is stopped
    /// (`JARVIS_AUDIOD_STOP_FADE_MS`): a fade, not a cut, so a stop is not
    /// heard as a pop. 0 cuts, as the daemon always did.
    public var stopFadeMs: Double
    /// How much of that fade's end may be given up to land on a zero crossing
    /// of the voice itself (`JARVIS_AUDIOD_STOP_FADE_SNAP_MS`; unset: a third
    /// of the fade).
    public var stopFadeSnapMs: Double
    /// How long his voice takes to reach silence when he is PAUSED for an
    /// onset (`JARVIS_AUDIOD_PAUSE_FADE_MS`; unset: the stop fade), and how
    /// much of its end may be given up to land on a zero crossing
    /// (`JARVIS_AUDIOD_PAUSE_FADE_SNAP_MS`; unset: a third of it). 0 pauses
    /// the player, as a cut.
    public var pauseFadeMs: Double
    public var pauseFadeSnapMs: Double
    /// How long his voice takes to come back when he goes on after a pause
    /// (`JARVIS_AUDIOD_RESUME_FADE_MS`; unset: the pause fade).
    public var resumeFadeMs: Double

    // MARK: Voice (shared with backend/core/voice_persona.py)

    /// Voice name. `JARVIS_AUDIOD_VOICE_NAME`; the backend sends its persona's.
    public var voiceName: String
    /// BCP-47 language of that voice. `JARVIS_AUDIOD_VOICE_LANGUAGE`.
    public var voiceLanguage: String
    /// When a rendered line is over (RenderCompletion.swift). The backend
    /// passes these from the policy file's `audio_speech` section
    /// (`mac_audio_daemon.speech_env`): `JARVIS_AUDIOD_TTS_POST_FINISH_QUIESCE_MS`,
    /// `_TTS_WATCHDOG_MIN_S`, `_TTS_WATCHDOG_MIN_CHARS_PER_S`, `_TTS_WATCHDOG_STARTUP_GRACE_S`.
    public var renderCompletion: RenderCompletionPolicy

    // MARK: Process

    /// How long the daemon may take to stop in order once the JARVIS that
    /// started it has died, before it is simply ended (ParentTether.swift).
    /// `JARVIS_AUDIOD_PARENT_EXIT_DEADLINE_MS`.
    public var parentExitDeadlineMs: Double

    // MARK: Channel

    /// Events held while no backend is attached. `JARVIS_AUDIOD_OUTBOX_MAX_EVENTS`.
    public var outboxMaxEvents: Int
    /// Bytes of audio held while no backend is attached. `JARVIS_AUDIOD_OUTBOX_MAX_BYTES`.
    public var outboxMaxBytes: Int
    /// Heartbeat period. `JARVIS_AUDIOD_HEARTBEAT_MS`.
    public var heartbeatMs: Double
    /// Missed heartbeats before the controller is presumed gone.
    /// `JARVIS_AUDIOD_HEARTBEAT_MISSES`.
    public var heartbeatMisses: Int
    /// Spoken text older than this when it reaches the front of the queue is
    /// dropped: stale speech is worse than silence. `JARVIS_AUDIOD_SPEECH_MAX_AGE_MS`.
    public var speechMaxAgeMs: Double
    /// The "heard" cue (CueTone.swift): one short pulse, asked for by the
    /// backend the moment a spoken turn is accepted. Its pitch, length and
    /// level (dB below full scale), and how late it may still be played --
    /// a cue that could not start at once says nothing.
    /// `JARVIS_AUDIOD_CUE_HZ` / `_CUE_MS` / `_CUE_LEVEL_DB` / `_CUE_MAX_AGE_MS`.
    public var cueFrequencyHz: Double
    public var cueMs: Double
    public var cueLevelDb: Double
    public var cueMaxAgeMs: Double

    // MARK: Engine recovery

    /// Restart backoff after the engine stops (sleep, device lost).
    /// `JARVIS_AUDIOD_RESTART_BASE_MS` / `JARVIS_AUDIOD_RESTART_CAP_MS`.
    public var restartBaseMs: Double
    public var restartCapMs: Double

    /// What was invalid, for the boot log. Never empty-by-accident: every
    /// rejected value is named here.
    public var rejected: [String] = []

    // MARK: - Loading

    /// The configuration from an environment, with optional backend overrides
    /// (same names) applied to the tunables.
    public static func load(environment env: [String: String] = ProcessInfo.processInfo.environment,
                            overrides: [String: String] = [:]) -> AudioDaemonConfig {
        var reader = Reader(env: env, overrides: overrides)
        // The folders the backend decided (backend/audio/mac_audio_daemon.py
        // tells a daemon it starts; StateFolders reads the published record
        // otherwise): <data>/audiod and <data>/models/audiod, as the backend.
        let jarvis = StateFolders.folder(.data, environment: env).url

        // How a stopped voice ends is one setting on every path: the daemon's
        // own name, else the one the backend's playback ring reads
        // (`backend/audio/dsp_core.py`), else 15 ms.
        let sharedStopFade = reader.double("JARVIS_AUDIO_STOP_FADE_MS", 15, { $0 >= 0 })
        let stopFade = reader.double("JARVIS_AUDIOD_STOP_FADE_MS", sharedStopFade, { $0 >= 0 })
        // A pause and a resume are the same envelope: each falls back to the
        // one before it, so one setting moves all three.
        let pauseFade = reader.double("JARVIS_AUDIOD_PAUSE_FADE_MS", stopFade, { $0 >= 0 })

        let cfg = AudioDaemonConfig(
            runtimeDirectory: reader.path("JARVIS_AUDIOD_RUNTIME_DIR",
                                          jarvis.appendingPathComponent("audiod", isDirectory: true)),
            modelsDirectory: reader.path("JARVIS_AUDIOD_MODELS_DIR",
                                         jarvis.appendingPathComponent("models/audiod", isDirectory: true)),
            preRollFloorMs: reader.double("JARVIS_AUDIOD_PREROLL_FLOOR_MS", 500, { $0 >= 0 }),
            preRollCeilingMs: reader.double("JARVIS_AUDIOD_PREROLL_MAX_MS", 3000, { $0 > 0 }),
            onsetSnrDb: reader.double("JARVIS_AUDIOD_ONSET_SNR_DB", 6, { $0 > 0 }),
            maxUtteranceSeconds: reader.double("JARVIS_AUDIOD_MAX_UTTERANCE_S", 20, { $0 >= 1 }),
            voiceSampleWindowMs: reader.double("JARVIS_AUDIOD_VOICE_SAMPLE_WINDOW_MS", 3000, { $0 > 0 }),
            vadMinStart: reader.double("JARVIS_AUDIOD_VAD_MIN_START", 0.5, { $0 > 0 && $0 < 1 }),
            vadMaxStart: reader.double("JARVIS_AUDIOD_VAD_MAX_START", 0.85, { $0 > 0 && $0 < 1 }),
            vadMargin: reader.double("JARVIS_AUDIOD_VAD_MARGIN", 0.2, { $0 >= 0 && $0 < 1 }),
            vadHysteresisGap: reader.double("JARVIS_AUDIOD_VAD_HYSTERESIS_GAP", 0.15, { $0 >= 0 && $0 < 1 }),
            vadReleaseMin: reader.double("JARVIS_AUDIOD_VAD_RELEASE_MIN", 0.3, { $0 > 0 && $0 < 1 }),
            floorRise: reader.double("JARVIS_AUDIOD_FLOOR_RISE", 0.02, { $0 > 0 && $0 <= 1 }),
            floorFall: reader.double("JARVIS_AUDIOD_FLOOR_FALL", 0.3, { $0 > 0 && $0 <= 1 }),
            floorHangoverMs: reader.double("JARVIS_AUDIOD_FLOOR_HANGOVER_MS", 1500, { $0 >= 0 }),
            nearFieldBreakthroughDb: reader.double("JARVIS_AUDIOD_NEARFIELD_DB", 20, { $0 > 0 }),
            boundaryMs: reader.double("JARVIS_AUDIOD_BOUNDARY_MS", 30, { $0 > 0 }),
            clipSnrDb: reader.double("JARVIS_AUDIOD_CLIP_SNR_DB", 12, { $0 > 0 }),
            noiseFloorMinDbfs: reader.double("JARVIS_AUDIOD_NOISE_FLOOR_MIN_DBFS", -130, { $0 < 0 }),
            noiseFloorMaxDbfs: reader.double("JARVIS_AUDIOD_NOISE_FLOOR_MAX_DBFS", -40, { $0 <= 0 }),
            noiseFloorDigitalSilenceDbfs: reader.double("JARVIS_AUDIOD_NOISE_FLOOR_DIGITAL_SILENCE_DBFS", -140, { $0 < 0 }),
            noiseFloorMaxStepDb: reader.double("JARVIS_AUDIOD_NOISE_FLOOR_MAX_STEP_DB", 6, { $0 >= 0 }),
            vadOnsetWindows: reader.int("JARVIS_AUDIOD_VAD_ONSET_WINDOWS", 1, { $0 >= 1 }),
            turnProbeSilenceMs: reader.double("JARVIS_AUDIOD_TURN_PROBE_SILENCE_MS", 200, { $0 >= 0 }),
            turnCompleteProbability: reader.double("JARVIS_AUDIOD_TURN_COMPLETE_P", 0.5, { $0 > 0 && $0 < 1 }),
            turnMaxSilenceMs: reader.double("JARVIS_AUDIOD_TURN_MAX_SILENCE_MS", 2000, { $0 > 0 }),
            turnContinuation: reader.flag("JARVIS_AUDIOD_TURN_CONTINUATION", true),
            turnTimingPersist: reader.flag("JARVIS_AUDIOD_TURN_TIMING_PERSIST", true),
            turnHeldMaxSilenceMs: reader.double("JARVIS_AUDIOD_TURN_HELD_MAX_SILENCE_MS", 4000, { $0 > 0 }),
            turnK: reader.double("JARVIS_AUDIOD_TURN_K", 4, { $0 > 0 }),
            turnMinObservations: reader.int("JARVIS_AUDIOD_TURN_MIN_OBSERVATIONS", 4, { $0 >= 2 }),
            smartTurnExecutionProvider: reader.choice("JARVIS_AUDIOD_SMART_TURN_EP", "cpu", ["cpu", "coreml"]),
            sttChunkMs: reader.int("JARVIS_AUDIOD_STT_CHUNK_MS", 160, { [160, 320, 1280].contains($0) }),
            sttMaxSymbolsPerFrame: reader.int("JARVIS_AUDIOD_STT_MAX_SYMBOLS", 2, { $0 >= 1 }),
            sttAlternatives: reader.int("JARVIS_AUDIOD_STT_ALTERNATIVES", 3, { $0 >= 0 }),
            sttBiasWeight: reader.optionalDouble("JARVIS_AUDIOD_STT_BIAS_WEIGHT", { $0 >= 0 }),
            sttBiasMaxPhrases: reader.int("JARVIS_AUDIOD_STT_BIAS_MAX_PHRASES", 256, { $0 >= 0 }),
            echoMaxDelayMs: reader.double("JARVIS_AUDIOD_ECHO_MAX_DELAY_MS", 120, { $0 > 0 }),
            voiceProcessingAGC: reader.flag("JARVIS_AUDIOD_VP_AGC", false),
            rawChannel: reader.int("JARVIS_AUDIOD_RAW_CHANNEL", 0, { $0 >= 0 }),
            tapAlignmentMs: reader.double("JARVIS_AUDIOD_TAP_ALIGNMENT_MS", 0, { abs($0) < 1000 }),
            tapAlignmentMinPsr: reader.double("JARVIS_AUDIOD_TAP_ALIGNMENT_MIN_PSR", 20, { $0 > 0 }),
            rawFeed: reader.rawFeed(),
            audioSync: reader.audioSync(),
            aecReadyResidual: reader.double("JARVIS_AUDIOD_AEC_READY_RESIDUAL", 0.1, { $0 > 0 && $0 <= 1 }),
            aecMinWindows: reader.int("JARVIS_AUDIOD_AEC_MIN_WINDOWS", 4, { $0 >= 2 }),
            aecMinFill: reader.double("JARVIS_AUDIOD_AEC_MIN_FILL", 0.8, { $0 > 0 && $0 <= 1 }),
            doubleTalkK: reader.double("JARVIS_AUDIOD_DOUBLETALK_K", 4, { $0 > 0 }),
            doubleTalkBlocks: reader.optionalInt("JARVIS_AUDIOD_DOUBLETALK_BLOCKS", { $0 >= 2 }),
            aecSeedMean: reader.optionalDouble("JARVIS_AUDIOD_AEC_SEED_MEAN", { $0 >= 0 && $0 <= 1 }),
            aecSeedDeviation: reader.optionalDouble("JARVIS_AUDIOD_AEC_SEED_DEVIATION", { $0 >= 0 && $0 <= 1 }),
            aecSeedWindows: reader.optionalInt("JARVIS_AUDIOD_AEC_SEED_WINDOWS", { $0 >= 1 }),
            aecSeedWindowMs: reader.optionalDouble("JARVIS_AUDIOD_AEC_SEED_WINDOW_MS", { $0 > 0 }),
            aecSeedDevice: reader.optionalString("JARVIS_AUDIOD_AEC_SEED_DEVICE"),
            otherAudioDucking: reader.choice("JARVIS_AUDIOD_DUCKING", "min", ["min", "mid", "max"]),
            bargeInEnabled: reader.flag("JARVIS_BARGE_IN_ENABLED", true),
            bargeInCooldownMs: reader.double("JARVIS_BARGEIN_COOLDOWN_MS", 500, { $0 >= 0 }),
            bargeInSpeakerCheck: reader.flag("JARVIS_AUDIOD_BARGE_IN_SPEAKER_CHECK", true),
            processedTurnAudio: reader.flag("JARVIS_AUDIOD_PROCESSED_TURN_AUDIO", false),
            bargeInVerdictCapMs: reader.double("JARVIS_AUDIOD_BARGE_IN_VERDICT_CAP_MS", 2000, { $0 > 0 }),
            edgePauseEnabled: reader.flag("JARVIS_AUDIOD_EDGE_PAUSE_ENABLED", true),
            edgeWindowMs: reader.double("JARVIS_AUDIOD_EDGE_WINDOW_MS", 200, { $0 > 0 }),
            playbackCushionUtterances: Int(reader.double("JARVIS_AUDIOD_PLAYBACK_CUSHION_UTTERANCES", 8, { $0 >= 1 })),
            playbackCushionMaxMs: reader.double("JARVIS_AUDIOD_PLAYBACK_CUSHION_MAX_MS", 1000, { $0 >= 0 }),
            stopFadeMs: stopFade,
            stopFadeSnapMs: reader.double("JARVIS_AUDIOD_STOP_FADE_SNAP_MS", stopFade / 3, { $0 >= 0 }),
            pauseFadeMs: pauseFade,
            pauseFadeSnapMs: reader.double("JARVIS_AUDIOD_PAUSE_FADE_SNAP_MS", pauseFade / 3, { $0 >= 0 }),
            resumeFadeMs: reader.double("JARVIS_AUDIOD_RESUME_FADE_MS", pauseFade, { $0 >= 0 }),
            voiceName: reader.string("JARVIS_AUDIOD_VOICE_NAME", "Daniel"),
            voiceLanguage: reader.string("JARVIS_AUDIOD_VOICE_LANGUAGE", "en-GB"),
            renderCompletion: renderCompletion(&reader),
            parentExitDeadlineMs: reader.double("JARVIS_AUDIOD_PARENT_EXIT_DEADLINE_MS", 25, { $0 >= 0 }),
            outboxMaxEvents: reader.int("JARVIS_AUDIOD_OUTBOX_MAX_EVENTS", 256, { $0 >= 8 }),
            outboxMaxBytes: reader.int("JARVIS_AUDIOD_OUTBOX_MAX_BYTES", 16 << 20, { $0 >= 1 << 16 }),
            heartbeatMs: reader.double("JARVIS_AUDIOD_HEARTBEAT_MS", 1000, { $0 >= 50 }),
            heartbeatMisses: reader.int("JARVIS_AUDIOD_HEARTBEAT_MISSES", 3, { $0 >= 1 }),
            speechMaxAgeMs: reader.double("JARVIS_AUDIOD_SPEECH_MAX_AGE_MS", 15000, { $0 > 0 }),
            cueFrequencyHz: reader.double("JARVIS_AUDIOD_CUE_HZ", 880, { $0 >= 100 && $0 <= 8000 }),
            cueMs: reader.double("JARVIS_AUDIOD_CUE_MS", 50, { $0 >= 10 && $0 <= 500 }),
            cueLevelDb: reader.double("JARVIS_AUDIOD_CUE_LEVEL_DB", -26, { $0 <= 0 && $0 >= -80 }),
            cueMaxAgeMs: reader.double("JARVIS_AUDIOD_CUE_MAX_AGE_MS", 300, { $0 > 0 }),
            restartBaseMs: reader.double("JARVIS_AUDIOD_RESTART_BASE_MS", 250, { $0 > 0 }),
            restartCapMs: reader.double("JARVIS_AUDIOD_RESTART_CAP_MS", 10000, { $0 > 0 }),
            rejected: []
        )
        return settled(cfg, &reader)
    }

    /// When a rendered line is over: each bound its own setting, the
    /// standard policy's where none is given.
    private static func renderCompletion(_ reader: inout Reader) -> RenderCompletionPolicy {
        let line = RenderCompletionPolicy.standard
        return RenderCompletionPolicy(
            postFinishQuiesceSeconds: reader.double("JARVIS_AUDIOD_TTS_POST_FINISH_QUIESCE_MS",
                                                    line.postFinishQuiesceSeconds * 1000, { $0 >= 0 }) / 1000,
            watchdogMinSeconds: reader.double("JARVIS_AUDIOD_TTS_WATCHDOG_MIN_S", line.watchdogMinSeconds, { $0 > 0 }),
            watchdogMinCharactersPerSecond: reader.double("JARVIS_AUDIOD_TTS_WATCHDOG_MIN_CHARS_PER_S",
                                                          line.watchdogMinCharactersPerSecond, { $0 > 0 }),
            watchdogStartupGraceSeconds: reader.double("JARVIS_AUDIOD_TTS_WATCHDOG_STARTUP_GRACE_S",
                                                       line.watchdogStartupGraceSeconds, { $0 >= 0 }))
    }

    /// The noise floor's bounds, made a range: the minimum is the operator's
    /// stated floor, so the ceiling and the silence line give way to it; a
    /// step of nothing would freeze the floor where it first stood.
    private static func settleNoiseFloor(_ out: inout AudioDaemonConfig, _ reader: inout Reader) {
        if out.noiseFloorMaxDbfs < out.noiseFloorMinDbfs {
            reader.rejected.append("JARVIS_AUDIOD_NOISE_FLOOR_MAX_DBFS < JARVIS_AUDIOD_NOISE_FLOOR_MIN_DBFS (raised to the minimum)")
            out.noiseFloorMaxDbfs = out.noiseFloorMinDbfs
        }
        if out.noiseFloorDigitalSilenceDbfs > out.noiseFloorMinDbfs {
            reader.rejected.append("JARVIS_AUDIOD_NOISE_FLOOR_DIGITAL_SILENCE_DBFS > JARVIS_AUDIOD_NOISE_FLOOR_MIN_DBFS (lowered to the minimum)")
            out.noiseFloorDigitalSilenceDbfs = out.noiseFloorMinDbfs
        }
        if out.noiseFloorMaxStepDb <= 0 {
            reader.rejected.append("JARVIS_AUDIOD_NOISE_FLOOR_MAX_STEP_DB=0 (a floor that cannot move; the range is used)")
            out.noiseFloorMaxStepDb = max(Double.ulpOfOne, out.noiseFloorMaxDbfs - out.noiseFloorMinDbfs)
        }
    }

    /// The settings with the operator's contradictions settled, and each one
    /// named in `rejected`.
    private static func settled(_ cfg: AudioDaemonConfig, _ reader: inout Reader) -> AudioDaemonConfig {
        var out = cfg
        // A ceiling below the floor is an operator contradiction; the floor is
        // the operator's stated minimum, so it wins and the conflict is named.
        if out.preRollCeilingMs < out.preRollFloorMs {
            reader.rejected.append("JARVIS_AUDIOD_PREROLL_MAX_MS < JARVIS_AUDIOD_PREROLL_FLOOR_MS (raised to the floor)")
            out.preRollCeilingMs = out.preRollFloorMs
        }
        if out.restartCapMs < out.restartBaseMs { out.restartCapMs = out.restartBaseMs }
        // The start bar's ceiling below its floor, or a release bar a turn
        // could not fall under while still above the start bar: the floor
        // stands, the conflict is named, and the release bar is put strictly
        // below the lowest start bar (a turn must be able to continue under it).
        if out.vadMaxStart < out.vadMinStart {
            reader.rejected.append("JARVIS_AUDIOD_VAD_MAX_START < JARVIS_AUDIOD_VAD_MIN_START (raised to the minimum)")
            out.vadMaxStart = out.vadMinStart
        }
        if out.vadReleaseMin >= out.vadMinStart {
            reader.rejected.append("JARVIS_AUDIOD_VAD_RELEASE_MIN >= JARVIS_AUDIOD_VAD_MIN_START (put below it)")
            out.vadReleaseMin = max(Double.ulpOfOne, out.vadMinStart - max(out.vadHysteresisGap, Double.ulpOfOne))
        }
        settleNoiseFloor(&out, &reader)
        out.rejected = reader.rejected
        return out
    }

    /// A copy with backend overrides applied (runtime paths are kept).
    public func applying(overrides: [String: String],
                         environment env: [String: String] = ProcessInfo.processInfo.environment) -> AudioDaemonConfig {
        var next = AudioDaemonConfig.load(environment: env, overrides: overrides)
        next.runtimeDirectory = runtimeDirectory
        next.modelsDirectory = modelsDirectory
        return next
    }

    /// The biasing weight when neither the operator nor a calibration set one:
    /// the per-token bonus FluidAudio measured for greedy shallow fusion on an
    /// RNN-T of this family (NemotronVocabularyBias.defaultBoost, issue #841:
    /// recall rose to 4.5 and fell with over-boost artefacts at 6.0).
    public static let defaultSttBiasWeight = 4.5

    /// Measurement window, in coherence blocks, when neither the operator nor
    /// a calibration seed sets one: three half-overlapping blocks (two block
    /// lengths) — the window the canceller's residual has always been
    /// measured over on live playback.
    public static let defaultDoubleTalkBlocks = 3

    /// Socket path inside the runtime directory.
    public var socketURL: URL { runtimeDirectory.appendingPathComponent("audiod.sock") }
    /// Channel key (hex, 0600) inside the runtime directory.
    public var keyURL: URL { runtimeDirectory.appendingPathComponent("channel.key") }

    // MARK: - Reader

    private struct Reader {
        let env: [String: String]
        let overrides: [String: String]
        var rejected: [String] = []

        init(env: [String: String], overrides: [String: String]) {
            self.env = env
            self.overrides = overrides
        }

        private func raw(_ name: String, boot: Bool = false) -> String? {
            if !boot, let v = overrides[name]?.trimmingCharacters(in: .whitespaces), !v.isEmpty { return v }
            if let v = env[name]?.trimmingCharacters(in: .whitespaces), !v.isEmpty { return v }
            return nil
        }

        mutating func double(_ name: String, _ def: Double, _ valid: (Double) -> Bool) -> Double {
            guard let r = raw(name) else { return def }
            if let v = Double(r), v.isFinite, valid(v) { return v }
            rejected.append("\(name)=\(r)"); return def
        }

        mutating func optionalDouble(_ name: String, _ valid: (Double) -> Bool) -> Double? {
            guard let r = raw(name) else { return nil }
            if let v = Double(r), v.isFinite, valid(v) { return v }
            rejected.append("\(name)=\(r)"); return nil
        }

        mutating func optionalInt(_ name: String, _ valid: (Int) -> Bool) -> Int? {
            guard let r = raw(name) else { return nil }
            if let v = Int(r), valid(v) { return v }
            rejected.append("\(name)=\(r)"); return nil
        }

        func optionalString(_ name: String) -> String? { raw(name) }

        mutating func int(_ name: String, _ def: Int, _ valid: (Int) -> Bool) -> Int {
            guard let r = raw(name) else { return def }
            if let v = Int(r), valid(v) { return v }
            rejected.append("\(name)=\(r)"); return def
        }

        mutating func flag(_ name: String, _ def: Bool) -> Bool {
            guard let r = raw(name)?.lowercased() else { return def }
            if ["1", "true", "yes", "on"].contains(r) { return true }
            if ["0", "false", "no", "off"].contains(r) { return false }
            rejected.append("\(name)=\(r)"); return def
        }

        mutating func choice(_ name: String, _ def: String, _ allowed: [String]) -> String {
            guard let r = raw(name)?.lowercased() else { return def }
            if allowed.contains(r) { return r }
            rejected.append("\(name)=\(r)"); return def
        }

        func string(_ name: String, _ def: String) -> String { raw(name) ?? def }

        /// `audio_frontend.raw_feed`: every bound above zero.
        mutating func rawFeed() -> RawFeedSettings {
            var s = RawFeedSettings()
            for (name, key) in RawFeedSettings.numbers {
                s[keyPath: key] = double("JARVIS_AUDIOD_RAW_FEED_\(name)", s[keyPath: key], { $0 > 0 })
            }
            for name in s.transportMaxMs.keys.sorted() {
                s.transportMaxMs[name] = double("JARVIS_AUDIOD_RAW_FEED_MAX_\(name.uppercased())_MS", s.transportMaxMs[name]!, { $0 > 0 })
            }
            return s
        }

        /// `audio_frontend.audio_sync`: every number above zero.
        mutating func audioSync() -> AudioSyncSettings {
            var s = AudioSyncSettings()
            for (name, key) in AudioSyncSettings.numbers {
                s[keyPath: key] = double("JARVIS_AUDIOD_SYNC_\(name)", s[keyPath: key], { $0 > 0 })
            }
            return s
        }

        func path(_ name: String, _ def: URL) -> URL {
            guard let r = raw(name, boot: true) else { return def }
            return URL(fileURLWithPath: (r as NSString).expandingTildeInPath, isDirectory: true)
        }
    }
}
