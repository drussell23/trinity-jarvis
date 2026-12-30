"""The hands' ledger keeps structure only: what was done, never a word of it.

Senses -> O+V, the hands. The kernel's hands close an operation; the ledger
(``backend.core.hands_ledger``) keeps its kind, outcome, the control's
Accessibility role, the app's bundle identifier, whose display, how long its
effect took to show and the code that carried it out. The canary tests run
goals through the real hands loop against the scripted stand-in app of
tests/core/test_app_hands.py -- nothing touches an app -- with a marked word
in every place a person's words can be, and read the file's bytes.
"""
from __future__ import annotations

import asyncio
import json
import stat
import threading
import time
from typing import Any, Dict, List

import pytest

from backend.core import app_hands as h
from backend.core import desktop_open, policy_file
from backend.core import hands_ledger as hl
from backend.ghost_hands import running_apps
from tests.core.test_app_hands import Actuator, Gate, brain_says, run
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture

CANARY = "zebrafinch"
HERE = "backend/core/app_hands.py in _carry_out"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    async def open_app(name):                                    # the app is "open": no real launcher
        return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: "com.apple.notes")
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0.2")
    h.reset_for_tests()
    hl.reset_for_tests()
    yield
    h.reset_for_tests()
    hl.reset_for_tests()


def step(**over: Any) -> Dict[str, Any]:
    return {"action": "press", "outcome": "done", "verified": True, "role": "AXButton", "pid": 501, "ghost": False,
            "settle_ms": 41.26, "judged_in": HERE, "at": 1000.0, **over}


# ------------------------------------------------------------------ one record: closed vocabularies and shapes
def test_a_record_holds_exactly_the_declared_fields_and_nothing_else():
    entry = hl.entry_of(**step())
    assert set(entry) == set(hl.fields())
    assert entry == {"at": 1000.0, "session": entry["session"], "action_kind": "press", "outcome": "done",
                     "ax_role": "AXButton", "app_bundle_id": "com.apple.notes", "display_scope": "user",
                     "settle_ms": 41.3, "menu_trapped": False, "editable_focus": False, "judged_in": HERE,
                     "turn": None}                                           # done for no spoken turn
    from backend.core.run_id import RUN
    assert entry["session"] == RUN and hl.structural(entry)


def test_the_vocabularies_are_the_hands_own_and_the_causal_ledgers():
    from backend.vision.causal_ledger import UNDONE
    assert hl.actions() == tuple(h._ACTING)
    assert set(hl.outcomes()) == {"done", "failed", "refused", UNDONE, hl.UNVERIFIED}


@pytest.mark.parametrize("over", [{"action": "done"}, {"action": f"press {CANARY}"}, {"action": None},
                                  {"outcome": "under way"}, {"outcome": CANARY}, {"outcome": ""}])
def test_an_operation_or_outcome_outside_its_vocabulary_is_not_kept_at_all(over):
    assert hl.entry_of(**step(**over)) is None
    assert hl.keep_now(**step(**over)) is False and hl.records() == []


def test_an_operation_done_and_not_seen_is_unverified():
    assert hl.entry_of(**step(verified=False))["outcome"] == hl.UNVERIFIED
    assert hl.entry_of(**step(verified=None))["outcome"] == "done"
    assert hl.entry_of(**step(outcome="failed", verified=False))["outcome"] == "failed"


@pytest.mark.parametrize("role", ["button", f"AX{CANARY} said", "AX", "AXButton\n", "", None, 7, "AX Button",
                                  "AX" + "a" * 49])
def test_a_role_that_is_not_the_systems_constant_is_kept_as_none(role):
    assert hl.entry_of(**step(role=role))["ax_role"] is None


def test_a_role_is_kept_as_the_systems_constant():
    assert hl.entry_of(**step(role="AXTextArea"))["ax_role"] == "AXTextArea"


@pytest.mark.parametrize("named", [f"Notes {CANARY}", "notes", "", "com.apple.notes extra", "com..notes",
                                   "COM.Apple.Notes", "com.apple.notes\n"])
