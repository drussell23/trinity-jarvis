//! A playback ring: one thread writes PCM, an output callback reads it, and
//! neither ever waits for the other.
//!
//! Positions are running totals (`written`, `read`), each changed by exactly
//! one side; a sample lives in an `AtomicU32` (its f32 bits). There is no
//! `unsafe` here and no lock on either path: a write or a read is a bounded
//! number of plain loads and stores, so the output callback can never be held
//! up by the thread that feeds it -- the Python ring this serves
//! (`backend/audio/playback_ring_buffer.py`) took a `threading.Lock` in the
//! callback.
//!
//! The ring holds twice the samples it is asked to queue. Stopped audio keeps
//! its place until the reader has played the tail before it (a ring is given
//! back in order), and the thread that stopped it must be able to queue the
//! next line AT ONCE, not after the callback's next block: the second half is
//! where that line goes. What may be queued is still `capacity`; the spare
//! half only ever holds audio that will be skipped.
//!
//! Stopping what is queued (a barge-in) is asked for by the control thread
//! and carried out by the reader ([`PcmRing::flush`]): only the reader moves
//! `read`, so a stop cannot race the callback and lose. The reader plays a
//! short faded tail of what was queued ([`crate::fade::StopFade`]) and then
//! skips to whatever was written after the stop -- so the voice ends in
//! silence instead of at whatever value its last sample happened to hold.

use std::sync::atomic::{AtomicU32, AtomicU64, Ordering};
use std::sync::{Mutex, TryLockError};

use crate::fade::StopFade;

/// A side of the ring was entered by two threads at once.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Busy(pub &'static str);

/// What only the reader touches.
#[derive(Debug)]
struct ReaderState {
    /// The stop request last acted on.
    epoch: u64,
    /// The fade of that stop, while its tail is still being played.
    fade: Option<Fading>,
}

#[derive(Debug)]
struct Fading {
    fade: StopFade,
    /// Where reading goes on once the tail has been played.
    target: u64,
    /// Where the faded tail ends (at most `target`).
    tail_end: u64,
}

pub struct PcmRing {
    /// How many samples may be queued to be played.
    capacity: usize,
    /// `2 * capacity` places (see the module's notes).
    slots: Box<[AtomicU32]>,
    written: AtomicU64,
    read: AtomicU64,
    /// Samples that did not fit and were not written.
    refused: AtomicU64,
    /// Samples a read asked for and the ring did not have.
    starved: AtomicU64,
    // A stop request: written by the control thread, `epoch` last.
    flush_target: AtomicU64,
    flush_fade: AtomicU64,
    flush_snap: AtomicU64,
    flush_epoch: AtomicU64,
    // What the reader has done about it, for `available`: the request acted
    // on, and the stretch of stopped audio it will skip (`skip_to > skip_from`
    // while a tail is being played).
    acted_epoch: AtomicU64,
    skip_from: AtomicU64,
    skip_to: AtomicU64,
    writer: Mutex<()>,
    reader: Mutex<ReaderState>,
}

impl PcmRing {
    /// A ring holding up to `capacity` samples (at least 1).
    pub fn new(capacity: usize) -> Self {
        let capacity = capacity.max(1);
        Self {
            capacity,
            slots: (0..capacity.saturating_mul(2)).map(|_| AtomicU32::new(0)).collect(),
            written: AtomicU64::new(0),
            read: AtomicU64::new(0),
            refused: AtomicU64::new(0),
            starved: AtomicU64::new(0),
            flush_target: AtomicU64::new(0),
            flush_fade: AtomicU64::new(0),
            flush_snap: AtomicU64::new(0),
            flush_epoch: AtomicU64::new(0),
            acted_epoch: AtomicU64::new(0),
            skip_from: AtomicU64::new(0),
            skip_to: AtomicU64::new(0),
            writer: Mutex::new(()),
            reader: Mutex::new(ReaderState { epoch: 0, fade: None }),
        }
    }

    pub fn capacity(&self) -> usize {
        self.capacity
    }

    #[inline]
    fn slot(&self, total: u64) -> &AtomicU32 {
        &self.slots[(total % self.slots.len() as u64) as usize]
    }

