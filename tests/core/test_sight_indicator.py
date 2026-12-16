"""One state for "JARVIS is watching" and "pictures are leaving", for the HUD and the cockpit (gap G7).

Sends are counted by who sends them, so overlapping sends never clear the
badge early. A send stays visible at least the policy's dwell. Every state
said is numbered and expires unless renewed. "Watching" follows the sight
registries and the "stop looking" latch.

A virtual clock drives every timing; no screen and no HUD is touched.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from backend.core import leases
from backend.core import sight_indicator as si
from backend.core.ouroboros.battle_test import cockpit_truth
from backend.core.ouroboros.ui import truth_header

REPO = Path(__file__).resolve().parents[2]
MS = 1_000_000


class Clock:
    def __init__(self) -> None:
        self.ns = 10**12
        self.wall = 1_797_000_000.0

    def now(self) -> int:
        return self.ns

    def time(self) -> float:
        return self.wall


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def rules(monkeypatch):
    found = si.Settings(min_visible_ns=600 * MS, lease_ttl_ns=3000 * MS)
    monkeypatch.setattr(si, "settings", lambda: found)
    monkeypatch.setattr(si, "_hud_connected", lambda: None)
    monkeypatch.setattr(si, "_watching", lambda: False)
    return found


@pytest.fixture
def indicator(clock, rules):
    made = si.Indicator(clock=clock.now, wall=clock.time)
    said = []
    made.watch(said.append)
    made.said = said
    return made


def test_the_shipped_policy_is_readable():
    found = si.settings()
    assert found.min_visible_ns > 0 and found.lease_ttl_ns > found.min_visible_ns


def test_overlapping_sends_keep_the_badge_until_the_last_ends_and_say_who(indicator, clock):
    with indicator.sending("sight_understand", "cloud_paid", "screen_capture"):
        with indicator.sending("sight_understand", "cloud_paid", "screen_capture"):    # a hedge's second leg
            with indicator.sending("mind", "local_jprime", "screen_capture"):
                assert indicator.snapshot().active_sends == (
                    ("mind", "local_jprime", "screen_capture", 1), ("sight_understand", "cloud_paid", "screen_capture", 2))
            clock.ns += 700 * MS
        assert indicator.snapshot().sending                       # one leg still under way
    clock.ns += 1
    assert not indicator.snapshot().sending
    seqs = [s.state_seq for s in indicator.said]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)    # every state said is numbered, rising


def test_a_short_send_stays_visible_for_the_dwell_then_clears(indicator, clock):
    with indicator.sending("computer_use", "cloud_paid", "screen_capture"):
        clock.ns += 100 * MS                                       # a 100 ms upload
    assert indicator.snapshot().active_sends == (("computer_use", "cloud_paid", "screen_capture", 0),)
    clock.ns += 499 * MS
    assert indicator.snapshot().sending
    clock.ns += 1 * MS
    assert not indicator.snapshot().sending


def test_an_unchanged_state_is_not_said_again_but_a_renewal_is(indicator):
    indicator.changed()
    indicator.changed()
    assert len(indicator.said) == 1
    indicator._publish(True)
    assert [s.state_seq for s in indicator.said] == [1, 2]


def test_every_state_expires_unless_renewed(indicator, clock, rules):
    indicator.changed()
    assert indicator.said[-1].expires_at == clock.wall + rules.lease_ttl_ns / 1e9
    record = indicator.said[-1].record()
    assert not si.stale(record, now=clock.wall + 2.9) and si.stale(record, now=clock.wall + 3.1)


def test_renewals_while_busy_and_none_while_idle(clock, rules):
    async def go():
        made = si.Indicator(clock=clock.now, wall=clock.time)
        made.changed()                                             # on the loop: it keeps the loop
        idle = made._timer
        with made.sending("computer_use", "cloud_paid", "screen_capture"):
            busy = made._timer
        return idle, busy, made._next_ns(made.snapshot(), rules)
    idle, busy, after = asyncio.run(go())
    assert idle is None                                            # idle: nothing more is sent
    assert busy is not None                                        # sending: renewed before it expires
    assert after == 600 * MS                                       # then once more, when the dwell ends


def test_watching_follows_the_registries_and_clears_the_moment_sight_is_stopped(monkeypatch):
    monkeypatch.setattr(leases, "_REGISTRIES", leases.weakref.WeakSet())
    leases.SIGHT.reset_for_tests()
    heard = []
    remove = leases.on_sight_change(lambda: heard.append(leases.watching()))
    try:
        async def never(*_):  # nothing is started or stopped: the registry is filled by hand
            raise AssertionError("not started")
        registry = leases.Leases("test_sight", start=never, stop=never, linger_s=lambda _key: 0.0, sight=True)
        entry = leases._Entry("main", object())
        registry._register(entry)
        leases.SIGHT.latch("the operator's hotkey")
        leases.SIGHT.resume()
        registry._forget(entry)
        assert heard == [True, False, True, False]
    finally:
        remove()
        leases.SIGHT.reset_for_tests()


def test_watching_with_no_hud_connected_is_said_as_degraded(indicator, monkeypatch, caplog):
    monkeypatch.setattr(si, "_watching", lambda: True)
    monkeypatch.setattr(si, "_hud_connected", lambda: False)
    indicator.changed()
    indicator._publish(True)
    assert indicator.said[-1].degraded == "hud_unreachable"
    assert sum("no HUD is connected" in r.message for r in caplog.records) == 1       # said once


def test_an_unreadable_policy_still_says_the_state_as_degraded(clock, monkeypatch):
    monkeypatch.setattr(si, "settings", lambda: (_ for _ in ()).throw(ValueError("missing")))
    monkeypatch.setattr(si, "_watching", lambda: True)
    made = si.Indicator(clock=clock.now, wall=clock.time)
    with made.sending("mind", "local_jprime", "screen_capture"):
        state = made.snapshot()
    assert state.watching and state.sending and state.degraded == "policy_unreadable" and state.expires_at is None


# ------------------------------------------------------------------ the faces
def test_the_hud_frame_has_exactly_the_keys_jarviskit_decodes():
    swift = (REPO / "JARVIS-Apple/JARVISKit/Tests/JARVISKitTests/SightEventTests.swift").read_text()
    body = swift.split("// FRAME-BEGIN")[1].split("// FRAME-END")[0]
    literal = body.split('"""')[1]
    literal = re.sub(r"\\\(\w+\)", "0", literal)
    sent = si.payload(si.SightIndicatorState(1, True, True, (("a", "b", "c", 1),), True, "", 7, 1.0))
    assert set(json.loads(literal)) == set(sent)
    assert set(json.loads(literal)["active_sends"][0]) == set(sent["active_sends"][0])


