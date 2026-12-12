"""The dial's one seam (autonomy stage 1, operator 2026-12-07).

A saved ``explore`` held O+V at plan-only while the policy said
approval_required, and nothing could move it: ``/trust`` set the floor knob
of one process and never touched the controller or the saved dial, and the
store's ``remember()`` had no caller. Every dial change now goes through
``ProactiveModeStore.set_rung`` / ``reset``; a saved dial changed by another
process is taken live; a saved dial that holds autonomy below the policy is
said, never silent.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from backend.core import state_dirs
from backend.core.ouroboros.governance import proactive_mode as pm
from backend.core.ouroboros.governance import proactive_mode_store as st
from backend.core.ouroboros.governance import trust_repl


@pytest.fixture()
def dial(monkeypatch, tmp_path):
    """A store that booted against a private dial file; a fresh controller
    resting at the policy's floor; every switch the seam writes restored."""
    monkeypatch.setenv("JARVIS_PROACTIVE_MODE_ENABLED", "true")
    monkeypatch.setenv("JARVIS_MIN_RISK_TIER", "approval_required")
    monkeypatch.setenv("JARVIS_WORKSPACE_PROMOTION_ENABLED", "false")
    pm.reset_controller()
    st.reset_store()
    store = st.get_store()
    path = tmp_path / state_dirs.WORKSPACE_NAME / st.STATE_FILENAME
    store._location = st.StoreLocation(tmp_path, path, True, "writable")
    pm.get_controller().set_resting("approval_required")
    yield store, path
    pm.reset_controller()
    st.reset_store()


def _saved(path: Path):
    return json.loads(path.read_text())


# -- one seam --------------------------------------------------------------------------------------------


def test_a_persisted_rung_is_saved_whole_and_privately_and_takes_effect_at_once(dial):
    store, path = dial
    eff = store.set_rung("notify_apply", actor="operator:/trust", reason="testing")
    assert eff.name == "notify_apply" and pm.get_controller().voter(pm.PERSISTED_DIAL_VOTER_ID) == "notify_apply"
    assert os.environ["JARVIS_MIN_RISK_TIER"] == "notify_apply"
    saved = _saved(path)
    assert (saved["position"], saved["actor"], saved["reason"]) == ("notify_apply", "operator:/trust", "testing")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_the_stuck_explore_pin_is_moved_by_the_operator(dial):
    """THE bug: a saved explore could not be loosened from the cockpit."""
    store, _ = dial
    pm.get_controller().request(pm.PERSISTED_DIAL_VOTER_ID, "explore")
    assert not pm.mutation_permitted().permitted
    store.set_rung("approval_required", actor="operator:/trust")
    assert pm.get_controller().effective().name == "approval_required"
    assert pm.mutation_permitted().permitted


def test_a_session_request_tightens_but_never_loosens_the_saved_dial(dial):
    store, _ = dial
    store.set_rung("approval_required", actor="a")
    assert store.set_rung("watch", scope=st.SESSION, actor="a").name == "watch"
    store.reset(actor="a")
    store.set_rung("explore", actor="b")
    assert store.set_rung("safe_auto", scope=st.SESSION, actor="b").name == "explore"


def test_a_saved_rung_replaces_the_same_actors_session_request(dial):
    store, _ = dial
    store.set_rung("watch", scope=st.SESSION, actor="a")
    assert store.set_rung("notify_apply", actor="a").name == "notify_apply"


def test_a_session_request_is_not_saved(dial):
    store, path = dial
    store.set_rung("watch", scope=st.SESSION, actor="a")
    assert not path.exists()


@pytest.mark.parametrize("rung,scope", [("nonsense", st.PERSISTED), ("promote", st.PERSISTED),
                                        ("watch", "forever")])
def test_what_the_host_cannot_occupy_is_refused_and_nothing_changes(dial, rung, scope):
    store, path = dial
    with pytest.raises(ValueError):
        store.set_rung(rung, scope=scope, actor="a")
    assert pm.get_controller().voter(pm.PERSISTED_DIAL_VOTER_ID) is None and not path.exists()


# -- reset ------------------------------------------------------------------------------------------------


def test_reset_rests_at_the_policys_floor_even_after_a_dial_cleared_the_knob(dial):
    """apply_effects writes the EFFECTIVE floor back into JARVIS_MIN_RISK_TIER
    (safe_auto removes it): read live, a reset would rest at safe_auto."""
    store, path = dial
    store.set_rung("safe_auto", actor="a")
    assert "JARVIS_MIN_RISK_TIER" not in os.environ
    assert store.reset(actor="a").name == "approval_required"
    assert _saved(path)["position"] is None
    assert os.environ["JARVIS_MIN_RISK_TIER"] == "approval_required"


