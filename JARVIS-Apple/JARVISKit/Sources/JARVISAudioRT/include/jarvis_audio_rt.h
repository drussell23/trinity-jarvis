// Real-time-safe primitives for the audio render thread.
//
// The render callback may not allocate, lock or call into the Swift runtime's
// async machinery. These are plain C11 atomics on caller-owned storage: a load
// with acquire ordering, a store with release ordering, nothing else. They
// exist because `Synchronization.Atomic` needs macOS 15 and this package
// deploys to 14.
#ifndef JARVIS_AUDIO_RT_H
#define JARVIS_AUDIO_RT_H

#include <stdint.h>
#include <stdatomic.h>

typedef struct { _Atomic int64_t value; } jarvis_atomic_i64;

static inline void jarvis_atomic_init(jarvis_atomic_i64 *a, int64_t v) {
    atomic_init(&a->value, v);
}
static inline int64_t jarvis_atomic_load_acquire(jarvis_atomic_i64 *a) {
    return atomic_load_explicit(&a->value, memory_order_acquire);
}
static inline void jarvis_atomic_store_release(jarvis_atomic_i64 *a, int64_t v) {
    atomic_store_explicit(&a->value, v, memory_order_release);
}
static inline int64_t jarvis_atomic_fetch_add(jarvis_atomic_i64 *a, int64_t d) {
    return atomic_fetch_add_explicit(&a->value, d, memory_order_acq_rel);
}
static inline int64_t jarvis_atomic_exchange(jarvis_atomic_i64 *a, int64_t v) {
    return atomic_exchange_explicit(&a->value, v, memory_order_acq_rel);
}

// Seqlock reader side: every plain read before this fence happens-before the
// load that follows, so a reader can validate that what it copied was not
// overwritten while it was copying.
static inline int64_t jarvis_atomic_load_after_reads(jarvis_atomic_i64 *a) {
    atomic_thread_fence(memory_order_acquire);
    return atomic_load_explicit(&a->value, memory_order_relaxed);
}

// ---------------------------------------------------------------------------
// The voice's envelope: Daniel's voice ends, pauses and goes on without a click.
//
// Stopping or pausing a player cuts its output at whatever sample it had
// reached -- a step from the signal's value to zero, heard as a pop; starting
// it again is the same step upwards. An envelope multiplies what is played by
// a raised cosine instead: from 1 to 0 over `total` frames when the voice is
// stopped or paused -- ending, inside its last `snap` frames, on the first
// zero crossing of the signal itself, from where every sample is exactly 0 --
// and from 0 back to 1 when it goes on.
//
// The arithmetic of the fade to silence is `jarvis_dsp_core/src/fade.rs`'s,
// frame for frame (the Rust serves a host where Python plays the audio; this
// serves the daemon's render thread): gain(k) = (float)(0.5 * (1 + cos(pi * k
// / total))). The two are held to the same samples by `StopFadeTests` and the
// crate's own tests. Every other ramp here is that one curve between two
// levels (`jarvis_fade_gain`).
//
// `jarvis_stop_fade` is the envelope as a render thread runs it: the control
// thread sets what it should do through atomics, the render thread applies it
// across successive quanta and says where each ramp began and when silence
// was reached. Nothing here allocates or locks.
//
// A PAUSE HOLDS THE PLAYHEAD. Fading a voice out while its player runs on
// would throw away every frame the player rendered after silence was reached
// -- a syllable clipped on resume. So in `JARVIS_FADE_HOLD` the unit stops
// pulling its input once the voice is silent, and keeps the frames it had
// pulled but not played (the rest of that quantum: the "carry"). The input is
// pulled with the unit's own clock -- the output's sample time less the frames
// held -- so the player upstream never sees the pause: it goes on, on resume,
// with the exact frame after the last one played.

// The gain of frame `k` of a ramp of `total` frames from level `from` to
// level `to`: the raised cosine, slope 0 at both ends. `total <= 0`: `to`.
float jarvis_fade_gain(int64_t total, float from, float to, int64_t k);

// One ramp's own state (no atomics): the arithmetic, usable on any buffer.
typedef struct {
    int64_t total, snap, pos;
    float last;
    int has_last, done, snapped;
    float from, to;     // the levels it goes between (to: 0 or 1)
    float gain;         // the gain of the last frame processed (`to` once done)
} jarvis_fade_core;

