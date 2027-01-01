# jarvis-audiod channel protocol (`jarvis-audiod/1`)

The Mac audio daemon (`JARVIS-Apple/JARVISKit/Sources/jarvis-audiod`, engine in
`JARVISAudio`) and the backend (`backend/audio/mac_audio_link.py`) talk over one
local channel. The Swift framing is `JARVISLink/Wire.swift`; both sides are
tested against the same vectors (`ChannelTests.sharedVector`,
`tests/audio/test_mac_audio_link.py::test_shared_vector_matches_the_swift_side`).

## Transport

- Unix-domain stream socket `$JARVIS_AUDIOD_RUNTIME_DIR/audiod.sock`
  (default `~/.jarvis/audiod/audiod.sock`). The directory is 0700, the socket 0600.
- The **daemon listens**; the backend connects. The daemon owns the hardware and
  outlives backends. A refused connection means no daemon is serving, which is
  the trigger `audio_daemon_reflex.ensure_audio_daemon` already uses to spawn one.
- The daemon accepts only peers with its own uid (`getpeereid`).
- The channel never leaves the Mac. When the backend runs on the WSL2 Engine,
  only the Mac Body's backend connects here. Text crosses the Body/Engine link;
  audio never does.

## Frame

```
u32  length of the rest (big-endian)
u8   version = 1
u8   flags   0 = handshake (plaintext), 1 = authenticated
u64  seq     0 on handshake frames; 1, 2, 3… per direction after
32B  mac     HMAC-SHA256(direction key, flags ‖ seq ‖ u32 json_len ‖ json ‖ binary); zeros on handshake frames
u32  json_len
json UTF-8 object with a "type"
...  binary payload (PCM float32 little-endian), may be empty
```

A frame whose MAC fails, whose sequence number is not the next one, or that is
plaintext after the handshake closes the connection. Frames cannot be injected,
replayed, reordered or reflected.

## Authentication

The channel key is 32 random bytes, stored as hex in
`$JARVIS_AUDIOD_RUNTIME_DIR/channel.key` (0600). The daemon creates it once with
`O_EXCL`. It is parsed by `DeviceAuth.decodeHexSecret`.

```
backend → hello      {proto: "jarvis-audiod/1", client_nonce: hex32}
daemon  → challenge  {proto, server_nonce: hex32}
backend → auth       {proof: hex(HMAC(K, "jarvis-audiod/1|client|" ‖ cn ‖ "|" ‖ sn))}
daemon  → authenticated {server_proof: HMAC(K, "...|server|" ‖ cn ‖ "|" ‖ sn)}   (seq 1, MAC'd)
     or → busy {reason}                                                           (seq 1, MAC'd)
```

The direction keys are `c2s = HMAC(K, "jarvis-audiod/1|c2s|" ‖ cn ‖ "|" ‖ sn)`
and likewise `s2c`. Both sides prove that they hold K. A handshake that has not
finished within `heartbeat × misses` is dropped.

**One controller.** A second authenticated backend gets `busy` while the first
one is alive. A backend is alive while it has sent a frame (it pings every
`JARVIS_AUDIOD_HEARTBEAT_MS`) within `JARVIS_AUDIOD_HEARTBEAT_MS × JARVIS_AUDIOD_HEARTBEAT_MISSES`.
Once that window has passed, a newcomer supersedes the silent controller, which
is told `superseded`.

## Backend → daemon