def test_the_cockpit_shows_who_is_sending_from_every_live_process(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(si, "states_dir", lambda: tmp_path)
    live = si.SightIndicatorState(4, True, True, (("computer_use", "cloud_paid", "screen_capture", 2),), None,
                                  "hud_unreachable", os.getpid(), 4e9)
    si._write(live.record())
    si._write(si.SightIndicatorState(9, True, True, (), None, "", 2**22 + 7, 4e9).record())   # no such process
    truth = cockpit_truth._sight()
    assert truth["sight"]["watching"] and truth["sight"]["sending"] and not truth["sight"]["stale"]
    line = truth_header._sight(truth)
    assert line.startswith("WATCHING · SENDING computer_use -> cloud_paid (screen_capture) x2")
    assert "the HUD is not connected" in line
    assert tmp_path in cockpit_truth.watched()


def test_a_stale_state_is_said_stale_never_current(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(si, "states_dir", lambda: tmp_path)
    si._write(si.SightIndicatorState(4, True, True, (("mind", "local_jprime", "screen_capture", 1),), None, "",
                                     os.getpid(), 1.0).record())
    truth = cockpit_truth._sight()
    assert truth["sight"] == {**truth["sight"], "watching": False, "sending": False, "stale": True}
    assert truth_header._sight(truth) == "stale (a process stopped saying)"
    assert truth_header._sight({}) == ""


def test_while_sending_past_the_dwell_it_is_renewed_at_half_its_life(indicator, rules, monkeypatch):
    with indicator.sending("computer_use", "cloud_paid", "screen_capture"):
        assert indicator._next_ns(indicator.snapshot(), rules) == rules.lease_ttl_ns // 2
    monkeypatch.setattr(si, "_watching", lambda: True)
    assert indicator._next_ns(indicator.snapshot(), rules) == 600 * MS              # the dwell ends first


def test_a_process_that_serves_no_hud_is_not_said_degraded(indicator, monkeypatch):
    monkeypatch.setattr(si, "_watching", lambda: True)
    indicator.changed()                                            # _hud_connected: None (no stream here)
    assert indicator.said[-1].watching and indicator.said[-1].degraded == ""


def test_a_state_is_current_up_to_its_expiry_itself():
    assert not si.stale({"expires_at": 5.0}, now=5.0) and si.stale({"expires_at": 5.0}, now=5.000001)
    assert not si.stale({"expires_at": None}, now=1e12)


def test_overlapping_sends_are_seen_from_the_first_ones_start(indicator, clock):
    with indicator.sending("mind", "local_jprime", "screen_capture"):
        clock.ns += 500 * MS
        with indicator.sending("mind", "local_jprime", "screen_capture"):
            pass
    clock.ns += 100 * MS                                           # 600 ms since the first began
    assert not indicator.snapshot().sending


def test_only_a_live_processs_sends_are_named(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(si, "states_dir", lambda: tmp_path)
    si._write(si.SightIndicatorState(2, False, True, (("computer_use", "cloud_paid", "screen_capture", 1),), None, "",
                                     os.getpid(), 4e9).record())
    stale = si.SightIndicatorState(3, False, True, (("mind", "local_jprime", "screen_capture", 1),), None, "",
                                   os.getppid(), 1.0)
    si._write(stale.record())
    line = truth_header._sight(cockpit_truth._sight())
    assert "computer_use -> cloud_paid" in line and "mind ->" not in line and "stale" in line