def test_a_bundle_that_is_not_an_identifier_is_kept_as_none(monkeypatch, named):
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: named)
    assert hl.entry_of(**step())["app_bundle_id"] is None


@pytest.mark.parametrize("pid", [None, 0, -4, True, "501", 5.0])
def test_no_app_is_asked_for_a_pid_that_is_not_one(monkeypatch, pid):
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: pytest.fail("asked"))
    assert hl.entry_of(**step(pid=pid))["app_bundle_id"] is None


def test_an_app_that_cannot_be_asked_is_kept_as_none(monkeypatch):
    def gone(pid):
        raise RuntimeError("no LaunchServices")
    monkeypatch.setattr(running_apps, "bundle_of", gone)
    assert hl.entry_of(**step())["app_bundle_id"] is None


@pytest.mark.parametrize("place", [f"backend/core/app_hands.py in _carry_out and {CANARY}", CANARY, "",
                                   "/etc/passwd in f", "backend/x.py", "backend/x.txt in f", None, 3])
def test_a_place_that_is_not_a_file_and_a_function_is_kept_as_none(place):
    kept = hl.entry_of(**step(judged_in=place))["judged_in"]
    assert kept is None or kept == "/etc/passwd in f"            # a path's shape; the sense refuses what is not the repo's


@pytest.mark.parametrize("given,kept", [(12.34, 12.3), (0, 0.0), (7, 7.0), (None, None), (-1, None), (True, None),
                                        ("12", None), (float("inf"), None), (float("nan"), None)])
def test_the_time_to_show_is_a_number_of_zero_or_more_or_none(given, kept):
    assert hl.entry_of(**step(settle_ms=given))["settle_ms"] == kept


@pytest.mark.parametrize("given,scope", [(True, "ghost"), (False, "user"), (None, "user"), ("yes", "user"), (1, "user")])
def test_the_display_is_jarviss_own_only_when_it_is_said_so(given, scope):
    assert hl.entry_of(**step(ghost=given))["display_scope"] == scope and set(hl.SCOPES) == {"ghost", "user"}


def test_the_flags_are_true_only_when_true():
    entry = hl.entry_of(**step(menu_trapped=True, editable_focus=True))
    assert entry["menu_trapped"] is True and entry["editable_focus"] is True
    entry = hl.entry_of(**step(menu_trapped="yes", editable_focus=1))
    assert entry["menu_trapped"] is False and entry["editable_focus"] is False


def test_a_record_closes_now_unless_it_says_when():
    before = time.time()
    assert before <= hl.entry_of(**{k: v for k, v in step().items() if k != "at"})["at"] <= time.time()


# ------------------------------------------------------------------ what a reader may count
def test_only_what_the_ledger_could_have_written_is_structural():
    good = hl.entry_of(**step())
    assert hl.structural(good)
    assert hl.structural({**good, "ax_role": None, "app_bundle_id": None, "judged_in": None, "settle_ms": None})
    for bad in ({**good, "said": "typed milk"}, {k: v for k, v in good.items() if k != "judged_in"},
                {**good, "action_kind": f"type {CANARY}"}, {**good, "outcome": "fine"},
                {**good, "display_scope": "desk"}, {**good, "ax_role": f"the {CANARY} button"},
                {**good, "app_bundle_id": f"Notes {CANARY}"}, {**good, "judged_in": f"said {CANARY}"},
                {**good, "menu_trapped": "no"}, {**good, "editable_focus": 0}, {**good, "session": CANARY},
                {**good, "session": 7}, {**good, "settle_ms": "soon"}, {**good, "settle_ms": True},
                "a line", None, []):
        assert not hl.structural(bad), bad


# ------------------------------------------------------------------ the file
def test_the_ledger_is_owner_only_in_the_users_state_and_read_back(tmp_path):
    now = time.time()
    assert hl.keep_now(**step(at=now - 1)) and hl.keep_now(**step(action="type", outcome="failed", at=now))
    path = hl.ledger_path()
    from backend.core.state_dirs import get as state_dirs
    assert path == state_dirs().data_dir / "hands" / hl.NAME and path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema"] == hl.SCHEMA == "hands_steps.1"
    hl.reset_for_tests()                                         # another process: read from the file
    assert [r["action_kind"] for r in hl.records()] == ["press", "type"]
    assert all(hl.structural(r) for r in hl.records())