// A fade to silence: 1 -> 0.
void jarvis_fade_core_begin(jarvis_fade_core *c, int64_t total, int64_t snap);
// A ramp between two levels. A ramp to 0 may end early on a zero crossing
// inside its last `snap` frames; a ramp to any other level runs its length.
void jarvis_fade_core_begin_ramp(jarvis_fade_core *c, int64_t total, int64_t snap, float from, float to);
// Apply `n` frames of the ramp to `x` in place; when `gains` is not NULL the
// gain applied to each frame is written there (0 for a silenced frame).
// Returns how many of the frames were reached before a ramp to 0 was silent:
// everything from that index on is 0 (`n` for a ramp that is not to 0).
int64_t jarvis_fade_core_process(jarvis_fade_core *c, float *x, int64_t n, float *gains);
// `x[i] *= gains[i]` (a frame that is not a number becomes 0): the other
// channels of a block whose first channel `jarvis_fade_core_process` faded.
void jarvis_fade_scale(float *x, const float *gains, int64_t n);
// Fade one whole buffer to silence from its first frame. Returns the first
// silent frame (`n` when the buffer ended first); `*snapped`: it ended on a
// zero crossing; `*complete`: silence was reached inside the buffer.
int64_t jarvis_stop_fade_apply(float *x, int64_t n, int64_t total, int64_t snap, int *snapped, int *complete);

// What the render thread is asked to do with the voice.
enum {
    JARVIS_FADE_PASS = 0,   // play it untouched
    JARVIS_FADE_OUT = 1,    // fade to silence; the input is still pulled (a stop: the player is stopped after it)
    JARVIS_FADE_HOLD = 2,   // fade to silence, then hold the playhead (a pause)
    JARVIS_FADE_IN = 3,     // go on from the held playhead, fading in (a resume)
};

typedef struct {
    // control thread -> render thread
    jarvis_atomic_i64 command;      // (generation << 2) | one of JARVIS_FADE_*
    jarvis_atomic_i64 total;
    jarvis_atomic_i64 snap;
    // render thread -> control thread: the fade to silence (OUT, HOLD)
    jarvis_atomic_i64 start_sample; // input sample time of its first frame; INT64_MIN before it
    jarvis_atomic_i64 start_host;   // the host time of the quantum it began in
    jarvis_atomic_i64 start_gain;   // the level it began from (float bits)
    jarvis_atomic_i64 carried;      // frames before silence; -1 until silence was reached
    // render thread -> control thread: the fade back in (IN)
    jarvis_atomic_i64 in_sample;    // input sample time of its first frame; INT64_MIN before it
    jarvis_atomic_i64 in_gain;      // the level it began from (float bits)
    // render thread only
    int64_t seen;
    int mode;
    int begin;                      // a ramp begins with the next frame rendered
    int holding;                    // silent, and the input is not pulled
    int64_t carry;                  // frames pulled and not played, kept by the unit
    int64_t offset;                 // output sample time less input sample time
    float level;                    // the gain of the last frame played
    jarvis_fade_core core;
} jarvis_stop_fade;

// How the render thread renders one quantum of `n` frames.
typedef struct {
    int64_t kept;    // frames the unit holds from an earlier quantum
    int64_t carry;   // how many of them this quantum plays first (all, unless the quantum is smaller)
    int64_t pull;    // frames to pull from the input after them (0: none -- it is holding)
    int64_t offset;  // the pull's input sample time is the quantum's own less this; the
                     // first frame of the quantum is `kept` frames before that
    int keep;        // copy the quantum before it is rendered: a hold may begin inside it
} jarvis_fade_plan;

void jarvis_stop_fade_init(jarvis_stop_fade *f);
// Control thread: fade to silence from the next rendered frame (a stop).
void jarvis_stop_fade_arm(jarvis_stop_fade *f, int64_t total, int64_t snap);
// Control thread: fade to silence from the next rendered frame and hold the
// playhead where silence was reached (a pause).
void jarvis_stop_fade_hold(jarvis_stop_fade *f, int64_t total, int64_t snap);
// Control thread: go on from the held playhead, fading in over `total` frames
// (a resume). Before silence was reached it turns the fade round where it is.
void jarvis_stop_fade_resume(jarvis_stop_fade *f, int64_t total);
// Control thread: play untouched again (from the next rendered quantum); what
// the unit kept is dropped -- its player was stopped.
void jarvis_stop_fade_release(jarvis_stop_fade *f);
// Render thread, first: what to pull for this quantum.
jarvis_fade_plan jarvis_stop_fade_plan(jarvis_stop_fade *f, int64_t n);
// Render thread, then: one quantum of the first channel, in place --
// `sample_time` is the input sample time of `x[0]`. Returns 1 when a gain was
// applied (then `gains` holds each frame's gain, for the other channels), 0
// when the audio passes through untouched. `*kept_from`: when a hold began
// inside this quantum, the index of its first frame that was not played --
// the caller puts frames `[*kept_from, n)` of the quantum as it was before
// this call IN FRONT of what the unit still holds; else -1.
int jarvis_stop_fade_render(jarvis_stop_fade *f, float *x, int64_t n, int64_t sample_time, uint64_t host_time,
                            float *gains, int64_t *kept_from);

static inline int64_t jarvis_float_bits(float v) { union { float f; uint32_t u; } b; b.f = v; return (int64_t)b.u; }
static inline float jarvis_bits_float(int64_t v) { union { float f; uint32_t u; } b; b.u = (uint32_t)v; return b.f; }

#endif
