//! The stop fade: JARVIS's voice ends in silence without a click.
//!
//! Cutting PCM at an arbitrary sample leaves a step from the signal's value
//! to zero -- heard as a pop. The fade multiplies what is still to be played
//! by a raised cosine that goes from 1 to 0 over `total` samples, and inside
//! its last `snap` samples it ends on the first zero crossing of the signal
//! itself: from there on every sample is exactly zero.
//!
//! What that guarantees (the tests hold it to this):
//!   * the first faded sample has gain 1 -- nothing changes where the fade begins;
//!   * the gain never rises;
//!   * no step is larger than the signal's own step plus `peak * pi / (2 * total)`
//!     (the envelope's steepest slope) -- the fade adds no discontinuity;
//!   * after the fade, silence: exactly 0.0, also for samples that were not
//!     finite (a NaN is never handed to an output device).
//!
//! The fade is a state machine over successive blocks ([`StopFade::process`]),
//! because an output callback renders a few hundred samples at a time and a
//! fade spans several of them. Fading a whole buffer ([`fade_out`]) is the
//! same machine run once. Nothing here allocates or locks.

/// How many samples `ms` milliseconds are at `sample_rate`; `None` when either
/// is not a finite, non-negative number or the count does not fit.
pub fn samples_for(sample_rate: f64, ms: f64) -> Option<usize> {
    if !(sample_rate.is_finite() && ms.is_finite()) || sample_rate <= 0.0 || ms < 0.0 {
        return None;
    }
    let n = (sample_rate * ms / 1000.0).round();
    if n > (u32::MAX as f64) {
        return None;
    }
    Some(n as usize)
}

/// A fade in progress.
#[derive(Debug, Clone)]
pub struct StopFade {
    total: usize,
    snap: usize,
    pos: usize,
    last: Option<f32>,
    done: bool,
    snapped: bool,
}

impl StopFade {
    /// A fade over `total` samples that may end on a zero crossing inside its
    /// last `snap` samples (`snap` is held to `total`). `total == 0` is a
    /// plain cut: every sample is silenced.
    pub fn new(total: usize, snap: usize) -> Self {
        Self { total, snap: snap.min(total), pos: 0, last: None, done: total == 0, snapped: false }
    }

    /// Whether everything from here on is silence.
    pub fn finished(&self) -> bool {
        self.done
    }

    /// Whether the fade ended early, on a zero crossing.
    pub fn snapped(&self) -> bool {
        self.snapped
    }

    /// Samples faded so far (not counting the silence after the end).
    pub fn position(&self) -> usize {
        self.pos
    }

    #[inline]
    fn gain(&self, k: usize) -> f32 {
        // Raised cosine: 1 at k = 0, 0 at k = total, slope 0 at both ends.
        let phase = std::f64::consts::PI * (k as f64) / (self.total as f64);
        (0.5 * (1.0 + phase.cos())) as f32
    }

    /// Fade the next block in place. Returns how many of its samples still
    /// carry signal: everything from that index on was set to 0.0.
    pub fn process(&mut self, block: &mut [f32]) -> usize {
        let mut carried = 0usize;
        for (i, slot) in block.iter_mut().enumerate() {
            if self.done {
                *slot = 0.0;
                continue;
            }
            let x = if slot.is_finite() { *slot } else { 0.0 };
            let in_tail = self.pos + self.snap >= self.total;
            let crossed = match self.last {
                Some(prev) => x == 0.0 || (prev < 0.0) != (x < 0.0),
                None => x == 0.0,
            };
            if in_tail && crossed && self.pos > 0 {
                self.done = true;
                self.snapped = true;
                *slot = 0.0;
                continue;
            }
            *slot = x * self.gain(self.pos);
            self.last = Some(x);
            self.pos += 1;
            carried = i + 1;
            if self.pos >= self.total {
                self.done = true;
            }
        }
        carried
    }
}