def test_the_bounds_are_the_policys_and_nothing_is_kept_without_them(monkeypatch, caplog):
    assert hl.bounds() == {"max_records": int(policy_file.section("hands_ledger")["max_records"]),
                           "max_age_s": float(policy_file.section("hands_ledger")["max_age_s"])}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: {"max_records": 2, "max_age_s": 50.0}
                        if n == "hands_ledger" else real(n, *a, **k))
    now = time.time()
    for at in (now - 2, now - 1, now):
        assert hl.keep_now(**step(at=at))
    assert [r["at"] for r in hl.records(now=now)] == [now - 1, now]             # by count
    assert [r["at"] for r in hl.records(now=now + 49.5)] == [now]               # by age
    for broken in ({}, {"max_records": 0, "max_age_s": 5}, {"max_records": 2.5, "max_age_s": 5},
                   {"max_records": 2, "max_age_s": -1}, {"max_records": True, "max_age_s": 5},
                   {"max_records": 2}, {"max_records": 2, "max_age_s": float("inf")}):
        monkeypatch.setattr(policy_file, "section", lambda n, *a, _b=broken, **k: dict(_b)
                            if n == "hands_ledger" else real(n, *a, **k))
        assert hl.bounds() is None and hl.keep_now(**step(at=time.time())) is False
    assert sum("no operation is kept" in r.getMessage() for r in caplog.records) == 1       # said once

    def unreadable(n, *a, **k):
        raise OSError("no policy")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert hl.bounds() is None


def test_shared_bounds_validation_names_what_does_not_hold():
    from backend.core.bounded_ledger import BoundedLedger
    assert BoundedLedger.bounds_of({"max_records": 5, "max_age_s": 1.5, "other": 1}) == {"max_records": 5,
                                                                                        "max_age_s": 1.5}
    for declared, why in ((None, "no bounds"), ([], "no bounds"), ({"max_records": "5", "max_age_s": 1}, "max_records"),
                          ({"max_records": 5, "max_age_s": 0}, "max_age_s"),
                          ({"max_records": 5.5, "max_age_s": 1}, "whole number")):
        with pytest.raises(ValueError, match=why):
            BoundedLedger.bounds_of(declared)


def test_a_write_from_the_loop_is_made_off_it_stamped_when_it_closed_and_held_until_done(monkeypatch):
    threads: List[str] = []
    real = hl._LEDGER.keep

    def kept(entry, **kw):
        threads.append(threading.current_thread().name)
        return real(entry, **kw)
    monkeypatch.setattr(hl._LEDGER, "keep", kept)

    async def go():
        loop_thread = threading.current_thread().name
        before = time.time()
        pending = hl.keep_soon(**{k: v for k, v in step().items() if k != "at"})
        after = time.time()
        assert pending is not None and pending in hl._PENDING
        await hl.settled()
        assert not hl._PENDING and threads and threads[0] != loop_thread
        assert before <= hl.records()[0]["at"] <= after           # when it closed, not when it was written
    asyncio.run(go())


def test_a_write_from_the_loop_carries_the_time_it_closed_to_the_worker(monkeypatch):
    given: List[Dict[str, Any]] = []
    monkeypatch.setattr(hl, "keep_now", lambda **step: given.append(step) or True)

    async def go():
        before = time.time()
        hl.keep_soon(action="press", outcome="done")
        after = time.time()
        await hl.settled()
        assert before <= given[0]["at"] <= after
        hl.keep_soon(action="press", outcome="done", at=5.0)
        await hl.settled()
        assert given[1]["at"] == 5.0                              # one it was given is kept
    asyncio.run(go())


