"""
dsp_core - the arithmetic JARVIS's Python does on PCM, in Rust when it is built.

WHY
---
On the Mac the audio daemon (Swift) captures, chunks, recognises and plays;
Python is handed whole utterances as float32 PCM and, on a host where the
daemon does not own the audio, feeds the playback ring an output callback
reads. Two things that Python did itself were wrong for where they ran:

* the voiceprint's audio was level-normalised and converted to 16-bit PCM in
  pure-Python loops over every sample, ON THE EVENT LOOP, three times a turn
  (the raw tap, the processed tap, a barge-in's onset);
* the playback ring took a ``threading.Lock`` inside the output callback, and
  a barge-in emptied it at whatever sample it had reached -- a step from the
  signal's value to silence, which is heard as a pop.

``jarvis_dsp_core`` (``backend/native_extensions/jarvis_dsp_core``, Rust via
PyO3 / maturin) does that arithmetic on NumPy views of the same memory: no
sample is copied in, and no lock stands between a writer and the callback.

WHAT
----
* :func:`native` -- the built extension, or None. Loaded once, from where
  ``backend.core.native_build`` puts it (the artifact ``jarvis-dsp-core``),
  and only if it says it is the interface this module was written for
  (``ABI``) and does the work when asked (a fade is run and checked): a
  module that merely imports is not trusted.
* :func:`ensure_native` -- the owner's boot hook: has the kernel build it off
  the boot path when its sources changed, then loads it. Never raises.
* :func:`fade_out`, :func:`stop_fade_samples` -- the stop fade. With no
  extension the same arithmetic runs in NumPy (:func:`_fade_out_reference`),
  so a host that cannot build still ends its voice without a click.
* :func:`new_ring` -- a lock-free playback ring, or None without the extension
  (``PlaybackRingBuffer`` then keeps its own).
* the level functions take every bar as an argument: the caller
  (``mac_voice_loop``) owns those figures, and its pure-Python functions stay
  the reference the extension is held equal to (``tests/audio/test_dsp_core.py``).

Configuration:
  JARVIS_DSP_NATIVE                 off | on | auto (auto: used when built)
  JARVIS_AUDIO_STOP_FADE_MS         how long playback takes to reach silence when stopped (15)
  JARVIS_AUDIO_STOP_FADE_SNAP_MS    the end of the fade may come this much early, on a zero
                                    crossing of the signal (a third of the fade)

Python 3.9+. Nothing here raises into the audio it serves.
"""
from __future__ import annotations

import importlib.util
import logging
import sys
import threading
from typing import Any, NamedTuple, Optional, Tuple

logger = logging.getLogger(__name__)

#: The interface this module was written for (``jarvis_dsp_core.ABI``).
ABI = 1
MODULE = "jarvis_dsp_core"
MODE_ENV = "JARVIS_DSP_NATIVE"
STOP_FADE_MS_ENV = "JARVIS_AUDIO_STOP_FADE_MS"
STOP_FADE_SNAP_MS_ENV = "JARVIS_AUDIO_STOP_FADE_SNAP_MS"

_DEFAULT_STOP_FADE_MS = 15.0
#: Unset, the fade may end on a zero crossing inside its last third.
_DEFAULT_SNAP_FRACTION = 1.0 / 3.0

_LOCK = threading.Lock()
#: (the module or None, why not) once decided for this process.
_LOADED: Optional[Tuple[Any, str]] = None
#: Why the extension is not in use when nothing is wrong with it: the
#: operator's word, and nothing built (the kernel's boot says a part that is
#: not built: ``backend.core.native_presence``). Any other reason is one
#: that is there and could not be used, and is said loudly.
_OFF = f"{MODE_ENV}=off"
_NOT_BUILT = "not built"


class FadeReport(NamedTuple):
    start: int        # where the fade began
    end: int          # the first silent sample (the array's length when it ended first)
    snapped: bool     # it ended on a zero crossing of the signal
    complete: bool    # silence was reached inside the array


# -- the extension ------------------------------------------------------------------------------

def mode() -> str:
    from backend.core.owned_process import mode_from_env
    return mode_from_env(MODE_ENV, log=logger)


