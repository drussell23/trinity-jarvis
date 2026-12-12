//! jarvis_dsp_core -- the arithmetic on PCM that JARVIS's Python does itself.
//!
//! On the Mac, capture, chunking, recognition, word timing and playback live
//! in the audio daemon (`JARVIS-Apple/JARVISKit`, Swift). What reaches Python
//! is whole utterances as float32 PCM, and -- on a host where the daemon does
//! not own the audio -- the playback ring an output callback reads from.
//! Those are what this crate serves:
//!
//!   * [`level`]: an utterance's active speech level, the gain to a target,
//!     and 16-bit PCM from it (the voiceprint's audio, every turn);
//!   * [`fade`]: the stop fade -- playback ends in silence without a click;
//!   * [`ring`]: the playback ring -- no lock between the thread that writes
//!     and the callback that reads, and a stop that fades.
//!
//! The DSP is plain Rust in those modules (`cargo test` runs it without
//! Python). This file is only the Python face: every function borrows the
//! NumPy array it is given -- nothing is copied in, and the one array ever
//! allocated is `to_pcm16`'s result. The classes hold no Python object, so
//! the garbage collector has nothing of theirs to follow, and each is safe to
//! call from any thread: [`PcmRing`]'s two sides never wait on each other, and
//! entering one side from two threads at once is refused, never a data race.
//!
//! No setting lives here. Every duration, level and bar is an argument; the
//! Python that calls (`backend/audio/dsp_core.py`) reads them from JARVIS's
//! configuration.

pub mod fade;
pub mod level;
pub mod ring;

use std::sync::Mutex;

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadwriteArray1};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;

/// Bumped when a function's meaning or signature changes: the Python side
/// refuses a build it was not written for.
pub const ABI: u32 = 1;

fn read_only<'a>(samples: &'a PyReadonlyArray1<'_, f32>) -> PyResult<&'a [f32]> {
    samples
        .as_slice()
        .map_err(|_| PyValueError::new_err("the samples must be one contiguous float32 array"))
}

fn writable<'a>(samples: &'a mut PyReadwriteArray1<'_, f32>) -> PyResult<&'a mut [f32]> {
    samples
        .as_slice_mut()
        .map_err(|_| PyValueError::new_err("the samples must be one contiguous, writable float32 array"))
}

fn level_params(frame: usize, floor_quantile: f64, margin_db: f64, min_floor_energy: f64) -> PyResult<level::LevelParams> {
    if frame == 0 {
        return Err(PyValueError::new_err("frame must be at least 1 sample"));
    }
    if !(floor_quantile.is_finite() && margin_db.is_finite() && min_floor_energy.is_finite()) {
        return Err(PyValueError::new_err("the level's bars must be finite numbers"));
    }
    Ok(level::LevelParams { frame, floor_quantile, margin_db, min_floor_energy })
}

/// How many samples `ms` milliseconds are at `sample_rate` (rounded).
#[pyfunction]
fn samples_for(sample_rate: f64, ms: f64) -> PyResult<usize> {
    fade::samples_for(sample_rate, ms)
        .ok_or_else(|| PyValueError::new_err("the sample rate must be positive and the duration not negative"))
}

/// Fade `samples` out in place from `start` over `fade` samples, ending early
/// on a zero crossing inside the last `snap`; the rest becomes silence.
/// Returns (start, end, snapped, complete): `end` is the first silent sample,
/// `complete` false when the array ended before the fade did.
#[pyfunction]
fn fade_out(mut samples: PyReadwriteArray1<'_, f32>, start: usize, fade: usize, snap: usize) -> PyResult<(usize, usize, bool, bool)> {
    let r = fade::fade_out(writable(&mut samples)?, start, fade, snap);
    Ok((r.start, r.end, r.snapped, r.complete))
}

/// A stop fade carried across the successive blocks of an output callback.
#[pyclass(frozen, module = "jarvis_dsp_core")]
struct StopFade {
    inner: Mutex<fade::StopFade>,
}

#[pymethods]
impl StopFade {
    #[new]
    fn new(fade: usize, snap: usize) -> Self {
        Self { inner: Mutex::new(fade::StopFade::new(fade, snap)) }
    }

    /// Fade the next block in place; returns how many of its samples still
    /// carry signal (the rest are silence).
    fn process(&self, mut block: PyReadwriteArray1<'_, f32>) -> PyResult<usize> {
        let mut fade = self.inner.try_lock().map_err(|_| PyRuntimeError::new_err("the fade is in use by another thread"))?;
        Ok(fade.process(writable(&mut block)?))
    }

    #[getter]
    fn finished(&self) -> bool {
        self.inner.lock().map(|f| f.finished()).unwrap_or(true)
    }

    #[getter]
    fn snapped(&self) -> bool {
        self.inner.lock().map(|f| f.snapped()).unwrap_or(false)
    }

    #[getter]
    fn position(&self) -> usize {
        self.inner.lock().map(|f| f.position()).unwrap_or(0)
    }
}