    /// Samples queued that will still be played: after a stop, only its faded
    /// tail and what was written since -- whether or not the reader has got
    /// to the stop yet.
    pub fn available(&self) -> usize {
        let w = self.written.load(Ordering::Acquire);
        let r = self.read.load(Ordering::Acquire).min(w);
        let (from, to) = (self.skip_from.load(Ordering::Acquire), self.skip_to.load(Ordering::Acquire));
        let fading = to > from && from >= r;
        let mut skipped = if fading { to.min(w) - from.min(w) } else { 0 };
        let (epoch, target, fade, _) = self.flush_request();
        if epoch != self.acted_epoch.load(Ordering::Acquire) {
            let target = target.min(w);
            if fading {
                skipped = skipped.max(target.max(from) - from);
            } else if target > r {
                skipped = (target - r) - (fade as u64).min(target - r);
            }
        }
        ((w - r) - skipped.min(w - r)) as usize
    }

    /// Samples queued and not yet read, played or not (what occupies the ring).
    fn occupied(&self) -> usize {
        let w = self.written.load(Ordering::Acquire);
        (w - self.read.load(Ordering::Acquire).min(w)) as usize
    }

    /// Samples that can be written now: what may still be queued to be
    /// played, and never more than there are places not holding unread audio
    /// (stopped audio included, until the reader has passed it).
    pub fn free(&self) -> usize {
        let queued = self.available().min(self.capacity);
        (self.capacity - queued).min(self.slots.len() - self.occupied().min(self.slots.len()))
    }

    pub fn refused(&self) -> u64 {
        self.refused.load(Ordering::Relaxed)
    }

    pub fn starved(&self) -> u64 {
        self.starved.load(Ordering::Relaxed)
    }

    /// Write as much of `samples` as fits; returns how many were written. What
    /// does not fit is refused (and counted), never written over audio that
    /// has not been played.
    pub fn write(&self, samples: &[f32]) -> Result<usize, Busy> {
        let _side = side(&self.writer, "two threads are writing to the ring")?;
        let w = self.written.load(Ordering::Relaxed);
        let n = samples.len().min(self.free());
        for (i, v) in samples[..n].iter().enumerate() {
            self.slot(w + i as u64).store(v.to_bits(), Ordering::Relaxed);
        }
        self.written.store(w + n as u64, Ordering::Release);
        if n < samples.len() {
            self.refused.fetch_add((samples.len() - n) as u64, Ordering::Relaxed);
        }
        Ok(n)
    }

    /// Ask for everything queued so far to stop: the reader plays at most
    /// `fade` more samples of it, faded to silence (ending early on a zero
    /// crossing inside the last `snap`), then goes on with what is written
    /// after this call. Returns how many queued samples will not be played in
    /// full. Called by the thread that controls playback, never by the reader.
    pub fn flush(&self, fade: usize, snap: usize) -> usize {
        let target = self.written.load(Ordering::Acquire);
        let pending = (target - self.read.load(Ordering::Acquire).min(target)) as usize;
        self.flush_target.store(target, Ordering::Relaxed);
        self.flush_fade.store(fade as u64, Ordering::Relaxed);
        self.flush_snap.store(snap as u64, Ordering::Relaxed);
        self.flush_epoch.fetch_add(1, Ordering::Release);
        pending
    }

    /// The stop request as it stands, read whole (retried while it changes).
    fn flush_request(&self) -> (u64, u64, usize, usize) {
        loop {
            let epoch = self.flush_epoch.load(Ordering::Acquire);
            let target = self.flush_target.load(Ordering::Relaxed);
            let fade = self.flush_fade.load(Ordering::Relaxed) as usize;
            let snap = self.flush_snap.load(Ordering::Relaxed) as usize;
            if self.flush_epoch.load(Ordering::Acquire) == epoch {
                return (epoch, target, fade, snap);
            }
        }
    }