def test_the_ledger_lives_in_the_users_data_not_the_runtime_folder(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from backend.core import state_dirs
    monkeypatch.setattr(state_dirs, "get", lambda: SimpleNamespace(data_dir=tmp_path / "data",
                                                                   runtime_dir=tmp_path / "runtime"))
    assert hl.ledger_path() == tmp_path / "data" / "hands" / "causal_ledger.json"


def test_without_a_loop_nothing_is_kept_and_nothing_raises():
    assert hl.keep_soon(**step()) is None and hl.records() == []


def test_a_write_that_fails_is_not_a_fault_of_the_hands(monkeypatch):
    def broken(entry, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(hl._LEDGER, "keep", broken)
    assert hl.keep_now(**step()) is False


# ------------------------------------------------------------------ the hands write it: every close, structure only
NOTES = {"elements": [{"id": "e1", "kind": f"{CANARY} button", "role": "AXButton", "label": f"New {CANARY} Note",
                       "can": ["press"]},
                      {"id": "e2", "kind": "text entry area", "role": "AXTextArea", "label": f"{CANARY} body",
                       "value": "", "can": ["press", "set"]}],
         "window": f"{CANARY} window"}
WRITTEN = {"elements": [NOTES["elements"][0], {**NOTES["elements"][1], "value": f"buy {CANARY} milk",
                                               "focused": True}],
           "window": f"{CANARY} window"}


def kept_after(act, brain, goal=f"write buy {CANARY} milk in a new note") -> List[Dict[str, Any]]:
    out = run(act, Gate(), brain, goal=goal)
    hl.reset_for_tests()                                         # as O+V reads it: from the file
    return out, hl.records()


def test_each_operation_the_hands_close_is_kept_with_its_structure():
    brain = brain_says({"op": "press", "id": "e1"},
                       {"op": "type", "id": "e2", "text": f"buy {CANARY} milk", "mode": "replace_all"},
                       {"op": "done", "summary": f"Wrote buy {CANARY} milk."})
    out, records = kept_after(Actuator([NOTES, NOTES, WRITTEN], reflect=True), brain)
    assert out.ok
    assert [(r["action_kind"], r["ax_role"], r["app_bundle_id"], r["display_scope"], r["judged_in"])
            for r in records] == [("press", "AXButton", "com.apple.notes", "user", HERE),
                                  ("type", "AXTextArea", "com.apple.notes", "user", HERE)]
    assert records[-1]["outcome"] == "done" and records[-1]["editable_focus"] is True
    assert all(hl.structural(r) and r["settle_ms"] is not None and r["settle_ms"] >= 0 for r in records)


def test_not_one_word_of_the_user_the_app_or_the_goal_reaches_the_file():
    """The canary: the marked word is in the goal, the text typed, every
    control's kind, label and value, the window's title, the summary and the
    app's own answers -- and nowhere in the ledger's bytes."""
    class Wordy(Actuator):
        async def request(self, cmd, *, timeout=None):
            answer = await super().request(cmd, timeout=timeout)
            if cmd["cmd"] == "ax_act" and cmd.get("op") == "press":
                return {"ok": False, "error": f"the {CANARY} control refused"}
            return answer
    brain = brain_says({"op": "type", "id": "e2", "text": f"buy {CANARY} milk", "mode": "replace_all"},
                       {"op": "keys", "keys": "cmd+s"},
                       {"op": "press", "id": "e1"},
                       {"op": "fail", "summary": f"The {CANARY} note would not save."})
    out, records = kept_after(Wordy([NOTES, WRITTEN], reflect=True), brain)
    assert out.ended == h.FAILED and len(records) >= 3
    assert {"type", "keys", "press"} <= {r["action_kind"] for r in records}
    assert "failed" in {r["outcome"] for r in records}
    raw = hl.ledger_path().read_bytes().lower()
    assert CANARY.encode() not in raw
    for word in (b"milk", b"note", b"body", b"window", b"refused", b"cmd+s", b"write", b"buy"):
        assert word not in raw.replace(b"com.apple.notes", b""), word
    assert all(hl.structural(r) for r in records)
    allowed = set(hl.actions()) | set(hl.outcomes()) | set(hl.SCOPES) | {"AXButton", "AXTextArea", "com.apple.notes",
                                                                         HERE}
    for record in records:
        said = {v for k, v in record.items() if isinstance(v, str) and k != "session"}
        assert said <= allowed, said


def test_a_key_press_is_kept_with_the_role_of_the_control_that_has_the_cursor():
    cursor = {"elements": [{**NOTES["elements"][1], "focused": True, "caret": 0, "chars": 4}]}
    moved = {"elements": [{**NOTES["elements"][1], "focused": True, "caret": 4, "chars": 4}]}
    brain = brain_says({"ops": [{"op": "keys", "keys": "cmd+down"}], "finish_if_verified": True, "summary": "ok"})
    _out, records = kept_after(Actuator([cursor, moved]), brain)
    assert [(r["action_kind"], r["ax_role"], r["outcome"], r["editable_focus"]) for r in records] == [
        ("keys", "AXTextArea", "done", True)]


def test_a_cursor_on_a_control_that_cannot_be_written_into_is_not_editable_focus():
    button = {"id": "e1", "kind": "button", "role": "AXButton", "label": "Play", "can": ["press"], "focused": True}
    before = {"elements": [button], "window": "A"}
    after = {"elements": [button], "window": "B"}
    brain = brain_says({"ops": [{"op": "keys", "keys": "space"}], "finish_if_verified": True, "summary": "ok"})
    _out, records = kept_after(Actuator([before, after]), brain)
    assert [(r["action_kind"], r["ax_role"], r["editable_focus"]) for r in records] == [("keys", "AXButton", False)]


def test_an_operation_that_shows_no_effect_is_kept_unverified():
    still = {"elements": [{**NOTES["elements"][1], "focused": True, "caret": 4, "chars": 4}]}
    brain = brain_says({"ops": [{"op": "keys", "keys": "cmd+down"}], "finish_if_verified": True, "summary": "ok"},
                       {"op": "fail", "summary": "it would not move"})
    _out, records = kept_after(Actuator([still]), brain)
    assert [(r["action_kind"], r["outcome"]) for r in records] == [("keys", hl.UNVERIFIED)]


def test_an_operation_that_opens_a_menu_instead_is_kept_as_trapped():
    row = {"elements": [{"id": "e1", "kind": "row", "role": "AXRow", "label": f"{CANARY} list", "can": ["press"]}]}
    menu = {**row, "menu": {"items": [f"Delete {CANARY}", "Pin"]}}

    class Menus(Actuator):
        async def request(self, cmd, *, timeout=None):
            if cmd["cmd"] == "ax_menu_close":
                self.sent.append(dict(cmd))
                self.views = [row]
                return {"ok": True, "closed": True}
            return await super().request(cmd, timeout=timeout)
    brain = brain_says({"op": "press", "id": "e1"}, {"op": "fail", "summary": "it opened a menu"})
    _out, records = kept_after(Menus([row, menu, menu]), brain)
    assert [(r["action_kind"], r["ax_role"], r["outcome"], r["menu_trapped"]) for r in records] == [
        ("press", "AXRow", "failed", True)]
    assert records[0]["settle_ms"] is not None
    assert CANARY.encode() not in hl.ledger_path().read_bytes().lower()


def test_the_hands_work_the_same_when_the_ledger_cannot_keep(monkeypatch):
    monkeypatch.setattr(hl, "keep_soon", lambda **step: (_ for _ in ()).throw(RuntimeError("no ledger")))
    brain = brain_says({"op": "press", "id": "e1"}, {"op": "done", "summary": "Pressed."})
    out = run(Actuator([NOTES, WRITTEN]), Gate(), brain)
    assert out.ok and out.summary == "Pressed."


def test_the_worker_names_every_control_by_its_role():
    import inspect
    from backend.ghost_hands import cgevent_worker
    source = inspect.getsource(cgevent_worker)
    assert '"role": role, "label": label[:120], "can": can}' in source
    assert 'entry["role"] = role' not in source                 # said once, for every control
