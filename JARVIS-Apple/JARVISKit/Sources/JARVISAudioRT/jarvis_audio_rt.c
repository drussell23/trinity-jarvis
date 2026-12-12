#include "jarvis_audio_rt.h"

#include <math.h>
#include <stddef.h>

// The voice's envelope (see the header). One step function serves the render
// thread and the whole-buffer form, so there is one arithmetic.

static const double JARVIS_PI = 3.14159265358979323846264338327950288;

float jarvis_fade_gain(int64_t total, float from, float to, int64_t k) {
    if (total <= 0 || k >= total) return to;
    if (k < 0) k = 0;
    // Raised cosine: `from` at k = 0, `to` at k = total, slope 0 at both ends.
    // (1 -> 0 is the fade to silence the Rust core computes: 0.5 * (1 + cos).)
    return (float)((double)to + ((double)from - (double)to) * (0.5 * (1.0 + cos(JARVIS_PI * (double)k / (double)total))));
}

void jarvis_fade_core_begin_ramp(jarvis_fade_core *c, int64_t total, int64_t snap, float from, float to) {
    if (total < 0) total = 0;
    if (snap < 0) snap = 0;
    c->total = total;
    c->snap = snap < total ? snap : total;
    c->pos = 0;
    c->last = 0.0f;
    c->has_last = 0;
    c->from = from;
    c->to = to;
    c->done = total == 0 || from == to;     // no length, or nowhere to go: at the level at once
    c->snapped = 0;
    c->gain = c->done ? to : from;
}

void jarvis_fade_core_begin(jarvis_fade_core *c, int64_t total, int64_t snap) {
    jarvis_fade_core_begin_ramp(c, total, snap, 1.0f, 0.0f);
    c->done = total == 0;                   // no length: a plain cut
    c->gain = c->done ? 0.0f : 1.0f;
}

int64_t jarvis_fade_core_process(jarvis_fade_core *c, float *x, int64_t n, float *gains) {
    int64_t carried = 0;
    const int to_silence = c->to == 0.0f;
    for (int64_t i = 0; i < n; i++) {
        // What is not a number is never handed to an output device.
        float v = isfinite(x[i]) ? x[i] : 0.0f;
        if (c->done) {
            x[i] = to_silence ? 0.0f : v * c->to;
            if (gains) gains[i] = c->to;
            if (!to_silence) carried = i + 1;
            continue;
        }
        if (to_silence) {
            int in_tail = c->pos + c->snap >= c->total;
            int crossed = c->has_last ? (v == 0.0f || (c->last < 0.0f) != (v < 0.0f)) : (v == 0.0f);
            if (in_tail && crossed && c->pos > 0) {
                c->done = 1;
                c->snapped = 1;
                c->gain = 0.0f;
                x[i] = 0.0f;
                if (gains) gains[i] = 0.0f;
                continue;
            }
        }
        float g = jarvis_fade_gain(c->total, c->from, c->to, c->pos);
        x[i] = v * g;
        if (gains) gains[i] = g;
        c->gain = g;
        c->last = v;
        c->has_last = 1;
        c->pos += 1;
        carried = i + 1;
        if (c->pos >= c->total) {
            c->done = 1;
            c->gain = c->to;
        }
    }
    return carried;
}

void jarvis_fade_scale(float *x, const float *gains, int64_t n) {
    for (int64_t i = 0; i < n; i++) {
        x[i] = isfinite(x[i]) ? x[i] * gains[i] : 0.0f;
    }
}

int64_t jarvis_stop_fade_apply(float *x, int64_t n, int64_t total, int64_t snap, int *snapped, int *complete) {
    jarvis_fade_core c;
    jarvis_fade_core_begin(&c, total, snap);
    int64_t carried = n > 0 ? jarvis_fade_core_process(&c, x, n, NULL) : 0;
    if (snapped) *snapped = c.snapped;
    if (complete) *complete = c.done && (n > 0 || total == 0);
    return carried;
}

void jarvis_stop_fade_init(jarvis_stop_fade *f) {
    jarvis_atomic_init(&f->command, 0);
    jarvis_atomic_init(&f->total, 0);
    jarvis_atomic_init(&f->snap, 0);
    jarvis_atomic_init(&f->start_sample, INT64_MIN);
    jarvis_atomic_init(&f->start_host, 0);
    jarvis_atomic_init(&f->start_gain, jarvis_float_bits(1.0f));
    jarvis_atomic_init(&f->carried, -1);
    jarvis_atomic_init(&f->in_sample, INT64_MIN);
    jarvis_atomic_init(&f->in_gain, jarvis_float_bits(0.0f));
    f->seen = 0;
    f->mode = JARVIS_FADE_PASS;
    f->begin = 0;
    f->holding = 0;
    f->carry = 0;
    f->offset = 0;
    f->level = 1.0f;
    jarvis_fade_core_begin_ramp(&f->core, 0, 0, 1.0f, 1.0f);
}

static void jarvis_stop_fade_command(jarvis_stop_fade *f, int mode) {
    // Last: the render thread reads what was stored before only after seeing this.
    int64_t generation = jarvis_atomic_load_acquire(&f->command) >> 2;
    jarvis_atomic_store_release(&f->command, ((generation + 1) << 2) | mode);
}

static void jarvis_stop_fade_to_silence(jarvis_stop_fade *f, int64_t total, int64_t snap, int mode) {
    jarvis_atomic_store_release(&f->total, total);
    jarvis_atomic_store_release(&f->snap, snap);
    jarvis_atomic_store_release(&f->start_sample, INT64_MIN);
    jarvis_atomic_store_release(&f->carried, -1);
    jarvis_stop_fade_command(f, mode);
}