/// What fading a whole buffer did.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FadeReport {
    /// Where the fade began (as asked, held to the buffer's length).
    pub start: usize,
    /// The first sample that is silence; `buffer.len()` when the buffer ended first.
    pub end: usize,
    /// The fade ended on a zero crossing of the signal.
    pub snapped: bool,
    /// The fade reached silence inside the buffer. False: the buffer was
    /// shorter than the fade, and its last sample is not yet silence.
    pub complete: bool,
}

/// Fade `buffer` out from `start`: `buffer[..start]` is untouched, the fade
/// runs over `total` samples (ending early on a zero crossing inside its last
/// `snap`), and the rest is silence.
pub fn fade_out(buffer: &mut [f32], start: usize, total: usize, snap: usize) -> FadeReport {
    let start = start.min(buffer.len());
    let mut fade = StopFade::new(total, snap);
    let carried = fade.process(&mut buffer[start..]);
    FadeReport { start, end: start + carried, snapped: fade.snapped(), complete: fade.finished() }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sine(n: usize, rate: f64, hz: f64, amp: f32) -> Vec<f32> {
        (0..n).map(|i| amp * (2.0 * std::f64::consts::PI * hz * i as f64 / rate).sin() as f32).collect()
    }

    fn max_step(x: &[f32]) -> f32 {
        x.windows(2).map(|w| (w[1] - w[0]).abs()).fold(0.0, f32::max)
    }

    /// A deterministic noise source (xorshift), so the tests need no crate.
    fn noise(n: usize, seed: u64) -> Vec<f32> {
        let mut s = seed | 1;
        (0..n)
            .map(|_| {
                s ^= s << 13;
                s ^= s >> 7;
                s ^= s << 17;
                ((s >> 40) as f32 / (1u64 << 24) as f32) * 2.0 - 1.0
            })
            .collect()
    }

    #[test]
    fn samples_for_rounds_and_refuses_nonsense() {
        assert_eq!(samples_for(48000.0, 15.0), Some(720));
        assert_eq!(samples_for(16000.0, 15.0), Some(240));
        assert_eq!(samples_for(22050.0, 15.0), Some(331));
        assert_eq!(samples_for(48000.0, 0.0), Some(0));
        assert_eq!(samples_for(0.0, 15.0), None);
        assert_eq!(samples_for(48000.0, -1.0), None);
        assert_eq!(samples_for(f64::NAN, 15.0), None);
        assert_eq!(samples_for(48000.0, f64::INFINITY), None);
    }

    #[test]
    fn the_fade_begins_at_full_level_and_ends_in_silence() {
        let original = sine(4800, 48000.0, 220.0, 0.8);
        let mut x = original.clone();
        let r = fade_out(&mut x, 1000, 720, 0);
        assert_eq!(&x[..1000], &original[..1000]);
        assert_eq!(x[1000], original[1000]);
        assert_eq!(r, FadeReport { start: 1000, end: 1720, snapped: false, complete: true });
        assert!(x[1720..].iter().all(|v| *v == 0.0));
    }

    #[test]
    fn the_gain_never_rises() {
        let mut ones = vec![1.0f32; 2000];
        fade_out(&mut ones, 100, 720, 0);
        assert!(ones[100..].windows(2).all(|w| w[1] <= w[0]));
        assert_eq!(ones[100], 1.0);
        assert_eq!(*ones.last().unwrap(), 0.0);
    }

    #[test]
    fn no_step_is_larger_than_the_signals_own_plus_the_envelopes_slope() {
        for (name, original) in [
            ("sine", sine(9600, 48000.0, 997.0, 0.9)),
            ("low sine", sine(9600, 48000.0, 60.0, 0.9)),
            ("noise", noise(9600, 7)),
        ] {
            let peak = original.iter().fold(0.0f32, |m, v| m.max(v.abs()));
            for total in [48usize, 240, 720, 2400] {
                for snap in [0usize, total / 4, total] {
                    let mut x = original.clone();
                    let r = fade_out(&mut x, 3000, total, snap);
                    let bound = max_step(&original) + peak * std::f32::consts::PI / (2.0 * total as f32);
                    let got = max_step(&x[2999..]);
                    assert!(got <= bound * 1.0001, "{name} total={total} snap={snap}: step {got} > {bound}");
                    assert!(r.complete && x[r.end..].iter().all(|v| *v == 0.0));
                }
            }
        }
    }

    #[test]
    fn it_ends_on_a_zero_crossing_inside_its_tail() {
        // 100 Hz at 48 kHz crosses zero every 240 samples.
        let original = sine(4800, 48000.0, 100.0, 0.8);
        let mut x = original.clone();
        let r = fade_out(&mut x, 10, 720, 360);
        assert!(r.snapped && r.complete);
        assert!(r.end > 10 + 360 && r.end < 10 + 720, "ended at {}", r.end);
        // The signal changes sign exactly where the fade ended.
        assert!((original[r.end - 1] < 0.0) != (original[r.end] < 0.0) || original[r.end] == 0.0);
        assert!(x[r.end..].iter().all(|v| *v == 0.0));
    }

    #[test]
    fn a_signal_that_never_crosses_zero_fades_its_full_length() {
        let mut dc = vec![0.5f32; 2000];
        let r = fade_out(&mut dc, 0, 720, 720);
        assert_eq!(r, FadeReport { start: 0, end: 720, snapped: false, complete: true });
    }

    #[test]
    fn blocks_of_any_size_give_the_same_samples_as_one_buffer() {
        let original = noise(5000, 99);
        let mut whole = original.clone();
        let expected = fade_out(&mut whole, 0, 720, 180);
        for block in [1usize, 7, 64, 128, 512, 4096] {
            let mut pieces = original.clone();
            let mut fade = StopFade::new(720, 180);
            let mut end = None;
            for (n, chunk) in pieces.chunks_mut(block).enumerate() {
                let was_done = fade.finished();
                let carried = fade.process(chunk);
                if !was_done && fade.finished() && end.is_none() {
                    end = Some(n * block + carried);
                }
            }
            assert_eq!(pieces, whole, "block size {block}");
            assert_eq!(end, Some(expected.end), "block size {block}");
        }
    }

    #[test]
    fn a_buffer_shorter_than_the_fade_is_reported_incomplete() {
        let mut x = vec![0.5f32; 100];
        let r = fade_out(&mut x, 0, 720, 0);
        assert!(!r.complete);
        assert_eq!(r.end, 100);
        assert!(x[99] > 0.0 && x[99] < 0.5);
    }

    #[test]
    fn zero_length_is_a_cut_and_an_empty_buffer_is_nothing() {
        let mut x = vec![0.5f32; 10];
        let r = fade_out(&mut x, 4, 0, 0);
        assert_eq!(r, FadeReport { start: 4, end: 4, snapped: false, complete: true });
        assert_eq!(x, [0.5, 0.5, 0.5, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]);
        let mut empty: Vec<f32> = vec![];
        assert_eq!(fade_out(&mut empty, 5, 720, 0), FadeReport { start: 0, end: 0, snapped: false, complete: false });
    }

    #[test]
    fn what_is_not_a_number_is_never_played() {
        let mut x = vec![0.5f32; 800];
        x[3] = f32::NAN;
        x[4] = f32::INFINITY;
        x[790] = f32::NEG_INFINITY;
        fade_out(&mut x, 0, 720, 0);
        assert!(x.iter().all(|v| v.is_finite()));
        assert_eq!(x[790], 0.0);
    }

    #[test]
    fn a_start_past_the_end_changes_nothing() {
        let original = vec![0.25f32; 16];
        let mut x = original.clone();
        let r = fade_out(&mut x, 99, 8, 0);
        assert_eq!(x, original);
        assert_eq!((r.start, r.end, r.complete), (16, 16, false));
    }
}