def _self_test(core: Any) -> str:
    """Why *core* is not the extension this module was written for ('' when it is)."""
    import numpy as np

    if getattr(core, "ABI", None) != ABI:
        return f"it speaks interface {getattr(core, 'ABI', None)!r}, this code {ABI}"
    block = np.full(64, 0.5, dtype=np.float32)
    try:
        report = FadeReport(*core.fade_out(block, 0, 32, 0))
        ring = core.PcmRing(8)
        wrote = ring.write(np.arange(4, dtype=np.float32))
        back = np.empty(4, dtype=np.float32)
        read = ring.read(back, True)
    except Exception as exc:  # noqa: BLE001 -- whatever it raised, it is not usable
        return f"its self-test raised {type(exc).__name__}: {exc}"
    if report != FadeReport(0, 32, False, True) or block[0] != 0.5 or float(block[32:].max()) != 0.0:
        return f"its fade is wrong ({report})"
    if (wrote, read) != (4, 4) or back.tolist() != [0.0, 1.0, 2.0, 3.0]:
        return "its ring did not return what was written"
    return ""


def _load() -> Tuple[Any, str]:
    from backend.core.owned_process import MODE_OFF
    if mode() == MODE_OFF:
        return None, _OFF
    try:
        from backend.core import native_build
        product = native_build.dsp_core().product()
    except Exception as exc:  # noqa: BLE001
        return None, f"its build is not described here ({type(exc).__name__}: {exc})"
    if product is None:
        return None, _NOT_BUILT
    try:
        spec = importlib.util.spec_from_file_location(MODULE, str(product))
        if spec is None or spec.loader is None:
            return None, f"{product.name} is not an extension module"
        core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(core)
    except Exception as exc:  # noqa: BLE001 -- built for another interpreter, half-written, ...
        return None, f"{product.name} did not load ({type(exc).__name__}: {exc})"
    why = _self_test(core)
    if why:
        return None, f"{product.name} was refused: {why}"
    sys.modules.setdefault(MODULE, core)
    return core, ""


def native() -> Any:
    """The built extension, or None (see :func:`unavailable_reason`). Decided
    once per process; :func:`ensure_native` decides again after a build. Why
    it is not in use is said when decided: a warning when a build that is
    there could not be used."""
    global _LOADED
    if _LOADED is None:
        with _LOCK:
            if _LOADED is None:
                _LOADED = _load()
                core, why = _LOADED
                if core is not None:
                    logger.info("[DSP] jarvis_dsp_core %s loaded (interface %s)",
                                getattr(core, "__version__", "?"), ABI)
                else:
                    # Never a silent fall back: one that is there and could not be used is a warning.
                    say = logger.info if why in (_OFF, _NOT_BUILT) else logger.warning
                    say("[DSP] jarvis_dsp_core not in use (%s): Python does the arithmetic", why)
    return _LOADED[0]


def unavailable_reason() -> str:
    """Why :func:`native` is None ('' when it is not)."""
    native()
    return _LOADED[1] if _LOADED is not None else ""


async def ensure_native() -> bool:
    """Have the kernel build the extension if its sources changed
    (``native_build``: off the boot path, one compiler at a time, low
    priority), then load it. True when it is in use. An extension already
    loaded stays the one in use until the next start -- a process cannot
    swap a loaded extension for a newer build. NEVER raises."""
    global _LOADED
    from backend.core.owned_process import MODE_OFF
    if mode() == MODE_OFF:
        return False
    try:
        from backend.core import native_build
        result = await native_build.ensure(native_build.dsp_core())
    except Exception:  # noqa: BLE001 -- unbuilt is only slower
        logger.debug("[DSP] the extension's build could not be asked for", exc_info=True)
        return native() is not None
    if not result.ok:
        logger.info("[DSP] jarvis_dsp_core: %s", result.reason)
    with _LOCK:
        if _LOADED is not None and _LOADED[0] is None:
            _LOADED = None                      # not loaded before: look again, now that it may be built
    return native() is not None


def reset_for_tests() -> None:
    global _LOADED
    with _LOCK:
        _LOADED = None


# -- the stop fade ------------------------------------------------------------------------------

def stop_fade_ms() -> float:
    from backend.core.owned_process import float_env
    return float_env(STOP_FADE_MS_ENV, _DEFAULT_STOP_FADE_MS, 0.0, log=logger)