async def test_a_cleared_dial_starts_at_first_contact_without_a_warning(dial, monkeypatch, caplog):
    store, path = dial
    monkeypatch.setenv("JARVIS_PROACTIVE_MODE_FIRST_CONTACT", "approval_required")
    store.reset(actor="a")

    async def _here(cwd=None):
        return store._location
    monkeypatch.setattr(st, "locate", _here)
    assert await store.hydrate() == "approval_required"
    assert "not on the ladder" not in caplog.text


def test_a_process_that_never_booted_saves_nothing_and_says_so(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_MIN_RISK_TIER", "approval_required")
    pm.reset_controller()
    st.reset_store()
    try:
        st.get_store().set_rung("notify_apply", actor="a")
        assert "no saved dial in this process" in st.get_store().snapshot()["degraded"]
        assert "not saved" in trust_repl.dispatch_trust_command("/trust status").text
    finally:
        pm.reset_controller()
        st.reset_store()


# -- the clamp is said -------------------------------------------------------------------------------------


@pytest.mark.parametrize("saved,said", [("explore", True), ("watch", True), ("approval_required", False),
                                        ("safe_auto", False)])
def test_a_saved_dial_below_the_policy_is_said(dial, saved, said):
    pm.get_controller().request(pm.PERSISTED_DIAL_VOTER_ID, saved)
    notice = pm.clamp_notice()
    assert bool(notice) is said
    if said:
        assert notice == f"clamped to {saved} by saved dial (/trust reset to clear)"
        assert notice in trust_repl.floor_chip()
        assert notice in trust_repl.dispatch_trust_command("/trust").text


def test_a_session_tightening_is_not_called_a_saved_clamp(dial):
    store, _ = dial
    store.set_rung("approval_required", actor="a")
    store.set_rung("watch", scope=st.SESSION, actor="a")
    assert pm.clamp_notice() == ""


def test_no_clamp_is_said_while_the_ladder_is_off(dial, monkeypatch):
    monkeypatch.setenv("JARVIS_PROACTIVE_MODE_ENABLED", "false")
    pm.get_controller().request(pm.PERSISTED_DIAL_VOTER_ID, "explore")
    assert pm.clamp_notice() == ""


# -- /trust and Shift+Tab are the same seam -----------------------------------------------------------------


def test_trust_reset_and_session_go_through_the_seam(dial):
    store, path = dial
    trust_repl.dispatch_trust_command("/trust explore")
    assert _saved(path)["position"] == "explore"
    out = trust_repl.dispatch_trust_command("/trust reset")
    assert out.ok and "reset" in out.text and _saved(path)["position"] is None
    out = trust_repl.dispatch_trust_command("/trust watch --session")
    assert out.ok and pm.get_controller().effective().name == "watch" and _saved(path)["position"] is None


def test_the_cycle_saves_under_its_own_actor(dial):
    _, path = dial
    trust_repl.dispatch_trust_command("/trust safe_auto")
    trust_repl.dispatch_trust_command("/trust cycle")
    assert (_saved(path)["position"], _saved(path)["actor"]) == ("notify_apply", "operator:cycle")


def test_a_held_request_says_what_holds_it(dial):
    store, _ = dial
    store.set_rung("watch", scope=st.SESSION, actor="other")
    assert "held at watch" in trust_repl.dispatch_trust_command("/trust notify_apply").text


def test_the_saved_dial_is_written_by_the_shared_atomic_writer():
    from tests.source_probe import code_of
    assert "atomic_update_json" in code_of(st.ProactiveModeStore._write)


# -- boot and live sync ----------------------------------------------------------------------------------


async def test_boot_fixes_the_resting_rung_first_then_takes_the_saved_dial(dial, monkeypatch):
    store, path = dial
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"position": "explore"}))

    async def _here(cwd=None):
        return store._location
    monkeypatch.setattr(st, "locate", _here)
    pm.reset_controller()
    eff = await store.boot()
    assert eff.name == "explore" and pm.get_controller().resting().name == "approval_required"
    assert pm.clamp_notice().startswith("clamped to explore")


async def test_a_dial_saved_by_another_process_is_taken(dial):
    store, path = dial
    store.set_rung("approval_required", actor="a")
    await store.settled()
    path.write_text(json.dumps({"position": "watch"}))
    await store._adopt(path)
    assert pm.get_controller().effective().name == "watch"
    path.write_text(json.dumps({"position": None}))
    await store._adopt(path)
    assert pm.get_controller().voter(pm.PERSISTED_DIAL_VOTER_ID) is None


