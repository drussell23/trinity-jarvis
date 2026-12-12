"""The DSP core (backend.audio.dsp_core -> jarvis_dsp_core, Rust): held equal
to the Python arithmetic it replaces, and to what a stop fade must guarantee.

The extension is built from this tree's sources before the session's first
test (``tests/native_products.py``). Its tests are skipped only where it
cannot be built here, with the builder's reason; one that was built and is
then refused fails. The Python forms are tested everywhere."""
from __future__ import annotations

import asyncio
import math
import struct
import threading
import types
from pathlib import Path

import numpy as np
import pytest

from backend.audio import dsp_core
from backend.audio import mac_voice_loop as mvl
from backend.audio.playback_ring_buffer import PlaybackRingBuffer
from tests import native_products

pytestmark = pytest.mark.native("jarvis-dsp-core")

@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for name in (dsp_core.MODE_ENV, dsp_core.STOP_FADE_MS_ENV, dsp_core.STOP_FADE_SNAP_MS_ENV,
                 "JARVIS_AUDIOD_BIOMETRIC_LEVEL_DBOV"):
        monkeypatch.delenv(name, raising=False)
    dsp_core.reset_for_tests()
    yield
    dsp_core.reset_for_tests()


def _native():
    native_products.product("jarvis-dsp-core")          # skipped only where it cannot be built here
    core = dsp_core.native()
    if core is None:
        pytest.fail(f"jarvis_dsp_core was built from this tree and not used: {dsp_core.unavailable_reason()}")
    return core