| type | fields | effect |
|---|---|---|
| `configure` | `config: {ENV_NAME: value}` | Tunables under their environment names (`JARVIS_AUDIOD_*`, `JARVIS_BARGE_IN_ENABLED`, `JARVIS_BARGEIN_COOLDOWN_MS`, the persona's voice). Sent first after the handshake. Boot paths are ignored. |
| `speak` | `request_id, text` | Daniel says it after anything already queued. A sentence that waits longer than `JARVIS_AUDIOD_SPEECH_MAX_AGE_MS` is dropped. |
| `stop` | `request_id?`, `reason` | Stops now (the current utterance, or only that request's) and clears the queue. |
| `barge_in_verdict` | `barge_id, decision: stop\|resume, speaker?: owner\|other\|unknown` | The speaker match's answer to a HELD onset (`barge_in_candidate` with `stop: "pending"`). `stop`: Daniel stops now (`barge_in`, `decided_by: "speaker_match"`) and the held onset becomes an utterance whose id is the `barge_id`. `resume`: it is dropped. `speaker` says what the match heard (absent: `unknown`); only `other` lets the windows of that onset teach the echo path. A `stop` older than `JARVIS_AUDIOD_BARGE_IN_VERDICT_CAP_MS` is refused (`error` `stale_barge_in_verdict`); an unknown id is `error` `unknown_barge_in`. See *Double-talk*. |
| `asr_context` | `phrases: [string], digest` | The phrases the recogniser is biased toward, ranked and bounded by `backend/voice/asr_context.py` (normalised lower-case words). Replaces the last list; applies from the next utterance's onset. See *Contextual biasing*. |
| `ping` | `t` | Liveness. The daemon replies `pong`. |
| `status` | | Asks for a `status`. |
| `shutdown` | `reason` | The daemon stops cleanly (the supervisor's stop). |

## Daemon → backend

| type | fields (+ binary) | meaning |
|---|---|---|
| `status` | `aec{armed, residual, windows, ready_at, suppressed_onsets, withheld_windows, mode: cold\|converged\|doubletalk\|inseparable, basis: none\|seeded\|learned, deviation, user_below, k, min_windows, min_fill, window_ms, window_basis: configured\|seed\|default, seed_device, seed_applied, seed_reason, user_onsets, echo_onsets, unknown_onsets, last_decision{…}, echo_path{residual_db, residual_above_db, gain_db, raw_residual_db, raw_residual_above_db, raw_gain_db, raw_fraction}}` (see *Double-talk*), `tap_alignment_ms`, `raw_feed{state: ok\|restarting\|waiting\|degraded, lag_ms, measured, baseline_ms}`, `state: starting\|listening\|degraded\|stopping`, `degraded?`, `mode`, `pid`, `voice{name, language, using, quality, installed[], install_help?, missing?}`, `models`, `graph{processed_rate, raw_rate, input_device, output_device, max_frames_per_callback}`, `preroll{preroll_ms, structural_ms, inference_ms, srtt_ms, rttvar_ms, observations}`, `turn_timing{pauses, pause_mean_ms, pause_dev_ms, pause_bound_ms, went_on, went_on_p_mean, went_on_p_dev, finished, finished_p_mean, finished_p_dev, early_end_bar?, continuations, k}`, `warm_ms`, `asr_context{max_phrases, received, digest, weight_basis: configured\|calibrated\|default, active, phrases?, weight_per_token?, per_letter?, unsupported?}`, `rejected_config?` | Sent on attach and on every change. |
| `heartbeat` | `t` | Every `JARVIS_AUDIOD_HEARTBEAT_MS`. |
| `speech_started` / `speech_finished` | `request_id`; `speech_finished` adds `playback_gaps, playback_gap_ms, played_ms, cushion_ms, playback_gap_queued_ms, playback_gap_render_ms, playback_queue_wait_max_ms` | The first frame of the request was scheduled; its last frame has left the speaker. A gap is silence where speech was due. Of it, `playback_gap_queued_ms` is what the buffers spent waiting to be scheduled after they were rendered, and `playback_gap_render_ms` what the synthesizer was late for. `playback_queue_wait_max_ms` is the longest wait of any buffer. |
| `speech_dropped` | `request_id, reason: stale\|voice_not_installed\|audio_unavailable\|backend_detached, help?` | The request was never spoken. |
| `speech_stopped` | `request_id, heard_char_range: [0, n], heard_text, word_index, complete_word_index, total_chars, stop_latency_ms, output_latency_ms, dropped_queued[]` | Answer to `stop`. |
| `speech_start` | `utterance_id, during_playback, preroll_ms, onset_delay_ms, doubletalk?{…}, continues?` | The user started speaking (VAD on the processed tap). `doubletalk` is the onset's decision when Daniel was audible (`action: stop\|listen\|verified`). `continues`: this utterance resumes that turn (see *End of turn*). |
| `doubletalk` | `verdict: user\|echo\|unknown, reason, action: stop\|listen\|verify\|hold\|ignore, fraction, user_below, residual_db, residual_above_db, raw_residual_db, raw_residual_above_db, fill, mean, deviation, basis` | An onset during playback was decided. Sent when a run of consecutive speech windows starts and when its verdict changes (not once per hop). Not precious. |
| `transcript_partial` | `utterance_id, text` | Streaming STT. |
| `turn_end` | `utterance_id, text, speech_ms, reason: model\|model_after_pause\|max_silence\|max_length, turn_probability, turn_timing, overlapped_playback, continues` | The turn is over; `text` is final. `turn_timing`: what the daemon has learned of this speaker as the turn ended (the `status` object of that name; `early_end_bar` absent when Smart Turn's answers do not separate finished turns from ones that went on). It is kept in `<runtime dir>/turn_timing.json` and read at the next start. `continues` (or null): the turn this one resumed; its text and audio include that turn's, and the backend supersedes the fragment's command. |
| `voice_sample` (sent as soon as the utterance's first `JARVIS_AUDIOD_VOICE_SAMPLE_WINDOW_MS` from its onset has been captured, or at its end if it is shorter; always BEFORE its `turn_end`) | `utterance_id, tap: "raw", format: "f32le", sample_rate: 16000, samples, contamination{coherent_fraction, reference_to_raw_db, overlap_ms, blocks, basis}, clean_from_sample, clean_ms, tap_alignment_ms, tap_skew_ms` + PCM | The RAW microphone audio of the utterance's window (from its onset, including pre-roll; a resumed turn's from the resumption), for the voiceprint and liveness. Cut from the raw ring as soon as it is captured, so a long turn and a slow final pass cannot outlast the ring first, and the backend can judge who is speaking while they still are. A contaminated segment is UNCERTAIN to the voice gate and is never a pass at a lower bar. If the part after `clean_from_sample` (after Daniel stopped, plus the longest echo path) is at least the verifier's minimum (`JARVIS_VOICE_VERIFY_MIN_S`, 0.5 s), the voiceprint is scored on that part alone, at the same bar. The audio is one physical raw channel (`JARVIS_AUDIOD_RAW_CHANNEL`), never a mix. The backend normalises it to an active speech level of `JARVIS_AUDIOD_BIOMETRIC_LEVEL_DBOV` (-26 dBov, ITU-T P.56) before converting it to 16-bit. |
| `barge_in` | `barge_id, utterance_id, decided_by: doubletalk\|speaker_match\|onset_before_playback, request_id, heard_char_range, heard_text, word_index, complete_word_index, total_chars, silenced_latency_ms, stop_latency_ms, output_latency_ms, stop_fade_ms, dropped_queued[]` | The user talked over Daniel and he has been STOPPED, at once. Stopping is safe and reversible, and no verdict is awaited for it. The payload is what was HEARD, word-precise, for the cancel authority and the turn record. |
| `barge_in_candidate` | `barge_id, request_id, utterance_id, tap: "processed", format, sample_rate, stop: done\|pending, paused?, verdict_cap_ms?, doubletalk?{…}` + PCM | The onset audio for the backend's fast speaker match (`voice_gate.barge_in_match`). Its verdict decides only whether the interrupting speech becomes a new turn: it is dropped only when it is clearly not the owner. The backend's wait for the verdict is learned from observed match latency and bounded by `JARVIS_AUDIOD_BARGE_IN_VERDICT_FLOOR_MS` / `_CAP_MS`. With no verdict in time the turn proceeds, and the full gate still judges it. `stop: "pending"`: the onset could not be decided from the signal and is HELD (Daniel still speaking, no utterance yet); the backend answers `barge_in_verdict` -- `stop` only when the match verified the owner (`owner is True`), else `resume`. |
| `soft_pause` | `edge_id, request_id, paused, pause_fade_ms, pause_latency_ms, doubletalk{…, edge_db, edge_above_db, edge}` | An EDGE: the onset's last micro-window (`JARVIS_AUDIOD_EDGE_WINDOW_MS`) was louder than any echo-only micro-window, so Daniel was PAUSED (reversibly: timeline, queue and render kept) before the slower evidence was in. `paused: false`: he had already finished. See *The edge*. |
| `soft_resume` | `edge_id, reason, resumed, resume_fade_ms, paused_ms` | The pause ended without a stop and Daniel went on. `reason`: `silent_after_pause` (nothing heard once his echo had died), `not_owner` / `undecided` (the speaker match's answer to the held onset), `no_verdict` (nobody answered within the verdict cap), `pause_not_effective`, `capture_gap`, `watchdog`. |
| `voice_sample_processed` | `utterance_id, tap: "processed", format, sample_rate, samples, overlapped_playback` + PCM | The turn as the echo-cancelled tap heard it, sent before its `turn_end` (only while the barge-in speaker check is on). The backend learns from it how that tap moves the owner's voice (`backend/voice_unlock/tap_shadow.py`). Memory only. |
| `apps_running` | `apps: [{name, bundle_id, active}]` | On attach: the regular (Dock) applications running now. |
| `app_event` | `event: launched\|activated\|terminated\|inventory_changed`, `app{name, bundle_id, active}` or `directory` | NSWorkspace launch / activation / termination, or an application directory's entries changed (install, removal). Not precious: a backend that missed them rebuilds from `apps_running`. |
| `capture_gap` | `lost_frames` | The listener fell behind its ring. An utterance that spanned the gap is not reported as whole. |
| `outbox_overflow` | `dropped` | Events lost while no backend was attached. |
| `busy` / `superseded` | `reason` | Seat refused or lost. |
| `error` | `code, message` | A command could not be honoured. |

`heard_char_range` and `heard_char_end` count Unicode scalars, which are Python
`str` indices. `heard_text` is authoritative.

## While no backend is attached

The daemon keeps listening. Events wait in a bounded outbox
(`JARVIS_AUDIOD_OUTBOX_MAX_EVENTS`, `JARVIS_AUDIOD_OUTBOX_MAX_BYTES`). When it is
full, partial transcripts and audio are dropped first. Turn ends, barge-ins and
speech lifecycle events are kept. Queued speech is dropped when its backend goes
away; the sentence already being spoken finishes. Nothing is spoken that a
backend cannot stand behind.

## Exit codes

64 usage · 69 unavailable · 75 another daemon already serves the socket (single flight) · 78 configuration (model weights missing; the message names `scripts/voice/setup_audio_models.py`).

## Echo calibration

`jarvis-audiod probe-echo [--rounds N]` is run by the operator: Daniel plays and
the operator stays silent. It measures the contamination estimator on the RAW
tap in two conditions: with Daniel rendered but silent (the null: the
estimator's floor on this microphone) and with Daniel speaking (pure echo). It
appends one record to the ledger `$JARVIS_AUDIOD_RUNTIME_DIR/echo_calibration.jsonl`
(append-only, schema `echo_calibration.1`, keyed by the input device).
`backend/audio/echo_calibration.py` derives the UNCERTAIN cut-off from the
latest record for the current device: the null's
`JARVIS_AUDIOD_CONTAMINATION_QUANTILE` quantile plus
`JARVIS_AUDIOD_CONTAMINATION_MARGIN_SIGMA` standard deviations. A record is used
only if that value stays below the speaking median. Until such a record exists,
`JARVIS_AUDIOD_CONTAMINATION_DEFAULT` (0.1) is used, and the voice loop's status
says so (`basis: "default"`). The same record's `processed_residual` (the
PROCESSED tap with Daniel speaking: what the canceller leaves of him) seeds
the double-talk detector. The seed is its mean, its mean absolute deviation,
the window count and the window length, keyed by the record's input device.
It needs at least `JARVIS_AUDIOD_AEC_MIN_WINDOWS` windows. See *Double-talk*.

## Over the Body/Engine link

When the turn is answered on the Engine, the Mac's `ov link --connect` process
is the daemon's controller (`backend/audio/voice_link_relay.py`). It forwards
these events as `command` frames with a `voice` field: `turn_end`,
`voice_sample`, `barge_in`, `barge_in_candidate`, the speech lifecycle, and the
status graph. The Engine sends `speak` / `stop` back as text.

A `voice_sample` whose contamination is at or above the Mac's cut-off has its
audio WITHHELD (`audio_withheld: "echo_contaminated"`), because it contains
Daniel. The Engine's gate answers UNCERTAIN, as it would locally. Voice frames
are never durable. A `speak` older than `JARVIS_AUDIOD_SPEECH_MAX_AGE_MS` when it
reaches the Mac is dropped.

## Double-talk: barge-in while Daniel speaks

Voice processing never removes Daniel completely. On the operator's Mac,
probe-echo measured the processed tap's echo-explained fraction falling from
0.47 to 0.16 while Daniel spoke alone, settling around 0.2. That is above the
raw tap's no-echo cut-off (0.163, measured with Daniel SILENT: a different
quantity). The daemon used to hold every onset during playback until the
processed residual reached that cut-off, so barge-in was almost never armed.
It now decides each onset on its own (`JARVISAudio/DoubleTalk.swift`).

*Learning the echo path.* While Daniel plays and the user is silent (no
utterance open), the daemon measures one window at a time
(`JARVIS_AUDIOD_DOUBLETALK_BLOCKS` coherence blocks; unset, the calibration
seed's window, else 3). It measures each tap against Daniel's exact rendered
reference for that host-time span: the processed tap, and the raw tap shifted
by the tap alignment. It keeps Jacobson/Karels mean and deviation statistics
(RFC 6298 gains, so a volume, room or canceller change decays in) for each of
the following:

- the processed tap's echo-explained fraction f;
- per tap, the unexplained-to-reference energy
  U = 10·log10((1 − f)·Ex/Er) dB, which is the energy the echo path does
  not predict from the reference;
- the path gain.

A window Daniel filled less than `JARVIS_AUDIOD_AEC_MIN_FILL` teaches
nothing. A live statistic is believed after `JARVIS_AUDIOD_AEC_MIN_WINDOWS`
windows, and its spread is first measured over that batch. The fraction is
seeded from the calibration ledger's `processed_residual` for the current
input device (`JARVIS_AUDIOD_AEC_SEED_*`, sent by the backend from
`echo_calibration.daemon_settings`). A seed is applied only when it was
measured on that device over this window length. A graph rebuild starts
again from the seed.

*Deciding an onset.* At a VAD onset during playback, the window that ends at
the trigger is measured the same way. The evidence is:

- **E**: U is above the echo-only level + k·deviation on a learned tap (how
  that level is read: below). k is `JARVIS_AUDIOD_DOUBLETALK_K`, default 4.
- **F**: f is below the echo-only mean − k·deviation.

| condition | verdict | action |
|---|---|---|
| no E | echo | ignored, counted in `aec.suppressed_onsets` |
| E with F, or E on both taps | user | Daniel stops at once |
| E alone | unknown | the speaker match decides |
| no energies learned yet (seeded only) | F alone decides | |

Because U is the per-bin incoherent residual, the user is found even in the
bands Daniel occupies; raw level never decides. A canceller whose echo-only f
lies wholly at or below `JARVIS_AUDIOD_AEC_READY_RESIDUAL` (the calibrated
no-echo cut-off) leaves nothing of Daniel (`mode: converged`). There, every
onset is the user.

*Undecided onsets* happen in these cases: cold start (no seed, too few
windows), a distribution nothing can fall below (`inseparable`), a window
Daniel only partly filled, and E without F. Such an onset is HELD: no
utterance opens and Daniel is not stopped. It goes to the backend as
`barge_in_candidate` with `stop: "pending"`. Only a verified owner answers
`barge_in_verdict: stop`. Then Daniel stops and the held onset opens its
utterance from the held start. With the speaker check or barge-in disabled,
an undecided onset is held like an echo. All analysis runs on the ears'
actor, off the render thread.

*The edge.* The measurement window must be long (coherence needs several
blocks, each several echo paths long), so a voice that has just started is
averaged with everything Daniel said before it and the first decisions on a
talk-over read as echo. Level, unlike coherence, can be read on a short
window. Each window is also cut into micro-windows; for each, the processed
tap's level is taken against Daniel's reference over the same span plus the
longest echo path before it. Echo-only, the loudest micro-window of each
learned window teaches a level. At an onset, the last micro-window is an
edge when it exceeds that level by k deviations, or when Daniel had nothing
in it. A micro-window Daniel fills less than `JARVIS_AUDIOD_AEC_MIN_FILL`
(the first instants of a sentence) is neither learned nor an edge.

An edge pauses Daniel (`soft_pause`). From the first analysed window in
which nothing of his reference or its echo path is left, what is heard is
not him. If speech goes on, the onset is held with Daniel still paused and
sent as `barge_in_candidate` with `stop: "pending", paused: true`; the
backend answers `stop` unless the match heard someone who is clearly not the
owner. If one micro-window passes in silence, the edge was his own and he
resumes (`soft_resume: silent_after_pause`). Once he is asked to resume, the
run of speech he was paused for cannot open a turn in the instant before he
is audible again. The daemon's heartbeat resumes a pause nothing ended.

*What teaches the echo path.* Only windows that are echo and nothing else. A
window in which an onset showed power the echo path does not predict (the
user, or E on one tap) is withheld (`aec.withheld_windows`), not learned. It
teaches only if the speaker match answers `speaker: "other"` for it: clearly
not the owner. That verdict also clears the rest of that run of speech. A
match that could not tell (`unknown`: no voiceprint, model not loaded, no
answer within the verdict cap) teaches nothing. An onset undecided for want
of knowledge (cold start, a partly filled window) withholds nothing, so the
distribution can always form. Windows measured while an onset is held are
dropped if it is confirmed. Windows that held the user and were learned as
echo used to raise the bar under the user's voice (2026-11-09).

*How the energies' bar is read.* U is a logarithm with no lower bound, and a
window can be unrepresentative on either side (the canceller gating, next to
no reference in the window, a missed talk-over). Its level is therefore the
median of the last 2/α − 1 = 15 learned windows, and its deviation the
median distance between pairs of them, scaled to a normal distribution's
mean absolute deviation so k keeps its meaning. Fewer than about a quarter
of the windows being something else do not move it. When the windows hold
two levels more than k deviations apart, the bar belongs to the upper one
once it holds `JARVIS_AUDIOD_AEC_MIN_WINDOWS` windows.

### What the backend does with an interruption

The daemon decides a stop from the signal, before any word exists; the
backend decides what the words then mean (`backend/voice/backchannel.py`,
`backend/audio/mac_voice_loop.py`). None of this changes a frame.

- **The delta.** `barge_in` says what was heard. The backend knows every line
  it sent, so it also records what was NOT heard -- the rest of the line that
  was cut and each line queued behind it (`command_cancel.Heard.unsaid`, and
  `resay`: the same from the start of the cut line) -- on the command, in the
  turn's trace (`turn_trace.interruption`), and in the two brains' turn
  memory, also when the command had already returned and only its lines were
  still playing.
- **A held onset** (`barge_in_candidate`, `stop: "pending"`) whose
  `transcript_partial` so far only acknowledges ("uh-huh", "right") is
  answered `resume` with the speaker the match heard: Daniel keeps speaking,
  the onset is dropped, and an owner's "yeah" is never learned as echo. No
  word yet, or any word that asks, objects or names someone: the speaker
  match decides, as before.
- **A turn that only acknowledges**: when it interrupted nothing it is not a
  command; when it stopped Daniel (`barge_in.utterance_id` names it) it is
  the turn that goes on with what was cut -- the rest of the reply is said
  from the start of the cut line, an interrupted task carries on. After a
  question from JARVIS the same word is an answer, and runs as a turn.
- **A turn that asks for something** after an interruption is offered the
  interrupted task itself (`amend_task`): the planner's own conversation goes
  on with the interruption added to it, instead of the request being planned
  again from its description.

### How Daniel stops: a fade, not a cut

Stopping the player cuts its output at whatever sample the render had
reached -- a step from the signal's value to zero, heard as a pop. Daniel is
therefore rendered through a gain stage of the daemon's own
(`JARVISAudio/StopFade.swift`, between the player and the mixer; the
arithmetic is `JARVISAudioRT`'s `jarvis_stop_fade`, the same as
`jarvis_dsp_core/src/fade.rs`, which serves the backend's playback ring on a
host where the daemon does not own the audio). A stop of a voice that is
playing fades it to silence over `JARVIS_AUDIOD_STOP_FADE_MS` (unset: the
backend's `JARVIS_AUDIO_STOP_FADE_MS`, else 15 ms), ending early on a zero
crossing of the voice inside the last `JARVIS_AUDIOD_STOP_FADE_SNAP_MS`
(unset: a third of the fade). 0 cuts, as before.

- The stop is still decided, measured and reported at once: `barge_in` /
  `speech_stopped` carry what had left the speaker when it was asked for, and
  `stop_fade_ms` (0 when it was a cut: nothing was playing, he was paused,
  the engine is going away, or the voice's format is not one the stage
  renders -- `status.stop_fade` says which: `{ms, snap_ms, fades, reason}`).
- The player itself is stopped once the fade has reached silence AND left the
  speaker (a render quantum or two later), or at a deadline when the engine
  renders no more. Buffers of the next utterance wait until then.
- Daniel's echo reference keeps what was really played -- the faded samples,
  then silence -- so the echo of that tail is explained to the double-talk
  detector, and a voice sample's `clean_from_sample` begins after it.
- A paused Daniel (a soft pause) is already silent: a stop then fades
  nothing. A stop while the pause is still fading goes on from the level the
  pause had reached.

### How Daniel pauses and goes on: the same fade, holding his place

A soft pause and its resume go through the same stage. A pause of a voice
that is playing fades it to silence over `JARVIS_AUDIOD_PAUSE_FADE_MS` (unset:
the stop fade), ending early on a zero crossing inside the last
`JARVIS_AUDIOD_PAUSE_FADE_SNAP_MS` (unset: a third of it); a resume fades him
back in over `JARVIS_AUDIOD_RESUME_FADE_MS` (unset: the pause fade). 0 for
the pause pauses the player as before (a cut).

- **His place is held to the frame by the stage, not by the player.** The
  player's own `pause()` takes effect at a quantum the control thread cannot
  choose: faded first, it would run on past the silence and those frames
  would be missing on resume (a clipped syllable). Once the voice is silent
  the stage stops pulling the player, keeps the frames it had pulled but not
  played, and pulls with a clock of its own, so on resume he goes on with the
  exact frame after the last one played. None is lost or played twice.
- A resume before silence turns the fade round where it is; a pause while he
  is still coming back starts from the level he had reached.
- `soft_pause.pause_fade_ms` / `soft_resume.resume_fade_ms` say how long each
  ramp takes (0: a cut). `status.pause_fade` says whether a pause fades:
  `{ms, snap_ms, resume_ms, fades, reason}`.
- Daniel's echo reference follows both ramps, and the anchor history marks him
  silent from the moment the faded tail left the speaker until he went on.

## End of turn

Smart Turn is asked after `JARVIS_AUDIOD_TURN_PROBE_SILENCE_MS` of silence.
Before anything is learned, p ≥ `JARVIS_AUDIOD_TURN_COMPLETE_P` ends the turn,
and `JARVIS_AUDIOD_TURN_MAX_SILENCE_MS` always does. A syntactically complete
prefix said before a natural pause scores high, so requests were cut
mid-sentence. Worse, the next onset's pre-roll reached back into the turn just
ended and re-transcribed its tail. The daemon now does the following
(`JARVISAudio/TurnTiming.swift`):

- **No re-transcription.** An utterance never starts before the previous
  turn's end.
- **Learned pauses.** It learns the speaker's within-turn pauses: every
  silence inside an utterance that ended with speech again, and every gap a
  continuation bridged. They are kept as a Jacobson/Karels mean and deviation.
  Their mean + `JARVIS_AUDIOD_TURN_K`·deviation is the longest pause this
  speaker makes inside a turn.
- **Calibrated Smart Turn.** It learns Smart Turn's probabilities on ends the
  speaker continued (false ends). Once `JARVIS_AUDIOD_TURN_MIN_OBSERVATIONS`
  are known, the first probe ends the turn only above their mean + k·deviation.
  Otherwise Smart Turn is asked again when the silence passes the learned
  pause bound, and ends the turn at the configured p (`model_after_pause`).
- **Continuation.** Speech that resumes within the continuation window after a
  turn ended, with Daniel silent in between, continues that turn. The window is
  the learned pause bound, or the maximum silence before anything is learned.
  The continuation is one utterance from the earlier start, re-transcribed
  whole and reported with `continues`. The backend cancels the fragment's
  command if it is still running (`superseded_by_continuation`) and runs the
  whole request.

The learned timing is the speaker's, not the device's, so it survives graph
rebuilds.

## Tap alignment

The processed tap lags the raw one by the voice-processing delay: about -20.5 ms
raw-minus-processed on the operator's Mac. The daemon starts from
`JARVIS_AUDIOD_TAP_ALIGNMENT_MS` and measures it after each turn on the user's
own speech, within `raw_feed.search_ms` each way: the loudness curves find the
place, GCC-PHAT the exact sample. `tap_alignment` reports each measurement with
both taps' `DeliveryClock`. Nothing is kept on disk; older `tap_alignment.json`
and `split_tap.jsonl` files are not read.

A feed is at fault when it has moved more than
`audio_sync.restart_both_threshold_ms` from where it started, or past its
transport's bound. A new raw client alone does not put it back (7 of 7 kept the
delay, 2027-01-01), so after `confirm_turns` such turns in a row both clients are
restarted (`AudioSync.swift`). `status.raw_feed.sync` is where that stands:

| `sync` | |
|---|---|
| `healthy` | in step, or not yet confirmed otherwise |
| `restart_pending` | confirmed; waiting for a quiet moment. A turn back in step ends it |
| `restarting_both` | both clients are gone; `teardown_settle_ms`; both are built again |
| `verifying_reset` | the first turn is looked for at the start's delay and at the one before, in one search |
| `adaptive_track_only` | the delay outlived the restart: followed turn by turn, no more restarts on this route |

A quiet moment is nothing heard for `min_quiet_before_restart_s`, no turn open,
waiting for its audio or being measured, no line playing, paused or queued, no undecided onset and
no user floor. Then, with a backend attached, the daemon sends `audio_restart_ask
{ask_id}` at each heartbeat, and only `audio_restart_reply {ask_id, quiet: true,
why}` to the latest one starts the restart: the backend alone knows of a speaker
check, a command under way or a follow-up that needs no name. A backend that does
not answer (the Engine relay) keeps its microphone as it is, and the delay is
followed. Restarts share the raw feed's breaker (`restart_max_per_window`).

`raw_feed` events say each step: `restart_pending`, `restarting_both`,
`verifying` (`engines_released`, `microphone_still_open`, `away_ms`), `cleared`,
`followed`, and `waiting` / `degraded` when the breaker holds it. A raw feed that
has STOPPED is still restarted alone (`restarting`).

A turn waits for its raw audio `min(turn_wait_hard_cap_ms, turn_wait_base_ms +
max(0, delay) + turn_wait_margin_ms)`. A cut that holds the room and not the
speech is never sent (`voice_sample_missing`: `raw_wait_timeout`,
`slice_misaligned` when the turn was not found in the raw feed, `sample_faint`
when it was and still does not stand over the room). The last two are warnings
only for a turn that has words.

`raw_feed_step {from_ms, to_ms, since_ms, events}` is sent when the delay moved
`step_ms` or more between two turns, with what was noted since the one before:
overloads, interruptions and route changes, Low Power Mode and heat, restarts,
JARVIS's lines. `echo_arrival {raw_ms, processed_ms}` is how long after it was
played each feed heard the start of a line; the processed one has it cancelled,
so `processed_ms` is mostly absent. None of it is written in a capture callback.

## Contextual biasing

The STT is Parakeet EOU 120M through FluidAudio 0.18.3, which decodes it with
a plain greedy RNN-T loop and offers no biasing for it. Its `joint_decision`
model already exports the top-64 token ids and logits plus the argmax's
probability, which FluidAudio's decoder ignores. The daemon decodes with its
own step (`JARVISAudio/ContextBias.swift`, `ParakeetStream.swift`): the same
models and chunking, the reference greedy path as the main hypothesis, and a
second hypothesis forked when a phrase continuation (prefix trie over the
phrases' piece text, any segmentation) beats the argmax with its bonus. That
branch is abandoned the moment it leaves the phrase, and replaces the main
path only when it completes the phrase and its log-probability plus the bonus
(`weight per token ÷ the vocabulary's mean letters per piece`, per letter)
beats the unbiased path over the same frames. With no phrases, or a weight of
0, the transcript is FluidAudio's.

The backend's registry (`backend/voice/asr_context.py`) builds the list from
the agent registry's wake words and names, running apps (these events),
installed apps (`backend/system/app_library.py`), the existing alias tables
and the names the USER said or confirmed (`backend/core/voice_memory.py`
`bias_sources`: facts that stand, the user's own words of answered turns --
never JARVIS's replies, what actions returned or window titles), decoded,
scrubbed and gated by shape, at most `asr_bias.memory_phrases` in the policy
file, rebuilt when the memory keeps something new. A phrase heard far more in
what was not said to JARVIS than in what was is quarantined
(`backend/voice/asr_bias_ledger.py`). The list is cut at the lower of
`asr_bias.max_phrases` and `asr_context.max_phrases`, and resent whenever its
digest differs from the one the daemon reports.

The weight is `JARVIS_AUDIOD_STT_BIAS_WEIGHT` when set; otherwise the latest
record for the input device in `$JARVIS_AUDIOD_RUNTIME_DIR/asr_bias.jsonl`
(append-only, schema `asr_bias.1`), written by the operator-run
`jarvis-audiod bench-bias --phrase P … FILE=EXPECTED … --record` on
recordings of their own voice (it needs at least one file containing a phrase
and one that does not, and records the smallest weight with the best recall
and no change to the negatives); otherwise 4.5.


## Voiceprint enrollment over the raw tap

The voiceprint a `voice_sample` is scored against is the one enrolled for its
capture channel (the backend's client id, `jarvis-audiod`), so the print is
built from the same signal the gate verifies: the raw tap, normalised to
`JARVIS_AUDIOD_BIOMETRIC_LEVEL_DBOV`, 16-bit, 16 kHz. Nothing on the wire
changes. The operator runs `python -m backend.voice_unlock.enroll_voiceprint
enroll` at the Mac; it writes a one-time grant (0600, in the 0700
`JARVIS_VOICEPRINT_DIR`), and while the grant is live the backend takes each
`turn_end` as an enrollment sample (its `voice_sample` audio, refused when
echo-contaminated, too short or of low quality) instead of a command. The
print is recorded with its provenance (tap, `JARVIS_AUDIOD_RAW_CHANNEL`,
input device, sample rate, normalisation, model) in the append-only,
hash-chained voiceprint ledger; the `speaker_profiles` print is copied there
first and stays the template of channels that have none of their own. After
that, a sample the voice gate passes at the acting level with liveness
confirmed may move the channel's template (Adaptive Continuous Enrollment,
`backend/voice_unlock/adaptive_enrollment.py`), within derived bounds;
`enroll_voiceprint status` shows the drift and `rollback` restores the anchor.
The ledger is the single source of truth (event sourcing): verification reads
only its in-memory projection, and every voiceprint change goes through one
mutation pipeline (`tests/voice/test_voiceprint_single_writer.py` pins it).
The score the gate judges is the raw ECAPA-TDNN cosine against the channel's
template. The marks it is compared with are DERIVED per channel
(`backend/voice_unlock/voiceprint_calibration.py`): the owner's genuine scores
(enrollment leave-one-out, then every ACE-accepted sample) and impostor scores
through the same normalisation and extractor; each level's mark is the lowest
score at which at most `JARVIS_VOICE_TARGET_FAR_READ` / `_ACT` of impostor
scores pass, with the resulting false-reject rate, the EER and a 95 % FAR
upper bound recorded as a `calibration` ledger event and shown by
`enroll_voiceprint status`. `enroll_voiceprint impostors` asks the backend to
score the Mac's installed system voices (`jarvis-audiod voices --json --all`)
saying the owner's enrollment phrases: the backend runs
`jarvis-audiod render-voices`, which renders them IN MEMORY
(`AVSpeechSynthesizer.write`, Daniel's path) and streams 16 kHz Float32 clips
on its stdout (one JSON header line per clip, then the samples; a final
`{"done": true}`); each clip is embedded as it arrives and only the embedding
is kept. System-voice audio is never written to a file (the macOS SLA, §2F,
forbids recording system voices) nor played; `--wav` adds recordings of other
people (the operator's own files). `tests/voice/test_no_system_voice_recording.py`
pins it. **Limitation:**
synthetic voices are a weak impostor model (not human, not through the
microphone or room); the FAR they measure is a bound on how lenient a mark
may be, not a measured FAR against people. Too little data is UNCALIBRATED,
and an uncalibrated channel refuses action-level commands aloud and says to
enroll and calibrate. `VBI_*_THRESHOLD`, `VOICE_VERIFICATION_THRESHOLD` and
`JARVIS_VOICE_MIN_CONFIDENCE`, when set, are logged operator overrides.