async def _booted(store, path, monkeypatch, saved, *, resting="notify_apply", first="watch"):
    """Boot against *saved* with a resting rung and a first-contact rung that
    differ, so losing the boot rung shows."""
    monkeypatch.setenv("JARVIS_MIN_RISK_TIER", resting)
    monkeypatch.setenv("JARVIS_PROACTIVE_MODE_FIRST_CONTACT", first)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved))

    async def _here(cwd=None):
        return store._location
    monkeypatch.setattr(st, "locate", _here)
    pm.reset_controller()
    return await store.boot()


@pytest.mark.parametrize("saved", [{"position": None}, {}, {"position": ""}])
async def test_a_cleared_dial_keeps_its_boot_rung_at_every_look(dial, monkeypatch, saved):
    store, path = dial
    assert (await _booted(store, path, monkeypatch, saved)).name == "watch"
    for _ in range(2):
        await store._adopt(path)
        assert pm.get_controller().voter(pm.PERSISTED_DIAL_VOTER_ID) == "watch"
        assert pm.get_controller().effective().name == "watch"


async def test_a_dial_cleared_elsewhere_returns_to_the_boot_rung_not_the_resting_one(dial, monkeypatch):
    store, path = dial
    await _booted(store, path, monkeypatch, {"position": None})
    path.write_text(json.dumps({"position": "explore"}))
    await store._adopt(path)
    assert pm.get_controller().effective().name == "explore"
    path.write_text(json.dumps({"position": None}))
    await store._adopt(path)
    assert pm.get_controller().effective().name == "watch"


async def test_the_boot_rung_is_fixed_once_at_boot(dial, monkeypatch):
    store, path = dial
    await _booted(store, path, monkeypatch, {"position": "explore"})
    monkeypatch.setenv("JARVIS_PROACTIVE_MODE_FIRST_CONTACT", "approval_required")
    path.write_text(json.dumps({"position": None}))
    await store._adopt(path)
    assert pm.get_controller().voter(pm.PERSISTED_DIAL_VOTER_ID) == "watch"


async def test_a_reset_lands_where_a_restart_after_it_would(dial, monkeypatch):
    store, path = dial
    await _booted(store, path, monkeypatch, {"position": "notify_apply"})
    after_reset = store.reset(actor="a").name
    await store.settled()
    assert _saved(path)["position"] is None
    pm.reset_controller()
    assert after_reset == (await store.boot()).name == "watch"


def test_trust_leaves_no_dial_position_in_the_environment(dial, monkeypatch):
    monkeypatch.delenv("JARVIS_PROACTIVE_MODE_POSITION", raising=False)
    trust_repl.dispatch_trust_command("/trust notify_apply")
    trust_repl.dispatch_trust_command("/trust reset")
    assert "JARVIS_PROACTIVE_MODE_POSITION" not in os.environ
    assert not hasattr(trust_repl, "_ENV_DIAL_POSITION")


async def test_a_rung_off_the_ladder_from_elsewhere_is_not_taken(dial):
    store, path = dial
    store.set_rung("notify_apply", actor="a")
    await store.settled()
    path.write_text(json.dumps({"position": "everything"}))
    await store._adopt(path)
    assert pm.get_controller().effective().name == "notify_apply"


async def test_an_unreadable_dial_from_elsewhere_changes_nothing(dial):
    store, path = dial
    store.set_rung("notify_apply", actor="a")
    await store.settled()
    path.write_text("{half")
    await store._adopt(path)
    assert pm.get_controller().effective().name == "notify_apply"


async def test_follow_takes_a_change_as_it_is_written(dial):
    store, path = dial
    store.set_rung("approval_required", actor="a")
    await store.settled()
    task = asyncio.create_task(store.follow())
    try:
        await asyncio.sleep(0.2)
        path.write_text(json.dumps({"position": "watch"}))
        for _ in range(100):
            if pm.get_controller().effective().name == "watch":
                break
            await asyncio.sleep(0.05)
        assert pm.get_controller().effective().name == "watch"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_without_a_file_watch_the_look_is_adaptive_and_from_policy(dial, monkeypatch, tmp_path):
    from backend.core import file_watch
    monkeypatch.setattr(file_watch, "available", lambda: False)
    monkeypatch.setattr(st, "_dial_policy", lambda: {"poll_s": [0.01, 0.04]})
    target = tmp_path / "d.json"
    seen = []

    async def _watch():
        async for changed in st._changes(target):
            seen.append(changed)
    task = asyncio.create_task(_watch())
    await asyncio.sleep(0.05)
    target.write_text("{}")
    await asyncio.sleep(0.2)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(seen) == 2


