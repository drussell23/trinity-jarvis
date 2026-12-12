"""The audio scope's policy and the producers' silence gate (ui/scope_gate).

What the gate owes the cockpit: a quiet room costs nothing -- no samples, no
frames -- while voice reaches it normalized and rate-capped, and every burst
of voice ends with exactly one settle."""
from __future__ import annotations

import math

import pytest

from backend.core.ouroboros.ui import scope_gate
from backend.core.ouroboros.ui.scope_gate import ScopeSettings, SilenceGate, parse

GOOD = {"noise_floor": 0.004, "decay_ms": 400, "heartbeat_ms": 1000, "stale_ms": 3000,
        "scope_max_hz": 20, "history_samples": 512}
SETTINGS = parse(GOOD)


@pytest.fixture(autouse=True)
def _fresh():
    scope_gate.reset_for_tests()
    yield
    scope_gate.reset_for_tests()


class Clock:
    def __init__(self, t: float = 100.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _gate(clock: Clock, found=SETTINGS) -> SilenceGate:
    return SilenceGate(read=lambda: found, clock=clock)


# -- the policy ---------------------------------------------------------------


def test_the_policy_parses_to_seconds():
    assert SETTINGS == ScopeSettings(noise_floor=0.004, decay_s=0.4, heartbeat_s=1.0, stale_s=3.0,
                                     max_hz=20.0, history_samples=512)
    assert SETTINGS.frame_s == pytest.approx(0.05)


def test_the_shipped_policy_holds():
    from backend.core import policy_file
    assert parse(policy_file.section("audio_scope")).max_hz > 0


@pytest.mark.parametrize("key", sorted(GOOD))
@pytest.mark.parametrize("bad", [None, True, "1", float("nan"), float("inf"), 0, -1])
def test_every_number_must_be_a_positive_finite_number(key, bad):
    with pytest.raises(ValueError, match=key):
        parse({**GOOD, key: bad})


@pytest.mark.parametrize("raw", [None, [], "audio_scope", 3])
def test_the_section_must_be_a_mapping(raw):
    with pytest.raises(ValueError, match="mapping"):
        parse(raw)


def test_history_is_a_whole_number_of_at_least_two():
    for bad in (1, 2.5, 512.0):
        with pytest.raises(ValueError, match="history_samples"):
            parse({**GOOD, "history_samples": bad})
    assert parse({**GOOD, "history_samples": 2}).history_samples == 2


def test_the_noise_floor_is_below_full_scale():
    with pytest.raises(ValueError, match="full scale"):
        parse({**GOOD, "noise_floor": 1})
    assert parse({**GOOD, "noise_floor": 0.99}).noise_floor == 0.99


def test_a_heartbeat_slower_than_stale_is_refused():
    with pytest.raises(ValueError, match="heartbeat_ms"):
        parse({**GOOD, "heartbeat_ms": 3000})
    assert parse({**GOOD, "heartbeat_ms": 2999}).heartbeat_s == pytest.approx(2.999)


def test_a_decay_shorter_than_one_frame_is_refused():
    with pytest.raises(ValueError, match="decay_ms"):
        parse({**GOOD, "decay_ms": 49})
    assert parse({**GOOD, "decay_ms": 50}).decay_s == pytest.approx(0.05)


def test_an_unreadable_policy_is_none_and_said_once(monkeypatch, caplog):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"scope_max_hz": "fast"})
    with caplog.at_level("WARNING"):
        assert scope_gate.settings() is None
        assert scope_gate.settings() is None
    said = [r for r in caplog.records if "audio_scope not read" in r.getMessage()]
    assert len(said) == 1


# -- the gate -----------------------------------------------------------------


def test_a_quiet_room_sends_nothing_at_all():
    clock = Clock()
    gate = _gate(clock)
    for _ in range(200):
        assert gate.offer(0.001) is None
        clock.t += 0.05


def test_voice_is_sent_normalized():
    gate = _gate(Clock())
    sent = gate.offer(0.05)
    assert sent == pytest.approx(1.0), "the first voiced sample is its own peak"