def stop_fade_samples(sample_rate: float) -> Tuple[int, int]:
    """(fade, snap) in samples at *sample_rate*: how long playback takes to
    reach silence when stopped, and how much of that end may be given up to
    land on a zero crossing (``JARVIS_AUDIO_STOP_FADE_MS`` / ``_SNAP_MS``).
    (0, 0) -- a plain cut -- when the rate is not a positive number."""
    from backend.core.owned_process import float_env

    try:
        rate = float(sample_rate)
    except (TypeError, ValueError):
        return 0, 0
    if not rate > 0.0 or rate != rate or rate == float("inf"):
        return 0, 0
    ms = stop_fade_ms()
    snap_ms = float_env(STOP_FADE_SNAP_MS_ENV, ms * _DEFAULT_SNAP_FRACTION, 0.0, log=logger)
    fade = int(round(rate * ms / 1000.0))
    return fade, min(fade, int(round(rate * snap_ms / 1000.0)))


def _fade_out_reference(samples: Any, start: int, fade: int, snap: int) -> FadeReport:
    """``jarvis_dsp_core.fade_out`` in NumPy -- the same envelope, the same
    end on a zero crossing, the same silence after -- for a host without the
    extension, and the reference the extension is held equal to."""
    import numpy as np

    n = len(samples)
    start = min(max(0, int(start)), n)
    fade, snap = max(0, int(fade)), min(max(0, int(snap)), max(0, int(fade)))
    region = samples[start:]
    if fade == 0:
        region[:] = 0.0
        return FadeReport(start, start, False, True)
    m = min(len(region), fade)
    x = np.where(np.isfinite(region[:m]), region[:m], 0.0).astype(np.float32)
    end, snapped = m, False
    if snap and m > 1:
        # Sample k ends the fade when it is inside the tail and the signal
        # reaches or crosses zero there (k > 0: a fade begins with a sample).
        crossed = (x[1:] == 0.0) | ((x[:-1] < 0.0) != (x[1:] < 0.0))
        tail = np.arange(1, m) + snap >= fade
        hits = np.flatnonzero(crossed & tail)
        if hits.size:
            end, snapped = int(hits[0]) + 1, True
    gain = (0.5 * (1.0 + np.cos(np.pi * np.arange(end, dtype=np.float64) / fade))).astype(np.float32)
    region[:end] = x[:end] * gain
    region[end:] = 0.0
    return FadeReport(start, start + end, snapped, snapped or len(region) >= fade)


def fade_out(samples: Any, start: int, fade: int, snap: int) -> FadeReport:
    """Fade the float32 array *samples* out IN PLACE from *start* over *fade*
    samples (ending early on a zero crossing inside the last *snap*); what
    follows becomes silence. In Rust on the array's own memory when the
    extension is in use and the array is one writable block; else in NumPy."""
    core = native()
    if core is not None and _borrowable(samples, writable=True):
        return FadeReport(*core.fade_out(samples, int(start), int(fade), int(snap)))
    return _fade_out_reference(samples, start, fade, snap)


def _borrowable(array: Any, *, writable: bool) -> bool:
    """Can the extension borrow *array* as it is (no copy)? A one-dimensional,
    contiguous float32 array in this machine's byte order."""
    flags = getattr(array, "flags", None)
    dtype = getattr(array, "dtype", None)
    return (flags is not None and dtype is not None and getattr(array, "ndim", 0) == 1
            and dtype.kind == "f" and dtype.itemsize == 4 and dtype.isnative
            and bool(flags.c_contiguous) and (bool(flags.writeable) or not writable))


# -- the playback ring --------------------------------------------------------------------------

def new_ring(capacity: int) -> Any:
    """A lock-free playback ring of *capacity* samples (``jarvis_dsp_core.PcmRing``),
    or None without the extension."""
    core = native()
    if core is None or int(capacity) < 1:
        return None
    try:
        return core.PcmRing(int(capacity))
    except Exception:  # noqa: BLE001 -- the caller keeps its own ring
        logger.warning("[DSP] the playback ring could not be made", exc_info=True)
        return None


def status() -> dict:
    """For a status report: whether the extension is in use, and why not."""
    core = native()
    return {"native": core is not None, "version": getattr(core, "__version__", None),
            "interface": ABI, "reason": unavailable_reason(), "stop_fade_ms": stop_fade_ms()}


__all__ = ["ABI", "FadeReport", "MODE_ENV", "STOP_FADE_MS_ENV", "STOP_FADE_SNAP_MS_ENV", "ensure_native",
           "fade_out", "mode", "native", "new_ring", "reset_for_tests", "status", "stop_fade_ms",
           "stop_fade_samples", "unavailable_reason"]
