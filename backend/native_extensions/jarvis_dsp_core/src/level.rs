//! The active speech level of an utterance, and the gain that brings it to a target.
//!
//! This is `backend/audio/mac_voice_loop.py::active_level_gain` (ITU-T P.56's
//! idea: measure the level of the speech, not of the pauses) with the same
//! arithmetic in the same order, in f64 -- the Python function is the
//! reference, and the two are held equal by `tests/audio/test_dsp_core.py`.
//! Every figure the Python reads from its configuration arrives here as a
//! parameter; this file holds no setting.
//!
//!   * frame energy: mean square over consecutive whole frames;
//!   * noise floor: the frame energy at `floor_quantile` of the sorted energies;
//!   * active frames: those more than `margin_db` above the floor (all of them
//!     when none is);
//!   * level: RMS over the active frames;
//!   * gain: `target / level`, held so the peak stays under `headroom`.

/// What the measurement reads its bars from.
#[derive(Debug, Clone, Copy)]
pub struct LevelParams {
    /// Samples per frame (at least 1).
    pub frame: usize,
    /// Where in the sorted frame energies the noise floor sits (0..1).
    pub floor_quantile: f64,
    /// How far above the floor a frame must be to count as speech, in dB.
    pub margin_db: f64,
    /// The smallest floor energy reckoned with (a digital-silence floor is not zero).
    pub min_floor_energy: f64,
}

/// What was measured.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Level {
    /// RMS over the active frames; 0.0 when there was less than one frame.
    pub active_rms: f64,
    /// The largest absolute sample.
    pub peak: f64,
    /// The noise floor's energy.
    pub floor_energy: f64,
    pub frames: usize,
    pub active_frames: usize,
}

/// Measure `x`. Samples that are not finite count as silence.
pub fn measure(x: &[f32], p: &LevelParams) -> Level {
    let frame = p.frame.max(1);
    let mut peak = 0.0f64;
    for v in x {
        let a = if v.is_finite() { (*v as f64).abs() } else { 0.0 };
        if a > peak {
            peak = a;
        }
    }
    let mut energies: Vec<f64> = Vec::with_capacity(x.len() / frame);
    for chunk in x.chunks_exact(frame) {
        let mut e = 0.0f64;
        for v in chunk {
            let s = if v.is_finite() { *v as f64 } else { 0.0 };
            e += s * s;
        }
        energies.push(e / frame as f64);
    }
    if energies.is_empty() {
        return Level { active_rms: 0.0, peak, floor_energy: 0.0, frames: 0, active_frames: 0 };
    }
    let mut sorted = energies.clone();
    sorted.sort_by(|a, b| a.total_cmp(b));
    let q = if p.floor_quantile.is_finite() { p.floor_quantile.clamp(0.0, 1.0) } else { 0.0 };
    let rank = ((sorted.len() as f64 * q).floor() as usize).min(sorted.len() - 1);
    let floor = sorted[rank];
    let bar = floor.max(p.min_floor_energy) * 10f64.powf(p.margin_db / 10.0);
    let (mut sum, mut n) = (0.0f64, 0usize);
    for e in &energies {
        if *e > bar {
            sum += *e;
            n += 1;
        }
    }
    if n == 0 {
        sum = energies.iter().sum();
        n = energies.len();
    }
    Level { active_rms: (sum / n as f64).sqrt(), peak, floor_energy: floor, frames: energies.len(), active_frames: n }
}

/// The gain that brings `level` to `target` (linear full scale), held so the
/// peak stays under `headroom`. 1.0 when there is nothing to measure.
pub fn gain_for(level: &Level, target: f64, headroom: f64) -> f64 {
    if level.frames == 0 || level.active_rms <= 0.0 || !level.active_rms.is_finite() {
        return 1.0;
    }
    let peak = if level.peak > 0.0 { level.peak } else { 1.0 };
    (target / level.active_rms).min(headroom / peak)
}