async def test_without_a_file_watch_or_a_poll_policy_it_says_so_and_ends(monkeypatch, tmp_path, caplog):
    from backend.core import file_watch
    monkeypatch.setattr(file_watch, "available", lambda: False)
    monkeypatch.setattr(st, "_dial_policy", lambda: {})
    caplog.set_level("INFO")
    assert [c async for c in st._changes(tmp_path / "d.json")] == []
    assert "taken at the next start" in caplog.text


def test_the_daemon_boots_the_dial_through_the_seam_and_follows_it():
    from tests.source_probe import code_of
    from backend.core.ouroboros.governance import governed_loop_service as gls
    code = code_of(gls)
    assert "_pm_store().boot()" in code and "_pm_store().follow()" in code
    assert "_dial_follow_task" in code and "_dial_task.cancel()" in code


# -- the attach line carries the clamp (the organism's own report) -------------------------------------------


def test_the_organism_reports_the_whole_dial_and_the_header_says_it(dial):
    from backend.core.ouroboros.battle_test import cockpit_truth
    from backend.core.ouroboros.ui import truth_header
    pm.get_controller().request(pm.PERSISTED_DIAL_VOTER_ID, "explore")
    view = cockpit_truth._dial()["dial"]
    assert view == {"effective": "explore", "resting": "approval_required", "saved": "explore", "session": None,
                    "clamp": "clamped to explore by saved dial (/trust reset to clear)"}
    line = truth_header.line({"dial": view})
    assert "trust explore (saved explore) -- clamped to explore by saved dial (/trust reset to clear)" in line


def test_a_session_request_reaches_the_attach_line_from_the_daemon(dial):
    from backend.core.ouroboros.battle_test import cockpit_truth
    from backend.core.ouroboros.ui import truth_header
    store, _ = dial
    store.set_rung("approval_required", actor="a")
    store.set_rung("watch", scope=st.SESSION, actor="b")
    store.set_rung("explore", scope=st.SESSION, actor="c")
    view = cockpit_truth._dial()["dial"]
    assert (view["effective"], view["saved"], view["session"], view["clamp"]) == \
        ("watch", "approval_required", "watch", "")
    assert "trust watch (saved approval_required, session watch)" in truth_header.line({"dial": view})


def test_at_rest_the_header_says_nothing_of_the_dial(dial):
    from backend.core.ouroboros.battle_test import cockpit_truth
    from backend.core.ouroboros.ui import truth_header
    view = cockpit_truth._dial()["dial"]
    assert view["effective"] == view["resting"] == "approval_required"
    assert truth_header.line({"dial": view}) == ""
    assert truth_header.line({"dial": {"effective": 3}}) == ""


def test_with_the_ladder_off_nothing_is_reported(dial, monkeypatch):
    from backend.core.ouroboros.battle_test import cockpit_truth
    monkeypatch.setenv("JARVIS_PROACTIVE_MODE_ENABLED", "false")
    assert cockpit_truth._dial() == {}


def test_the_client_never_reads_the_saved_dial_itself():
    import pathlib
    root = pathlib.Path(pm.__file__).parents[1]
    for sub in ("cli", "ui"):
        for f in (root / sub).glob("*.py"):
            assert "proactive_mode_store" not in f.read_text(), f


def test_the_dial_tunings_are_the_policys(monkeypatch):
    monkeypatch.setattr(st, "_dial_policy", lambda: {"write_timeout_s": 3, "shutdown_flush_timeout_s": 4})
    assert (st.write_timeout_s(), st.shutdown_flush_timeout_s()) == (3.0, 4.0)
    monkeypatch.setattr(st, "_dial_policy", lambda: {})
    with pytest.raises(ValueError):
        st.shutdown_flush_timeout_s()


def test_without_its_tuning_a_save_is_refused_and_said(dial, monkeypatch):
    store, path = dial
    monkeypatch.setattr(st, "_dial_policy", lambda: {})
    store.set_rung("notify_apply", actor="a")
    assert not path.exists() and "write_timeout_s" in store.snapshot()["degraded"]
    assert pm.get_controller().effective().name == "notify_apply"     # the live effect still holds