    /// Fill `out` from the ring; returns how many samples came from it. When
    /// `pad`, the rest of `out` is silence (an output callback must hand the
    /// device a whole block); otherwise it is left as it was.
    pub fn read(&self, out: &mut [f32], pad: bool) -> Result<usize, Busy> {
        let mut state = side(&self.reader, "two threads are reading from the ring")?;
        let w = self.written.load(Ordering::Acquire);
        let mut r = self.read.load(Ordering::Relaxed);
        let (epoch, target, fade, snap) = self.flush_request();
        if epoch != state.epoch {
            state.epoch = epoch;
            let target = target.min(w);
            match state.fade.as_mut() {
                // Already fading: that fade ends this audio too. Beginning
                // another would raise the level again mid-fade.
                Some(f) => f.target = f.target.max(target),
                None if target > r => {
                    let tail = (fade as u64).min(target - r);
                    state.fade = Some(Fading { fade: StopFade::new(tail as usize, snap), target, tail_end: r + tail });
                }
                None => {}
            }
            if let Some(f) = state.fade.as_ref() {
                self.skip_from.store(f.tail_end, Ordering::Release);
                self.skip_to.store(f.target, Ordering::Release);
            }
            self.acted_epoch.store(epoch, Ordering::Release);
        }
        let mut filled = 0usize;
        if let Some(f) = state.fade.as_mut() {
            let n = ((f.tail_end - r.min(f.tail_end)) as usize).min(out.len());
            for (i, slot) in out[..n].iter_mut().enumerate() {
                *slot = f32::from_bits(self.slot(r + i as u64).load(Ordering::Relaxed));
            }
            f.fade.process(&mut out[..n]);
            r += n as u64;
            filled = n;
            if r >= f.tail_end || f.fade.finished() {
                // The tail is played (or ended on a zero crossing): what is
                // left of the stopped audio is skipped, and what was faded
                // away inside this block is already silence.
                r = f.target.max(r);
                state.fade = None;
                self.skip_to.store(0, Ordering::Release);
                self.skip_from.store(0, Ordering::Release);
            }
        }
        let n = ((w - r.min(w)) as usize).min(out.len() - filled);
        for (i, slot) in out[filled..filled + n].iter_mut().enumerate() {
            *slot = f32::from_bits(self.slot(r + i as u64).load(Ordering::Relaxed));
        }
        r += n as u64;
        filled += n;
        self.read.store(r, Ordering::Release);
        drop(state);
        if filled < out.len() {
            self.starved.fetch_add((out.len() - filled) as u64, Ordering::Relaxed);
            if pad {
                out[filled..].fill(0.0);
            }
        }
        Ok(filled)
    }

    /// Copy up to `out.len()` queued samples without consuming them; returns how many.
    pub fn peek(&self, out: &mut [f32]) -> usize {
        let w = self.written.load(Ordering::Acquire);
        let r = self.read.load(Ordering::Acquire).min(w);
        let n = ((w - r) as usize).min(out.len());
        for (i, slot) in out[..n].iter_mut().enumerate() {
            *slot = f32::from_bits(self.slot(r + i as u64).load(Ordering::Relaxed));
        }
        n
    }

    /// The last `out.len()` samples the reader consumed, oldest first (an echo
    /// canceller's reference). Where there is no such sample -- before the
    /// first read, or one since written over -- silence.
    pub fn last_read(&self, out: &mut [f32]) {
        let r = self.read.load(Ordering::Acquire);
        let w = self.written.load(Ordering::Acquire);
        let cap = self.slots.len() as u64;
        let n = out.len() as u64;
        for (i, slot) in out.iter_mut().enumerate() {
            // The sample's running index, when there is one.
            let total = (r + i as u64).checked_sub(n);
            *slot = match total {
                Some(t) if t + cap >= w => f32::from_bits(self.slot(t).load(Ordering::Relaxed)),
                _ => 0.0,
            };
        }
    }
}