def _speech(seconds: float, rate: int = 16000, seed: int = 3) -> np.ndarray:
    """Quiet noise with a louder voiced middle: a pause, speech, a pause."""
    rng = np.random.default_rng(seed)
    n = int(rate * seconds)
    x = rng.normal(0.0, 0.002, n)
    middle = slice(n // 4, 3 * n // 4)
    x[middle] += 0.02 * np.sin(np.arange(n)[middle] * 0.07)
    return x.astype(np.float32)


def _max_step(x: np.ndarray) -> float:
    return float(np.abs(np.diff(x)).max()) if len(x) > 1 else 0.0


# -- the voiceprint's audio: the extension equals the Python it replaces -------------------------

@pytest.mark.parametrize("seconds", [0.004, 0.01, 0.5, 3.0])
@pytest.mark.parametrize("normalise", [True, False])
@pytest.mark.parametrize("start", [0, 37])
def test_a_sample_converts_to_the_same_bytes_in_rust_and_in_python(monkeypatch, seconds, normalise, start):
    _native()
    binary = _speech(seconds).astype("<f4").tobytes()
    by_rust = mvl.pcm_f32le_to_wav16(binary, 16000, normalise=normalise, start=start)
    monkeypatch.setenv(dsp_core.MODE_ENV, "off")
    dsp_core.reset_for_tests()
    by_python = mvl.pcm_f32le_to_wav16(binary, 16000, normalise=normalise, start=start)
    assert by_rust == by_python


def test_the_gain_is_the_reference_gain():
    core = _native()
    for seed, rate in ((1, 16000), (2, 48000), (5, 8000)):
        x = _speech(2.0, rate, seed)
        got = core.level_gain(x, max(1, rate // mvl._LEVEL_FRAMES_PER_SECOND), mvl._LEVEL_FLOOR_QUANTILE,
                              mvl._LEVEL_MARGIN_DB, mvl._LEVEL_MIN_FLOOR_ENERGY,
                              10.0 ** (mvl.target_level_dbov() / 20.0), mvl._LEVEL_PEAK_HEADROOM)
        assert got == pytest.approx(mvl.active_level_gain(x.tolist(), rate), rel=1e-12)


def test_the_floor_is_the_fifth_of_the_frames_it_always_was():
    assert all(min(n - 1, int(n * mvl._LEVEL_FLOOR_QUANTILE)) == n // 5 for n in range(1, 200_000))


def test_silence_an_odd_tail_and_nothing_at_all_convert(monkeypatch):
    for binary in (b"", b"\x00" * 4 * 1600, _speech(0.5).tobytes() + b"\x01\x02\x03"):
        outs = []
        for mode in ("auto", "off"):
            monkeypatch.setenv(dsp_core.MODE_ENV, mode)
            dsp_core.reset_for_tests()
            outs.append(mvl.pcm_f32le_to_wav16(binary, 16000, normalise=True))
        assert outs[0] == outs[1]


def test_nothing_is_copied_in_and_the_input_is_left_as_it_was():
    core = _native()
    binary = _speech(1.0).tobytes()
    view = np.frombuffer(binary, dtype="<f4")
    assert not view.flags.writeable and not view.flags.owndata        # a view of the bytes themselves
    ints, held = core.to_pcm16(view, 1.0)
    assert ints.dtype == np.int16 and len(ints) == len(view) and held == 0
    assert view.tobytes() == binary
    with pytest.raises(ValueError):
        core.to_pcm16(np.zeros(64, dtype=np.float32)[::2], 1.0)       # strided: refused, never copied silently
    with pytest.raises(TypeError):
        core.to_pcm16(np.zeros(8, dtype=np.float64), 1.0)


def test_without_the_extension_python_converts_and_says_why(monkeypatch):
    monkeypatch.setenv(dsp_core.MODE_ENV, "off")
    dsp_core.reset_for_tests()
    assert dsp_core.native() is None and dsp_core.unavailable_reason() == f"{dsp_core.MODE_ENV}=off"
    wav = mvl.pcm_f32le_to_wav16(struct.pack("<4f", 0.0, 0.5, -0.5, 2.0))
    assert wav[44:] == struct.pack("<4h", 0, 16383, -16383, 32767)
    assert dsp_core.status()["native"] is False


# -- the extension is not trusted for importing ---------------------------------------------------

def _fake_product(monkeypatch, tmp_path, core):
    """Make dsp_core load *core* as if it were the built product."""
    from backend.core import native_build

    product = tmp_path / "jarvis_dsp_core.abi3.so"
    product.write_bytes(b"")
    artifact = types.SimpleNamespace(product=lambda: product)
    monkeypatch.setattr(native_build, "dsp_core", lambda: artifact)
    spec = types.SimpleNamespace(loader=types.SimpleNamespace(exec_module=lambda module: None))
    monkeypatch.setattr(dsp_core.importlib.util, "spec_from_file_location", lambda name, path: spec)
    monkeypatch.setattr(dsp_core.importlib.util, "module_from_spec", lambda spec: core)


def test_an_extension_for_another_interface_is_refused(monkeypatch, tmp_path):
    _fake_product(monkeypatch, tmp_path, types.SimpleNamespace(ABI=dsp_core.ABI + 1))
    assert dsp_core.native() is None
    assert "interface" in dsp_core.unavailable_reason()


def test_an_extension_whose_fade_is_wrong_or_raises_is_refused(monkeypatch, tmp_path):
    class Ring:
        def __init__(self, n): pass
        def write(self, x): return len(x)
        def read(self, out, pad): out[:] = 0.0; return len(out)

    lying = types.SimpleNamespace(ABI=dsp_core.ABI, fade_out=lambda b, s, f, n: (0, 32, False, True), PcmRing=Ring)
    _fake_product(monkeypatch, tmp_path, lying)                  # says it faded; touched nothing
    assert dsp_core.native() is None and "fade is wrong" in dsp_core.unavailable_reason()
    dsp_core.reset_for_tests()

    def boom(*_):
        raise RuntimeError("no")
    _fake_product(monkeypatch, tmp_path, types.SimpleNamespace(ABI=dsp_core.ABI, fade_out=boom, PcmRing=Ring))
    assert dsp_core.native() is None and "raised RuntimeError" in dsp_core.unavailable_reason()


def test_an_unbuilt_extension_is_simply_not_used(monkeypatch):
    from backend.core import native_build
    monkeypatch.setattr(native_build, "dsp_core", lambda: types.SimpleNamespace(product=lambda: None))
    assert dsp_core.native() is None and dsp_core.unavailable_reason() == "not built"
    assert dsp_core.new_ring(64) is None
    assert PlaybackRingBuffer(64).lock_free is False


def test_ensure_native_asks_the_kernel_to_build_and_never_raises(monkeypatch):
    from backend.core import native_build
    asked = []

    async def ensure(artifact):
        asked.append(artifact.name)
        raise RuntimeError("the builder is broken")
    monkeypatch.setattr(native_build, "ensure", ensure)
    assert asyncio.run(dsp_core.ensure_native()) is (dsp_core.native() is not None)
    assert asked == ["jarvis-dsp-core"]
    monkeypatch.setenv(dsp_core.MODE_ENV, "off")
    assert asyncio.run(dsp_core.ensure_native()) is False and asked == ["jarvis-dsp-core"]     # off: not even asked


def test_the_kernel_builds_it_from_the_crates_own_sources():
    from backend.core import native_build
    artifact = native_build.dsp_core()
    names = {p.name for p in native_build.source_files(artifact)}
    assert {"lib.rs", "fade.rs", "level.rs", "ring.rs", "Cargo.toml", "Cargo.lock", "pyproject.toml",
            "build_dsp_core.sh"} <= names
    assert not any("target" in p.parts for p in native_build.source_files(artifact))
    assert artifact.tools == ("cargo", "maturin") and "maturin" in artifact.tools_hint
    assert native_build.ARTIFACTS["jarvis-dsp-core"] is native_build.dsp_core
    script = Path(artifact.command[1]).read_text()
    assert "--locked" in script and "mv -f" in script            # reviewed dependencies; replaced in one rename


# -- the stop fade ---------------------------------------------------------------------------------

def test_the_fade_length_comes_from_the_rate_and_the_configuration(monkeypatch):
    assert dsp_core.stop_fade_samples(48000) == (720, 240)
    assert dsp_core.stop_fade_samples(16000) == (240, 80)
    monkeypatch.setenv(dsp_core.STOP_FADE_MS_ENV, "30")
    assert dsp_core.stop_fade_samples(48000) == (1440, 480)
    monkeypatch.setenv(dsp_core.STOP_FADE_SNAP_MS_ENV, "100")
    assert dsp_core.stop_fade_samples(48000) == (1440, 1440)       # never more than the fade
    monkeypatch.setenv(dsp_core.STOP_FADE_MS_ENV, "0")
    assert dsp_core.stop_fade_samples(48000) == (0, 0)
    monkeypatch.setenv(dsp_core.STOP_FADE_MS_ENV, "soon")
    monkeypatch.delenv(dsp_core.STOP_FADE_SNAP_MS_ENV)
    assert dsp_core.stop_fade_samples(48000) == (720, 240)         # not a number: the default
    for rate in (0, -1, float("nan"), float("inf"), None, "fast"):
        assert dsp_core.stop_fade_samples(rate) == (0, 0)


def _signals():
    rate = 48000
    t = np.arange(9600) / rate
    yield "tone", (0.8 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    yield "low tone", (0.8 * np.sin(2 * np.pi * 60 * t)).astype(np.float32)
    yield "noise", np.random.default_rng(7).uniform(-1, 1, 9600).astype(np.float32)
    yield "dc", np.full(9600, 0.5, dtype=np.float32)
    yield "speech", _speech(0.2, rate)


@pytest.mark.parametrize("form", ["rust", "python"])
def test_a_fade_begins_at_full_level_adds_no_step_and_ends_in_silence(form):
    fade = _native().fade_out if form == "rust" else dsp_core._fade_out_reference
    for name, original in _signals():
        peak = float(np.abs(original).max())
        for total, snap in ((48, 0), (720, 0), (720, 240), (720, 720), (2400, 800)):
            x = original.copy()
            report = dsp_core.FadeReport(*fade(x, 3000, total, snap))
            assert np.array_equal(x[:3000], original[:3000]) and x[3000] == original[3000], name
            assert report.complete and report.start == 3000 and 3000 < report.end <= 3000 + total
            assert not x[report.end:].any(), f"{name}: sound after the fade"
            bound = _max_step(original) + peak * math.pi / (2 * total)
            assert _max_step(x[2999:]) <= bound * 1.0001, f"{name} {total}/{snap}: the fade added a step"
            gain = np.abs(x[3000:report.end]) / np.maximum(np.abs(original[3000:report.end]), 1e-12)
            assert (np.diff(gain[np.abs(original[3000:report.end]) > 1e-6]) <= 1e-4).all(), f"{name}: the level rose"


def test_the_fade_in_rust_is_the_fade_in_python():
    core = _native()
    for name, original in _signals():
        for start, total, snap in ((0, 720, 240), (100, 240, 0), (9000, 720, 240), (5, 1, 1), (0, 0, 0),
                                   (20000, 720, 240)):
            by_rust, by_python = original.copy(), original.copy()
            a = dsp_core.FadeReport(*core.fade_out(by_rust, start, total, snap))
            b = dsp_core._fade_out_reference(by_python, start, total, snap)
            assert a == b, f"{name} {start}/{total}/{snap}"
            np.testing.assert_allclose(by_rust, by_python, atol=1e-6)


def test_a_fade_ends_on_the_signals_own_zero_crossing():
    rate = 48000
    x = (0.8 * np.sin(2 * np.pi * 100 * np.arange(4800) / rate)).astype(np.float32)   # crosses every 240 samples
    original = x.copy()
    report = dsp_core.fade_out(x, 10, 720, 360)
    assert report.snapped and 10 + 360 < report.end < 10 + 720
    assert (original[report.end - 1] < 0) != (original[report.end] < 0) or original[report.end] == 0


def test_what_is_not_a_number_is_never_played():
    for fade in (dsp_core._fade_out_reference, dsp_core.fade_out):
        x = np.full(800, 0.5, dtype=np.float32)
        x[3], x[4], x[790] = np.nan, np.inf, -np.inf
        fade(x, 0, 720, 0)
        assert np.isfinite(x).all() and x[790] == 0.0


def test_a_fade_across_callback_blocks_is_the_fade_of_the_whole():
    core = _native()
    original = np.random.default_rng(99).uniform(-1, 1, 5000).astype(np.float32)
    whole = original.copy()
    core.fade_out(whole, 0, 720, 180)
    for block in (1, 64, 128, 512, 4096):
        pieces, fade = original.copy(), core.StopFade(720, 180)
        for at in range(0, len(pieces), block):
            fade.process(pieces[at:at + block])
        assert np.array_equal(pieces, whole) and fade.finished


def test_an_array_that_cannot_be_borrowed_is_faded_in_python_all_the_same():
    stereo = np.full((600, 2), 0.5, dtype=np.float32)
    left = stereo[:, 0]                                  # strided: one channel of an interleaved block
    assert not dsp_core._borrowable(left, writable=True)
    report = dsp_core.fade_out(left, 0, 240, 0)
    assert report.end == 240 and stereo[0, 0] == 0.5 and not stereo[240:, 0].any()
    assert (stereo[:, 1] == 0.5).all()                   # the other channel was not touched


# -- the playback ring, in both forms ---------------------------------------------------------------

@pytest.fixture(params=["rust", "python"])
def ring_form(request, monkeypatch):
    if request.param == "rust":
        _native()
    else:
        monkeypatch.setattr(dsp_core, "new_ring", lambda capacity: None)
    return request.param


def _ring(form: str, capacity: int = 4096) -> PlaybackRingBuffer:
    ring = PlaybackRingBuffer(capacity)
    assert ring.lock_free is (form == "rust")
    return ring


def test_the_ring_plays_what_was_written_in_order_across_the_wrap(ring_form):
    ring = _ring(ring_form, 1000)
    out, expect = np.empty(300, dtype=np.float32), 0
    for round_ in range(20):
        block = np.arange(round_ * 300, round_ * 300 + 300, dtype=np.float32)
        assert ring.write(block) == 300 and ring.available == 300
        assert ring.read(out) == 300
        assert np.array_equal(out, np.arange(expect, expect + 300, dtype=np.float32))
        expect += 300
    assert (ring.available, ring.free_space, ring.capacity) == (0, 999, 1000)


def test_the_ring_refuses_what_does_not_fit_and_pads_what_it_lacks(ring_form):
    ring = _ring(ring_form, 100)
    assert ring.write(np.ones(200, dtype=np.float32)) == 99 and ring.free_space == 0
    assert ring.write(np.ones(1, dtype=np.float32)) == 0
    out = np.full(150, 7.0, dtype=np.float32)
    assert ring.read(out) == 99
    assert (out[:99] == 1.0).all() and not out[99:].any()
    assert ring.read(out) == 0 and not out.any()


def test_the_ring_serves_the_echo_cancellers_reference(ring_form):
    ring = _ring(ring_form, 1000)
    ring.write(np.arange(1, 601, dtype=np.float32))
    assert np.array_equal(ring.peek(3), [1.0, 2.0, 3.0]) and ring.available == 600
    out = np.empty(400, dtype=np.float32)
    ring.read(out)
    assert np.array_equal(ring.get_last_output_frame(4), [397.0, 398.0, 399.0, 400.0])
    assert len(ring.peek(10_000)) == 200


def test_the_callbacks_strided_block_is_filled_like_any_other(ring_form):
    ring = _ring(ring_form, 1000)
    ring.write(np.arange(1, 9, dtype=np.float32))
    outdata = np.full((6, 2), 9.0, dtype=np.float32)
    assert ring.read(outdata[:, 0]) == 6
    assert np.array_equal(outdata[:, 0], [1, 2, 3, 4, 5, 6]) and (outdata[:, 1] == 9.0).all()
    assert ring.write(np.arange(64, dtype=np.float64)[::2]) == 32     # nor must a writer hand over float32


def test_a_stop_without_a_rate_cuts_as_it_always_did(ring_form):
    ring = _ring(ring_form)
    ring.write(np.full(2000, 0.5, dtype=np.float32))
    assert ring.flush() == 2000 and ring.available == 0
    out = np.full(64, 9.0, dtype=np.float32)
    assert ring.read(out) == 0 and not out.any()


def test_a_full_ring_that_is_stopped_takes_the_next_line_at_once(ring_form):
    """Before the device's callback has run again: whoever stopped the voice
    queues what is said next without waiting for it."""
    ring = _ring(ring_form, 1000)
    assert ring.write(np.full(5000, 0.5, dtype=np.float32)) == 999 and ring.free_space == 0
    ring.flush()
    assert (ring.available, ring.free_space) == (0, 999)
    assert ring.write(np.full(999, 0.25, dtype=np.float32)) == 999
    out = np.full(999, 9.0, dtype=np.float32)
    assert ring.read(out) == 999 and (out == 0.25).all()          # none of what was stopped


def test_a_stop_fades_the_voice_out_and_what_is_said_next_plays_whole(ring_form):
    ring = _ring(ring_form)
    ring.write(np.full(3000, 0.5, dtype=np.float32))
    played = np.empty(128, dtype=np.float32)
    ring.read(played)
    assert ring.flush(sample_rate=48000) == 2872           # 15 ms at 48 kHz: 720 samples still to come
    assert ring.available == 720
    ring.write(np.full(256, 0.25, dtype=np.float32))       # the next line, queued behind the fade
    heard = np.empty(0, dtype=np.float32)
    for _ in range(12):                                    # the device's callback, block by block
        block = np.full(128, 9.0, dtype=np.float32)
        ring.read(block)
        heard = np.concatenate([heard, block])
    tail, after = heard[:720], heard[720:976]
    assert tail[0] == 0.5 and (np.diff(tail) <= 0).all() and tail[-1] < 1e-3      # down to silence, never up
    assert _max_step(np.concatenate([played, tail])) <= 0.5 * math.pi / (2 * 720) * 1.001   # no click anywhere
    assert (after == 0.25).all() and not heard[976:].any()
    assert ring.available == 0


def test_a_stop_with_less_queued_than_the_fade_still_ends_in_silence(ring_form):
    ring = _ring(ring_form)
    ring.write(np.full(100, 0.5, dtype=np.float32))
    ring.flush(sample_rate=48000)
    out = np.full(256, 9.0, dtype=np.float32)
    assert ring.read(out) == 100
    assert out[0] == 0.5 and out[99] < 0.01 and (np.diff(out[:100]) <= 0).all() and not out[100:].any()


def test_a_writer_and_the_callback_at_full_speed_lose_and_reorder_nothing():
    _native()
    ring = PlaybackRingBuffer(2048)
    total, done = 400_000, threading.Event()

    def write() -> None:
        at = 0
        while at < total:
            block = (np.arange(at, min(total, at + 257)) % 65536).astype(np.float32)
            at += ring.write(block)
        done.set()

    writer = threading.Thread(target=write, daemon=True)
    writer.start()
    seen, out = 0, np.empty(191, dtype=np.float32)
    while seen < total:
        n = ring._native.read(out, False)
        assert np.array_equal(out[:n], (np.arange(seen, seen + n) % 65536).astype(np.float32)), f"at {seen}"
        seen += n
    writer.join(timeout=10)
    assert done.is_set() and ring.available == 0


def test_the_device_stops_its_voice_with_the_streams_own_rate():
    """The one place a barge-in empties the ring hands it the rate (a fade
    needs it); the ring is the only thing that knows how to end the voice."""
    import ast
    import inspect
    from backend.audio import full_duplex_device

    source = inspect.getsource(full_duplex_device.FullDuplexDevice.flush_playback)
    call = next(n for n in ast.walk(ast.parse(source.lstrip())) if isinstance(n, ast.Call)
                and getattr(n.func, "attr", "") == "flush")
    assert [k.arg for k in call.keywords] == ["sample_rate"]