def test_the_real_policy_carries_the_dial_tunings():
    assert st.write_timeout_s() > 0 and st.shutdown_flush_timeout_s() > 0
    assert len(st._dial_policy()["poll_s"]) == 2


def test_a_dial_change_resends_the_header(dial):
    from backend.core.ouroboros.battle_test import cockpit_truth
    _, path = dial
    assert path in cockpit_truth.watched(root=path.parent.parent)


@pytest.mark.parametrize("loc,said", [
    (lambda tmp: st.StoreLocation(tmp, tmp / state_dirs.WORKSPACE_NAME / st.STATE_FILENAME, False, "read-only volume"),
     "read-only volume"),
    (lambda tmp: st.StoreLocation(None, None, False, "not a tracked checkout"), "not a tracked checkout"),
])
def test_a_dial_that_cannot_be_written_is_said_never_written(dial, tmp_path, loc, said):
    store, path = dial
    store._location = loc(tmp_path)
    store.set_rung("notify_apply", actor="a")
    assert not path.exists()
    assert said in store.snapshot()["degraded"]


async def test_the_poll_backs_off_while_nothing_changes(tmp_path, monkeypatch):
    path = tmp_path / "proactive_mode.json"
    path.write_text("{}")
    waits = []

    class _Done(Exception):
        pass

    async def _sleep(s):
        waits.append(s)
        if len(waits) >= 4:
            raise _Done
    gen = st._polled(path, 1.0, 4.0)
    assert await gen.__anext__() is True            # the first look always reports
    monkeypatch.setattr(st.asyncio, "sleep", _sleep)
    with pytest.raises(_Done):
        await gen.__anext__()
    assert waits == [1.0, 2.0, 4.0, 4.0]


def test_the_daemons_report_carries_the_dial(dial):
    from backend.core.ouroboros.battle_test import cockpit_truth
    pm.get_controller().request(pm.PERSISTED_DIAL_VOTER_ID, "explore")
    assert cockpit_truth.snapshot()["dial"]["effective"] == "explore"


# -- mutation pass (2026-12-07): what the seam must not lose ------------------------------------------------


def test_a_rung_is_taken_whatever_its_case_or_spacing(dial):
    store, path = dial
    assert store.set_rung(" Notify_Apply ", actor="a").name == "notify_apply"
    assert _saved(path)["position"] == "notify_apply"


def test_a_failed_write_keeps_the_effect_says_why_and_clears_once_a_write_lands(dial, monkeypatch):
    from backend.core import state_dirs
    store, path = dial
    real = state_dirs.atomic_update_json

    def _full(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(state_dirs, "atomic_update_json", _full)
    assert store.set_rung("notify_apply", actor="a").name == "notify_apply"
    assert "disk full" in store.snapshot()["degraded"]
    monkeypatch.setattr(state_dirs, "atomic_update_json", real)
    store.set_rung("approval_required", actor="a")
    assert store.snapshot()["degraded"] == "" and _saved(path)["position"] == "approval_required"


async def test_a_dial_taken_from_elsewhere_moves_the_risk_floor(dial):
    store, path = dial
    store.set_rung("notify_apply", actor="a")
    await store.settled()
    path.write_text(json.dumps({"position": "watch"}))
    await store._adopt(path)
    assert os.environ["JARVIS_MIN_RISK_TIER"] == "approval_required"


async def test_our_own_save_read_back_is_not_news(dial, caplog):
    store, path = dial
    caplog.set_level("INFO")
    store.set_rung("notify_apply", actor="a")
    await store.settled()
    await store._adopt(path)
    assert "changed elsewhere" not in caplog.text


@pytest.mark.parametrize("saved", [{"position": "explore"}, {"position": None}, {}])
async def test_the_booted_dial_read_back_is_not_news(dial, monkeypatch, caplog, saved):
    """A cleared dial read back after boot is no change either: the boot rung
    stands and nothing is announced."""
    store, path = dial
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(saved))

    async def _here(cwd=None):
        return store._location
    monkeypatch.setattr(st, "locate", _here)
    caplog.set_level("INFO")
    await store.boot()
    await store._adopt(path)
    assert "changed elsewhere" not in caplog.text


async def test_a_malformed_poll_policy_is_no_poll(monkeypatch, tmp_path, caplog):
    from backend.core import file_watch
    monkeypatch.setattr(file_watch, "available", lambda: False)
    monkeypatch.setattr(st, "_dial_policy", lambda: {"poll_s": [0.5]})
    caplog.set_level("INFO")
    assert [c async for c in st._changes(tmp_path / "d.json")] == []
    assert "taken at the next start" in caplog.text