fn side<'a, T>(lock: &'a Mutex<T>, why: &'static str) -> Result<std::sync::MutexGuard<'a, T>, Busy> {
    match lock.try_lock() {
        Ok(guard) => Ok(guard),
        // A panic on this side earlier left nothing half-done that matters:
        // positions are stored last. Take the side back.
        Err(TryLockError::Poisoned(p)) => Ok(p.into_inner()),
        Err(TryLockError::WouldBlock) => Err(Busy(why)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    fn ramp(from: usize, n: usize) -> Vec<f32> {
        (from..from + n).map(|i| i as f32).collect()
    }

    #[test]
    fn what_is_written_is_read_in_order_across_the_wrap() {
        let ring = PcmRing::new(8);
        let mut out = [0.0f32; 5];
        let mut next = 0usize;
        for round in 0..20 {
            assert_eq!(ring.write(&ramp(round * 5, 5)).unwrap(), 5);
            assert_eq!(ring.read(&mut out, true).unwrap(), 5);
            for v in out {
                assert_eq!(v, next as f32);
                next += 1;
            }
        }
        assert_eq!((ring.available(), ring.free()), (0, 8));
    }

    #[test]
    fn a_full_ring_refuses_and_counts_instead_of_overwriting() {
        let ring = PcmRing::new(4);
        assert_eq!(ring.write(&ramp(0, 6)).unwrap(), 4);
        assert_eq!(ring.refused(), 2);
        assert_eq!(ring.write(&[9.0]).unwrap(), 0);
        let mut out = [0.0f32; 4];
        ring.read(&mut out, true).unwrap();
        assert_eq!(out, [0.0, 1.0, 2.0, 3.0]);
    }

    #[test]
    fn an_empty_ring_pads_with_silence_or_leaves_the_block_alone() {
        let ring = PcmRing::new(8);
        ring.write(&[1.0, 2.0]).unwrap();
        let mut out = [7.0f32; 4];
        assert_eq!(ring.read(&mut out, true).unwrap(), 2);
        assert_eq!(out, [1.0, 2.0, 0.0, 0.0]);
        assert_eq!(ring.starved(), 2);
        let mut out = [7.0f32; 3];
        assert_eq!(ring.read(&mut out, false).unwrap(), 0);
        assert_eq!(out, [7.0, 7.0, 7.0]);
    }

    #[test]
    fn peek_and_last_read_do_not_consume() {
        let ring = PcmRing::new(8);
        ring.write(&ramp(1, 6)).unwrap();
        let mut seen = [0.0f32; 3];
        assert_eq!(ring.peek(&mut seen), 3);
        assert_eq!(seen, [1.0, 2.0, 3.0]);
        assert_eq!(ring.available(), 6);
        let mut out = [0.0f32; 4];
        ring.read(&mut out, true).unwrap();
        let mut last = [9.0f32; 6];
        ring.last_read(&mut last);
        assert_eq!(last, [0.0, 0.0, 1.0, 2.0, 3.0, 4.0]);
        // Written over since (the ring has 16 places: the 17th sample written
        // lands where the first was): silence there, never newer audio in an
        // older place.
        ring.write(&ramp(7, 6)).unwrap();
        let mut rest = [0.0f32; 8];
        assert_eq!(ring.read(&mut rest, true).unwrap(), 8);
        assert_eq!(ring.write(&ramp(13, 8)).unwrap(), 8);
        let mut last = [9.0f32; 12];
        ring.last_read(&mut last);
        assert_eq!(last, [0.0, 0.0, 0.0, 0.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0]);
    }

    #[test]
    fn a_stop_fades_a_tail_then_skips_to_what_was_written_after_it() {
        let ring = PcmRing::new(4096);
        ring.write(&[0.5f32; 2000]).unwrap();
        let mut out = [0.0f32; 100];
        ring.read(&mut out, true).unwrap();
        assert_eq!(ring.flush(240, 0), 1900);
        ring.write(&[0.25f32; 300]).unwrap();
        let mut out = vec![9.0f32; 600];
        assert_eq!(ring.read(&mut out, true).unwrap(), 540);
        assert_eq!(out[0], 0.5);
        assert!(out[..240].windows(2).all(|w| w[1] <= w[0]));
        assert!(out[239] > 0.0 && out[239] < 0.001);
        assert!(out[240..540].iter().all(|v| *v == 0.25));
        assert!(out[540..].iter().all(|v| *v == 0.0));
        assert_eq!(ring.available(), 0);
    }

    #[test]
    fn a_stop_spans_blocks_and_gives_the_same_samples() {
        let whole = {
            let ring = PcmRing::new(4096);
            ring.write(&[0.5f32; 2000]).unwrap();
            ring.flush(240, 0);
            let mut out = vec![0.0f32; 400];
            ring.read(&mut out, true).unwrap();
            out
        };
        for block in [1usize, 32, 64, 128, 239, 240] {
            let ring = PcmRing::new(4096);
            ring.write(&[0.5f32; 2000]).unwrap();
            ring.flush(240, 0);
            let mut out = vec![0.0f32; 400];
            for chunk in out.chunks_mut(block) {
                ring.read(chunk, true).unwrap();
            }
            assert_eq!(out, whole, "block size {block}");
            assert_eq!(ring.available(), 0);
        }
    }

    #[test]
    fn a_stop_with_less_queued_than_the_fade_still_ends_in_silence() {
        let ring = PcmRing::new(1024);
        ring.write(&[0.5f32; 50]).unwrap();
        ring.flush(240, 0);
        let mut out = vec![9.0f32; 80];
        assert_eq!(ring.read(&mut out, true).unwrap(), 50);
        assert_eq!(out[0], 0.5);
        assert!(out[49] < 0.01);
        assert!(out[50..].iter().all(|v| *v == 0.0));
    }

    #[test]
    fn a_stop_with_no_fade_is_a_cut_and_a_stop_of_nothing_is_nothing() {
        let ring = PcmRing::new(1024);
        ring.write(&[0.5f32; 500]).unwrap();
        assert_eq!(ring.flush(0, 0), 500);
        ring.write(&[0.125]).unwrap();
        let mut out = [9.0f32; 3];
        assert_eq!(ring.read(&mut out, true).unwrap(), 1);
        assert_eq!(out, [0.125, 0.0, 0.0]);
        assert_eq!(ring.flush(240, 0), 0);
        ring.write(&[0.5, 0.5]).unwrap();
        let mut out = [9.0f32; 2];
        ring.read(&mut out, true).unwrap();
        assert_eq!(out, [0.5, 0.5]);
    }

    #[test]
    fn a_second_stop_during_a_fade_goes_on_with_that_fade() {
        let ring = PcmRing::new(4096);
        ring.write(&[0.5f32; 1000]).unwrap();
        ring.flush(240, 0);
        let mut first = [0.0f32; 100];
        ring.read(&mut first, true).unwrap();
        ring.write(&[0.5f32; 1000]).unwrap();
        ring.flush(240, 0);
        ring.write(&[0.75]).unwrap();
        assert_eq!(ring.available(), 141);
        let mut rest = vec![9.0f32; 400];
        assert_eq!(ring.read(&mut rest, true).unwrap(), 141);
        let tail: Vec<f32> = first.iter().chain(rest[..140].iter()).copied().collect();
        assert!(tail.windows(2).all(|w| w[1] <= w[0]), "the level rose again mid-fade");
        assert_eq!(rest[140], 0.75);
        assert!(rest[141..].iter().all(|v| *v == 0.0));
        assert_eq!(ring.available(), 0);
    }

    #[test]
    fn available_is_what_will_still_be_played() {
        let ring = PcmRing::new(4096);
        ring.write(&[0.5f32; 2000]).unwrap();
        assert_eq!(ring.available(), 2000);
        ring.flush(240, 0);
        // The next line can be queued at once: only the tail still counts.
        assert_eq!((ring.available(), ring.free()), (240, 4096 - 240));
        ring.write(&[0.5f32; 10]).unwrap();
        assert_eq!(ring.available(), 250);
        let mut out = [0.0f32; 100];
        ring.read(&mut out, true).unwrap();
        assert_eq!(ring.available(), 150);
        let mut out = [0.0f32; 200];
        assert_eq!(ring.read(&mut out, true).unwrap(), 150);
        assert_eq!((ring.available(), ring.free()), (0, 4096));
    }

    #[test]
    fn a_full_ring_that_is_stopped_takes_the_next_line_at_once() {
        let ring = PcmRing::new(1000);
        assert_eq!(ring.write(&[0.5f32; 1000]).unwrap(), 1000);
        assert_eq!(ring.free(), 0);
        ring.flush(0, 0);
        assert_eq!((ring.available(), ring.free()), (0, 1000));          // no read has happened yet
        assert_eq!(ring.write(&[0.25f32; 1000]).unwrap(), 1000);
        let mut out = [9.0f32; 1000];
        assert_eq!(ring.read(&mut out, true).unwrap(), 1000);
        assert!(out.iter().all(|v| *v == 0.25));                         // none of the stopped audio
        // Stopped again and again with no reader: never more than there are places.
        for _ in 0..5 {
            ring.write(&[0.5f32; 1000]).unwrap();
            ring.flush(0, 0);
        }
        assert!(ring.free() <= 1000);
        let mut drain = [9.0f32; 64];
        assert_eq!(ring.read(&mut drain, true).unwrap(), 0);
        assert_eq!(ring.free(), 1000);
    }

    #[test]
    fn two_threads_at_full_speed_lose_and_reorder_nothing() {
        let ring = Arc::new(PcmRing::new(1024));
        let total = 2_000_000usize;
        let writer = {
            let ring = ring.clone();
            std::thread::spawn(move || {
                let mut next = 0usize;
                while next < total {
                    let n = (total - next).min(257);
                    let block: Vec<f32> = (next..next + n).map(|i| (i % 65536) as f32).collect();
                    next += ring.write(&block).unwrap();
                    std::hint::spin_loop();
                }
            })
        };
        let mut seen = 0usize;
        let mut out = [0.0f32; 191];
        while seen < total {
            let n = ring.read(&mut out, false).unwrap();
            for v in &out[..n] {
                assert_eq!(*v, (seen % 65536) as f32, "sample {seen}");
                seen += 1;
            }
        }
        writer.join().unwrap();
        assert_eq!(ring.available(), 0);
    }

    #[test]
    fn a_side_entered_twice_is_refused_not_corrupted() {
        let ring = PcmRing::new(8);
        let _held = ring.writer.lock().unwrap();
        assert_eq!(ring.write(&[1.0]), Err(Busy("two threads are writing to the ring")));
    }
}
