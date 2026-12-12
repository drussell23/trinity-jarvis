"""core.user_activity: the user's idle time from facts (input, voice), or None. Never "idle" by default."""
import ast
import ctypes
import sys
from pathlib import Path

import pytest

from backend.core import user_activity as ua
from backend.core import voice_activity as va

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean():
    ua._reset_for_tests()
    va.reset()
    yield
    ua._reset_for_tests()
    va.reset()


def reader(value):
    calls = []
    def read(state, kind):
        calls.append((state, kind))
        if isinstance(value, BaseException):
            raise value
        return value
    read.calls = calls
    return read


# ------------------------------------------------------------------ input

def test_input_idle_asks_the_hardware_state_for_every_input_type(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    read = reader(42.5)
    ua._reset_for_tests(read)
    assert ua.input_idle_s() == 42.5 and read.calls == [(1, 0xFFFFFFFF)]


@pytest.mark.parametrize("bad", [OSError("x"), ValueError("x"), ctypes.ArgumentError("x"), -1.0])
def test_an_input_reading_that_fails_or_is_negative_is_unknown(monkeypatch, bad):
    monkeypatch.setattr(sys, "platform", "darwin")
    ua._reset_for_tests(reader(bad))
    assert ua.input_idle_s() is None


def test_a_reading_of_zero_is_input_this_instant_not_unknown(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    ua._reset_for_tests(reader(0.0))
    assert ua.input_idle_s() == 0.0


def test_no_input_reading_off_macos_or_without_coregraphics(monkeypatch):
    ua._reset_for_tests(reader(5.0))
    monkeypatch.setattr(sys, "platform", "linux")
    assert ua.input_idle_s() is None
    monkeypatch.setattr(sys, "platform", "darwin")
    ua._reset_for_tests(None, failed=True)
    assert ua.input_idle_s() is None


def test_the_library_is_loaded_once_and_a_failed_load_is_not_retried(monkeypatch):
    loads = []
    def cdll(path):
        loads.append(path)
        raise OSError("no library")
    monkeypatch.setattr(ua.ctypes, "CDLL", cdll)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert ua.input_idle_s() is None and ua.input_idle_s() is None
    assert len(loads) == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="the OS idle counter exists only on macOS")
def test_on_this_mac_the_real_counter_answers_a_number():
    seconds = ua.input_idle_s()
    assert seconds is not None and seconds >= 0.0


# ------------------------------------------------------------------ voice

def test_a_voice_turn_in_any_state_but_idle_is_activity_now():
    for state in (va.HEARING, va.THINKING, va.SPEAKING):
        va.note(state, "x")
        assert ua.voice_idle_s() == 0.0


def test_voice_idle_is_the_time_since_it_was_last_audible():
    va.note(va.SPEAKING, "hello")
    va.note(va.IDLE)
    since = va.quiet_since()
    assert ua.voice_idle_s(now=since + 12.5) == pytest.approx(12.5)
    assert ua.voice_idle_s(now=since - 3.0) == 0.0          # never negative


def test_a_voice_surface_that_never_spoke_says_nothing():
    assert ua.voice_idle_s() is None


# ------------------------------------------------------------------ together

def test_the_most_recent_fact_wins_and_none_means_no_fact(monkeypatch):
    monkeypatch.setattr(ua, "input_idle_s", lambda: 400.0)
    monkeypatch.setattr(ua, "voice_idle_s", lambda now=None: 30.0)
    assert ua.idle_s() == 30.0
    monkeypatch.setattr(ua, "voice_idle_s", lambda now=None: None)
    assert ua.idle_s() == 400.0
    monkeypatch.setattr(ua, "input_idle_s", lambda: None)
    assert ua.idle_s() is None
    assert ua.ActivityMonitor().last_activity_s() is None


def test_the_proposal_queue_reads_the_one_reader_and_keeps_its_own_fail_safe(monkeypatch):
    from backend.core.ouroboros.governance.comms.duplex import proposal_queue as pq
    monkeypatch.setattr(ua, "input_idle_s", lambda: 17.0)
    assert pq.native_idle_seconds() == 17.0
    monkeypatch.setattr(ua, "input_idle_s", lambda: None)
    assert pq.native_idle_seconds() == 0.0                  # unknown: assume active, never interrupt
    monkeypatch.setattr(ua, "input_idle_s", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert pq.native_idle_seconds() == 0.0


def test_the_kernel_gives_its_dream_engine_this_monitor():
    """Wiring in the kernel file (structural: the call sits deep in boot code).
    The DreamEngine(...) call's ``activity_monitor`` must be an instance of the
    name imported from backend.core.user_activity."""
    tree = ast.parse((REPO / "unified_supervisor.py").read_text(encoding="utf-8"))
    imported = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                and node.module == "backend.core.user_activity" for alias in node.names
                if alias.name == "ActivityMonitor"}
    given = [kw.value for node in ast.walk(tree) if isinstance(node, ast.Call)
             and getattr(node.func, "id", "") == "DreamEngine" for kw in node.keywords if kw.arg == "activity_monitor"]
    assert given and all(isinstance(v, ast.Call) and getattr(v.func, "id", "") in imported for v in given)
    assert imported