void jarvis_stop_fade_arm(jarvis_stop_fade *f, int64_t total, int64_t snap) {
    jarvis_stop_fade_to_silence(f, total, snap, JARVIS_FADE_OUT);
}

void jarvis_stop_fade_hold(jarvis_stop_fade *f, int64_t total, int64_t snap) {
    jarvis_stop_fade_to_silence(f, total, snap, JARVIS_FADE_HOLD);
}

void jarvis_stop_fade_resume(jarvis_stop_fade *f, int64_t total) {
    jarvis_atomic_store_release(&f->total, total);
    jarvis_atomic_store_release(&f->in_sample, INT64_MIN);
    jarvis_stop_fade_command(f, JARVIS_FADE_IN);
}

void jarvis_stop_fade_release(jarvis_stop_fade *f) {
    jarvis_stop_fade_command(f, JARVIS_FADE_PASS);
}

jarvis_fade_plan jarvis_stop_fade_plan(jarvis_stop_fade *f, int64_t n) {
    int64_t command = jarvis_atomic_load_acquire(&f->command);
    if (command != f->seen) {
        f->seen = command;
        f->mode = (int)(command & 3);
        if (f->mode == JARVIS_FADE_PASS) {
            // The player was stopped: nothing of it is kept, and it is played untouched.
            f->holding = 0;
            f->carry = 0;
            f->begin = 0;
            f->level = 1.0f;
            jarvis_fade_core_begin_ramp(&f->core, 0, 0, 1.0f, 1.0f);
        } else {
            f->begin = 1;
            // A hold ends when the voice goes on, and when it is asked to end
            // as a stop does (its input pulled again, silent: the level is 0).
            if (f->mode != JARVIS_FADE_HOLD) f->holding = 0;
        }
    }
    jarvis_fade_plan plan;
    plan.offset = f->offset;
    plan.kept = f->carry;
    plan.keep = 0;
    if (f->holding) {
        plan.carry = 0;
        plan.pull = 0;
        f->offset += n;                 // the output's clock goes on; the input's stands
        return plan;
    }
    // What was kept is played first (a quantum smaller than it plays a part).
    plan.carry = f->carry < n ? f->carry : n;
    plan.pull = n - plan.carry;
    plan.keep = f->mode == JARVIS_FADE_HOLD;
    return plan;
}

int jarvis_stop_fade_render(jarvis_stop_fade *f, float *x, int64_t n, int64_t sample_time, uint64_t host_time,
                            float *gains, int64_t *kept_from) {
    if (kept_from) *kept_from = -1;
    if (f->holding) {
        if (f->begin) {
            // Asked to pause while it is paused: it is silent already, here.
            f->begin = 0;
            jarvis_atomic_store_release(&f->start_gain, jarvis_float_bits(0.0f));
            jarvis_atomic_store_release(&f->start_host, (int64_t)host_time);
            jarvis_atomic_store_release(&f->start_sample, sample_time);
            jarvis_atomic_store_release(&f->carried, 0);
        }
        for (int64_t i = 0; i < n; i++) {
            x[i] = 0.0f;
            if (gains) gains[i] = 0.0f;
        }
        return 1;
    }
    // The frames kept and now played are no longer kept; the input's clock
    // fell behind the output's by as many.
    int64_t played_kept = f->carry < n ? f->carry : n;
    f->carry -= played_kept;
    f->offset += played_kept;
    if (f->begin) {
        f->begin = 0;
        int64_t total = jarvis_atomic_load_acquire(&f->total);
        if (f->mode == JARVIS_FADE_IN) {
            jarvis_fade_core_begin_ramp(&f->core, total, 0, f->level, 1.0f);
            jarvis_atomic_store_release(&f->in_gain, jarvis_float_bits(f->level));
            jarvis_atomic_store_release(&f->in_sample, sample_time);
        } else {
            jarvis_fade_core_begin_ramp(&f->core, total, jarvis_atomic_load_acquire(&f->snap), f->level, 0.0f);
            jarvis_atomic_store_release(&f->start_gain, jarvis_float_bits(f->level));
            jarvis_atomic_store_release(&f->start_host, (int64_t)host_time);
            jarvis_atomic_store_release(&f->start_sample, sample_time);
            if (f->core.done) {
                jarvis_atomic_store_release(&f->carried, 0);
                if (f->mode == JARVIS_FADE_HOLD) {
                    // Nothing of this quantum is played: all of it is kept
                    // (in front of what was still held), and what came out of
                    // the held frames goes back to them.
                    f->holding = 1;
                    f->carry += n;
                    f->offset -= played_kept;
                    f->level = 0.0f;
                    if (kept_from) *kept_from = 0;
                    for (int64_t i = 0; i < n; i++) {
                        x[i] = 0.0f;
                        if (gains) gains[i] = 0.0f;
                    }
                    return 1;
                }
            }
        }
    }
    if (f->mode == JARVIS_FADE_PASS) return 0;
    if (f->mode == JARVIS_FADE_IN && f->core.done) {
        f->level = 1.0f;
        return 0;                       // faded in: untouched from here
    }
    int was_done = f->core.done;
    int64_t carried = jarvis_fade_core_process(&f->core, x, n, gains);
    f->level = f->core.gain;
    if (f->mode != JARVIS_FADE_IN && f->core.done && !was_done) {
        jarvis_atomic_store_release(&f->carried, f->core.pos);
        if (f->mode == JARVIS_FADE_HOLD) {
            // Silent from frame `carried` of this quantum: the rest of it is
            // kept (in front of what was still held) and the input is not
            // pulled again. Held frames among that rest were not played.
            f->holding = 1;
            f->carry += n - carried;
            if (played_kept > carried) f->offset -= played_kept - carried;
            if (kept_from) *kept_from = carried;
        }
    }
    return 1;
}