/// `x * gain`, held to full scale, as 16-bit PCM: `out[i]` for each `x[i]`
/// (the shorter of the two decides how many). Truncation toward zero, as
/// Python's `int()` does it. Returns how many samples had to be held.
pub fn to_pcm16(x: &[f32], gain: f64, out: &mut [i16]) -> usize {
    let mut held = 0usize;
    for (o, v) in out.iter_mut().zip(x.iter()) {
        let s = if v.is_finite() { *v as f64 * gain } else { 0.0 };
        let c = s.clamp(-1.0, 1.0);
        if c != s {
            held += 1;
        }
        *o = (c * 32767.0) as i16;
    }
    held
}

#[cfg(test)]
mod tests {
    use super::*;

    const P: LevelParams = LevelParams { frame: 160, floor_quantile: 0.2, margin_db: 15.9, min_floor_energy: 1e-20 };

    fn tone(n: usize, amp: f32) -> Vec<f32> {
        (0..n).map(|i| amp * (2.0 * std::f64::consts::PI * 200.0 * i as f64 / 16000.0).sin() as f32).collect()
    }

    #[test]
    fn speech_between_pauses_is_measured_without_the_pauses() {
        // 1 s of near-silence, 1 s of tone at 0.1, 1 s of near-silence.
        let mut x = tone(16000, 0.0001);
        x.extend(tone(16000, 0.1));
        x.extend(tone(16000, 0.0001));
        let level = measure(&x, &P);
        assert_eq!(level.frames, 300);
        assert_eq!(level.active_frames, 100);
        assert!((level.active_rms - 0.1 / 2f64.sqrt()).abs() < 1e-4, "{}", level.active_rms);
        assert!((level.peak - 0.1).abs() < 1e-6);
    }

    #[test]
    fn a_steady_signal_counts_whole() {
        let level = measure(&tone(16000, 0.05), &P);
        assert_eq!(level.active_frames, level.frames);
    }

    #[test]
    fn less_than_a_frame_is_nothing_to_measure() {
        let level = measure(&[0.5f32; 100], &P);
        assert_eq!((level.frames, level.active_rms), (0, 0.0));
        assert_eq!(gain_for(&level, 0.05, 0.98), 1.0);
        assert_eq!(gain_for(&measure(&[], &P), 0.05, 0.98), 1.0);
        assert_eq!(gain_for(&measure(&[0.0f32; 1600], &P), 0.05, 0.98), 1.0);
    }

    #[test]
    fn the_gain_reaches_the_target_and_never_clips() {
        let level = measure(&tone(16000, 0.01), &P);
        let g = gain_for(&level, 10f64.powf(-26.0 / 20.0), 0.98);
        assert!((level.active_rms * g - 10f64.powf(-26.0 / 20.0)).abs() < 1e-9);
        // A loud click in a quiet signal: the peak decides.
        let mut x = tone(16000, 0.01);
        x[5000] = 0.5;
        let level = measure(&x, &P);
        let g = gain_for(&level, 10f64.powf(-26.0 / 20.0), 0.98);
        assert!((g - 0.98 / level.peak).abs() < 1e-12 && level.peak * g <= 0.98 + 1e-12);
    }

    #[test]
    fn pcm16_truncates_toward_zero_and_holds_to_full_scale() {
        let x = [0.0f32, 0.5, -0.5, 1.0, -1.0, 2.0, -2.0, f32::NAN, 0.00002];
        let mut out = [7i16; 9];
        let held = to_pcm16(&x, 1.0, &mut out);
        assert_eq!(out, [0, 16383, -16383, 32767, -32767, 32767, -32767, 0, 0]);
        assert_eq!(held, 2);
        let mut short = [0i16; 2];
        to_pcm16(&x, 2.0, &mut short);
        assert_eq!(short, [0, 32767]);
    }

    #[test]
    fn samples_that_are_not_numbers_are_silence() {
        let mut x = tone(1600, 0.1);
        x[10] = f32::NAN;
        x[11] = f32::INFINITY;
        let level = measure(&x, &P);
        assert!(level.active_rms.is_finite() && level.peak.is_finite() && level.peak <= 0.1 + 1e-6);
    }
}