def test_voice_is_rate_capped_at_scope_max_hz():
    clock = Clock()
    gate = _gate(clock)
    assert gate.offer(0.5) is not None
    clock.t += SETTINGS.frame_s * 0.99
    assert gate.offer(0.5) is None
    clock.t += SETTINGS.frame_s * 0.02
    assert gate.offer(0.5) is not None


def test_a_burst_ends_with_exactly_one_settle_then_silence():
    clock = Clock()
    gate = _gate(clock)
    assert gate.offer(0.5)
    sent = []
    for _ in range(40):  # two seconds of quiet
        clock.t += SETTINGS.frame_s
        sent.append(gate.offer(0.0))
    settles = [v for v in sent if v == 0.0]
    assert settles == [0.0], sent
    tail = sent[sent.index(0.0) + 1:]
    assert tail and all(v is None for v in tail)


def test_the_settle_comes_at_decay_not_before():
    clock = Clock()
    gate = _gate(clock)
    gate.offer(0.5)
    clock.t += SETTINGS.decay_s - 1e-6
    assert gate.offer(0.0) != 0.0
    clock.t += 2e-6
    assert gate.offer(0.0) == 0.0


def test_voice_after_a_settle_is_sent_again():
    clock = Clock()
    gate = _gate(clock)
    gate.offer(0.5)
    clock.t += 1.0
    assert gate.offer(0.0) == 0.0
    clock.t += 1.0
    assert gate.offer(0.5) is not None


def test_a_level_under_the_floor_is_never_voice():
    gate = _gate(Clock(), parse({**GOOD, "noise_floor": 0.1}))
    assert gate.offer(0.09) is None


def test_steady_room_tone_above_the_floor_settles():
    """HVAC louder than the floor still must not keep the scope awake: the
    learned room gate (AdaptiveNormalizer) calls it ambient."""
    clock = Clock()
    gate = _gate(clock)
    sent = []
    for _ in range(400):  # twenty seconds of the same hum
        sent.append(gate.offer(0.01))
        clock.t += SETTINGS.frame_s
    assert 0.0 in sent, "room tone never settled"
    assert all(v is None for v in sent[-100:]), "room tone kept sending"


def test_the_planes_are_gated_apart():
    clock = Clock()
    gate = _gate(clock)
    gate.offer(0.5, "system")
    clock.t += 0.01
    assert gate.offer(0.0, "user") is None, "Karen's voice woke the operator's plane"
    assert gate.offer(0.5, "user") is not None


@pytest.mark.parametrize("bad", [None, "loud", float("nan"), float("inf"), object()])
def test_garbage_is_silence_and_never_raises(bad):
    assert _gate(Clock()).offer(bad) is None


def test_a_negative_sample_is_its_magnitude():
    assert _gate(Clock()).offer(-0.5) is not None


def test_no_policy_sends_nothing():
    gate = SilenceGate(read=lambda: None, clock=Clock())
    assert gate.offer(0.9) is None


def test_publish_sends_what_the_gate_lets_through():
    class Srv:
        def __init__(self):
            self.calls = []

        def publish_rms(self, level, plane):
            self.calls.append((level, plane))

    srv, clock = Srv(), Clock()
    gate = _gate(clock)
    assert scope_gate.publish(srv, 0.5, "user", gate=gate) == pytest.approx(1.0)
    assert scope_gate.publish(srv, 0.5, "user", gate=gate) is None  # inside the cap
    assert srv.calls == [(pytest.approx(1.0), "user")]


def test_publish_survives_a_broken_server():
    class Broken:
        def publish_rms(self, level, plane):
            raise OSError("socket gone")

    assert scope_gate.publish(Broken(), 0.5, "user", gate=_gate(Clock())) is None


def test_publish_with_no_server_still_reports_the_value():
    assert scope_gate.publish(None, 0.5, "user", gate=_gate(Clock())) == pytest.approx(1.0)


def test_the_process_has_one_gate():
    assert scope_gate.default_gate() is scope_gate.default_gate()
    assert math.isinf(-math.inf)
