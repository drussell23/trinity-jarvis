"""Opening the Keychain never holds the event loop and never waits for ever.

Measured 2026-11-10 (~/Library/Logs/JARVIS/loop-stalls.log, dumps 3 and 4):
`KeychainService()` ran on the kernel's event loop during boot and sat inside
Security.framework's `find_generic_password` for 6.09s and 16.10s -- the call
can wait on the macOS access prompt, i.e. on a person. And a read that FAILED
was taken for "no key yet": a new master key was generated and written over
the stored one.
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS Keychain backend")
if sys.platform != "darwin":  # the import below needs the macOS-only keychain stack
    pytest.skip("macOS Keychain backend", allow_module_level=True)

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "backend"))          # the kernel imports it by its backend name

from voice_unlock.services import keychain_service as ks  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_opening():
    ks.reset_for_tests()
    yield
    ks.reset_for_tests()


async def _worst_loop_gap(until: asyncio.Future, tick: float = 0.01) -> float:
    """The longest the loop went without running this coroutine."""
    worst, last = 0.0, time.monotonic()
    while not until.done():
        await asyncio.sleep(tick)
        now = time.monotonic()
        worst, last = max(worst, now - last), now
    return worst


# -- off the loop ---------------------------------------------------------------------

async def test_a_slow_keychain_does_not_hold_the_event_loop():
    def slow():
        time.sleep(0.5)                     # blocking, like Security.framework
        return "service"
    opening = asyncio.ensure_future(ks.open_keychain_service(timeout_s=5, factory=slow))
    gap = await _worst_loop_gap(opening)
    result = await opening
    assert result.ready and result.service == "service" and result.state is ks.KeychainState.READY
    assert gap < 0.2, f"the loop was held for {gap:.2f}s"


def test_the_worker_is_a_daemon_thread_of_its_own():
    """A thread parked on an unanswered prompt must not be joined at exit, nor
    take a worker from the shared pools."""
    seen = {}
    ks._pool().submit(lambda: seen.update(t=threading.current_thread())).result(5)
    assert seen["t"].daemon and seen["t"].name.startswith("jarvis-keychain")
    assert ks._pool()._max_workers == 1


# -- the deadline: degrade, do not wait -------------------------------------------------

async def test_no_answer_in_time_is_unavailable_and_boot_carries_on():
    release, calls = threading.Event(), []

    def waits_on_a_person():
        calls.append(1)
        release.wait(10)
        return "service"
    try:
        t0 = time.monotonic()
        opening = asyncio.ensure_future(ks.open_keychain_service(timeout_s=0.2, factory=waits_on_a_person))
        gap = await _worst_loop_gap(opening)
        result = await opening
        assert time.monotonic() - t0 < 1.0 and gap < 0.2
        assert result.state is ks.KeychainState.UNAVAILABLE and result.service is None
        assert "0.2s" in result.detail and not result.ready

        # Asked again while the first call is still parked: the SAME call is
        # awaited -- an unanswered prompt costs one thread, not one per attempt.
        again = await ks.open_keychain_service(timeout_s=0.1, factory=waits_on_a_person)
        assert again.state is ks.KeychainState.UNAVAILABLE and len(calls) == 1
    finally:
        release.set()

    # The person answers: the next opening picks the finished call up.
    late = await ks.open_keychain_service(timeout_s=5, factory=waits_on_a_person)
    assert late.ready and late.service == "service" and len(calls) == 1


async def test_a_failed_opening_is_unavailable_and_is_retried_next_time():
    calls = []

    def denied():
        calls.append(1)
        raise ks.KeychainUnavailable("master key could not be read (denied)")
    first = await ks.open_keychain_service(timeout_s=5, factory=denied)
    assert first.state is ks.KeychainState.UNAVAILABLE and "denied" in first.detail
    second = await ks.open_keychain_service(timeout_s=5, factory=lambda: "service")
    assert second.ready and len(calls) == 1


async def test_any_fault_is_unavailable_never_an_exception():
    def broken():
        raise OSError("keychain daemon gone")
    result = await ks.open_keychain_service(timeout_s=5, factory=broken)
    assert result.state is ks.KeychainState.UNAVAILABLE and "OSError" in result.detail


def test_the_deadline_is_configuration(monkeypatch):
    monkeypatch.delenv(ks.ENV_OPEN_TIMEOUT_S, raising=False)
    assert ks.open_timeout_s() == 5.0
    monkeypatch.setenv(ks.ENV_OPEN_TIMEOUT_S, "1.5")
    assert ks.open_timeout_s() == 1.5
    for bad in ("0", "-3", "soon"):
        monkeypatch.setenv(ks.ENV_OPEN_TIMEOUT_S, bad)
        assert ks.open_timeout_s() == 5.0


# -- a failed read never creates a key --------------------------------------------------

class _Keyring:
    def __init__(self, read):
        self.read, self.written = read, []

    def get_password(self, service, account):
        if isinstance(self.read, Exception):
            raise self.read
        return self.read

    def set_password(self, service, account, value):
        self.written.append((service, account))


def _service_with(monkeypatch, fake):
    monkeypatch.setattr(ks.keyring, "get_password", fake.get_password)
    monkeypatch.setattr(ks.keyring, "set_password", fake.set_password)
    monkeypatch.setattr(ks.keyring, "set_keyring", lambda backend: None)
    return ks.KeychainService


def test_a_read_that_fails_raises_and_writes_nothing(monkeypatch):
    fake = _Keyring(RuntimeError("User interaction is not allowed"))
    with pytest.raises(ks.KeychainUnavailable):
        _service_with(monkeypatch, fake)()
    assert fake.written == []                 # the stored master key is untouched


def test_an_answered_read_that_finds_nothing_creates_the_key(monkeypatch):
    fake = _Keyring(None)
    _service_with(monkeypatch, fake)()
    assert fake.written == [("ai.jarvis.voice-unlock.master", "encryption-key")]


def test_an_existing_key_is_used_and_never_rewritten(monkeypatch):
    import base64

    fake = _Keyring(base64.b64encode(b"k" * 32).decode())
    service = _service_with(monkeypatch, fake)()
    assert fake.written == [] and service._decrypt_data(service._encrypt_data("x")) == "x"


# -- boot does not read the Keychain at all ------------------------------------------------

def _method(tree, name):
    import ast

    return next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def test_boot_never_opens_the_keychain():
    """Reading the Keychain makes macOS ask the operator for access. The
    integration's only use for it is the unlock-password lookup, so it is
    opened on first NEED: `initialize()` (boot) must not touch it."""
    import ast

    src = (REPO / "backend/voice/voice_unlock_integration.py").read_text()
    tree = ast.parse(src)
    assert "KeychainService()" not in src                       # never constructed inline
    boot = ast.unparse(_method(tree, "initialize"))
    assert "keychain" not in boot.lower()
    opener = ast.unparse(_method(tree, "_open_keychain"))
    assert "await open_keychain_service()" in opener             # the bounded, off-loop seam
    assert "self.keychain_state = opening.state" in opener
    need = ast.unparse(_method(tree, "_get_unlock_password"))
    assert "await self._open_keychain()" in need