/// Measure `samples`: (active RMS, peak, floor energy, frames, active frames).
#[pyfunction]
fn measure_level(
    samples: PyReadonlyArray1<'_, f32>,
    frame: usize,
    floor_quantile: f64,
    margin_db: f64,
    min_floor_energy: f64,
) -> PyResult<(f64, f64, f64, usize, usize)> {
    let p = level_params(frame, floor_quantile, margin_db, min_floor_energy)?;
    let l = level::measure(read_only(&samples)?, &p);
    Ok((l.active_rms, l.peak, l.floor_energy, l.frames, l.active_frames))
}

/// The gain that brings the active speech level of `samples` to `target`
/// (linear full scale) with the peak held under `headroom`; 1.0 when there is
/// nothing to measure.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn level_gain(
    samples: PyReadonlyArray1<'_, f32>,
    frame: usize,
    floor_quantile: f64,
    margin_db: f64,
    min_floor_energy: f64,
    target: f64,
    headroom: f64,
) -> PyResult<f64> {
    if !(target.is_finite() && headroom.is_finite()) || target <= 0.0 || headroom <= 0.0 {
        return Err(PyValueError::new_err("target and headroom must be positive numbers"));
    }
    let p = level_params(frame, floor_quantile, margin_db, min_floor_energy)?;
    Ok(level::gain_for(&level::measure(read_only(&samples)?, &p), target, headroom))
}

/// `samples * gain` as 16-bit PCM, held to full scale (truncated toward
/// zero). Returns (the int16 array, how many samples had to be held).
#[pyfunction]
fn to_pcm16<'py>(py: Python<'py>, samples: PyReadonlyArray1<'py, f32>, gain: f64) -> PyResult<(Bound<'py, PyArray1<i16>>, usize)> {
    if !gain.is_finite() {
        return Err(PyValueError::new_err("the gain must be a finite number"));
    }
    let x = read_only(&samples)?;
    let mut out = vec![0i16; x.len()];
    let held = level::to_pcm16(x, gain, &mut out);
    Ok((out.into_pyarray(py), held))
}

/// The playback ring: one thread writes, an output callback reads.
#[pyclass(frozen, module = "jarvis_dsp_core")]
struct PcmRing {
    inner: ring::PcmRing,
}

fn busy(b: ring::Busy) -> PyErr {
    PyRuntimeError::new_err(b.0)
}

#[pymethods]
impl PcmRing {
    #[new]
    fn new(capacity: usize) -> PyResult<Self> {
        if capacity == 0 {
            return Err(PyValueError::new_err("the ring must hold at least one sample"));
        }
        Ok(Self { inner: ring::PcmRing::new(capacity) })
    }

    /// Write as much of `samples` as fits; returns how many were written.
    fn write(&self, samples: PyReadonlyArray1<'_, f32>) -> PyResult<usize> {
        self.inner.write(read_only(&samples)?).map_err(busy)
    }

    /// Fill `out` from the ring; returns how many samples came from it. With
    /// `pad` the rest of `out` is silence.
    #[pyo3(signature = (out, pad = true))]
    fn read(&self, mut out: PyReadwriteArray1<'_, f32>, pad: bool) -> PyResult<usize> {
        self.inner.read(writable(&mut out)?, pad).map_err(busy)
    }

    /// Copy queued samples into `out` without consuming them; returns how many.
    fn peek(&self, mut out: PyReadwriteArray1<'_, f32>) -> PyResult<usize> {
        Ok(self.inner.peek(writable(&mut out)?))
    }

    /// The last `len(out)` samples the reader consumed, oldest first.
    fn last_read(&self, mut out: PyReadwriteArray1<'_, f32>) -> PyResult<()> {
        self.inner.last_read(writable(&mut out)?);
        Ok(())
    }

    /// Stop what is queued: at most `fade` more samples of it are played,
    /// faded to silence. Returns how many queued samples are cut short.
    #[pyo3(signature = (fade = 0, snap = 0))]
    fn flush(&self, fade: usize, snap: usize) -> usize {
        self.inner.flush(fade, snap)
    }

    #[getter]
    fn capacity(&self) -> usize {
        self.inner.capacity()
    }

    #[getter]
    fn available(&self) -> usize {
        self.inner.available()
    }

    #[getter]
    fn free(&self) -> usize {
        self.inner.free()
    }

    /// Samples that did not fit and were not written.
    #[getter]
    fn refused(&self) -> u64 {
        self.inner.refused()
    }

    /// Samples a read asked for and the ring did not have.
    #[getter]
    fn starved(&self) -> u64 {
        self.inner.starved()
    }
}

/// JARVIS's audio DSP core (Rust).
#[pymodule(name = "jarvis_dsp_core")]
mod python_module {
    use super::*;

    #[pymodule_export]
    use super::{fade_out, level_gain, measure_level, samples_for, to_pcm16, PcmRing, StopFade};

    #[pymodule_init]
    fn init(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add("ABI", ABI)?;
        m.add("__version__", env!("CARGO_PKG_VERSION"))?;
        Ok(())
    }
}
