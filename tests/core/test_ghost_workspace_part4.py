"""Ghost Workspace Part 4 + VMSI multi-window/retirement tests.

Covers:
1. Multi-window tiling (``tile_into``, ``all_to_ghost``) + JARVIS UI exclusion + consent.
2. Hand-back (``proportion_between``, ``hand_back``) + proportional resize + focus + lease retention on sleep/UNKNOWN.
3. Consent (decision 1): judged directive or a per-step record UNASKED -> AWAITING -> GRANTED | DENIED,
   set only by the user's grounded reply; the planner cannot grant it; a held step carries none.
4. Terminal narration (``console_view.narrate``), spoken milestone (``"Done in ... Want to see it?"``), and ``voice_memory.record_turn``.
5. Cost rule: active lease notes stay out of cached prompt fronts and enter only per-turn ``self.notes``.
6. Replay by description (kind, name, container) in its own keyspace (``ax_replay``); ambiguous, gone or
   shifted-window state-changing steps refuse the replay; the sight fallback holds the screen lease;
   vision readiness fails closed; the lease note is bounded and mtime-aware.
7. Cost rule: ``what_finished()`` and ``show_me()`` answer from local memory + lease store with zero vision calls.
8. Cost rule: ``wait_until_done()`` waits on ``ghost_sight`` motion + ``desktop_watch`` events with zero model calls.
9. VMSI retirement across ``IntelligentCommandHandler`` and ``GhostPersistenceManager`` (the agent itself retired, PR2-8).
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import sys
import types
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np
import pytest


async def _aval(v: Any) -> Any:
    return v


@pytest.fixture(autouse=True)
def _reset_ghost_task_state():
    from backend.core import ghost_task, voice_two_brain as vtb

    ghost_task.reset_for_tests()
    vtb.reset_turn_memory()
    yield
    ghost_task.reset_for_tests()
    vtb.reset_turn_memory()


# ---------------------------------------------------------------------------
# 1. tile_into & all_to_ghost
# ---------------------------------------------------------------------------


def test_tile_into_produces_non_overlapping_tiles():
    from backend.core import ghost_placement

    display = {"visible": [1920, 0, 1920, 1080]}
    tiles = ghost_placement.tile_into(4, display)
    assert len(tiles) == 4
    for x, y, w, h in tiles:
        assert w > 0 and h > 0
        assert 1920 <= x < x + w <= 3840
        assert 0 <= y < y + h <= 1080
    # Pairwise non-overlapping
    for i in range(len(tiles)):
        ax, ay, aw, ah = tiles[i]
        for j in range(i + 1, len(tiles)):
            bx, by, bw, bh = tiles[j]
            overlap_x = min(ax + aw, bx + bw) - max(ax, bx)
            overlap_y = min(ay + ah, by + bh) - max(ay, by)
            assert overlap_x <= 0 or overlap_y <= 0


@pytest.mark.asyncio
async def test_all_to_ghost_checks_consent_skips_jarvis_ui_and_tiles(monkeypatch):
    from backend.core import desktop_truth as dt, desktop_watch as dw, ghost_placement
    from backend.ghost_hands.silent_actuator import SilentActuator
    from backend.vision import ghost_persistence_manager as gpm

    user_disp = {"id": 1, "index": 1, "name": "Built-in Retina Display", "main": True,
                 "frame": [0, 0, 1920, 1080], "visible": [0, 25, 1920, 1055]}
    ghost_disp = {"id": 2, "index": 2, "name": "JARVIS GHOST", "main": False,
                  "frame": [1920, 0, 1920, 1080], "visible": [1920, 0, 1920, 1080],
                  "space_ids": [3]}

    win_frames = {
        11: [100, 100, 700, 500],
        12: [300, 150, 700, 500],
        13: [0, 0, 1920, 1080],
    }

    class FakeActuator:
        async def request(self, cmd):
            op = cmd.get("cmd")
            if op == "ax_window":
                if cmd.get("all"):
                    return {"ok": True, "pid": 55, "windows": [
                        {"ok": True, "pid": 55, "window": "Doc 1", "window_id": 11, "frame": list(win_frames[11])},
                        {"ok": True, "pid": 55, "window": "JARVIS HUD Overlay", "window_id": 13, "frame": list(win_frames[13])},
                        {"ok": True, "pid": 55, "window": "Doc 2", "window_id": 12, "frame": list(win_frames[12])},
                    ]}
                wid = cmd.get("window_id") or 11
                return {"ok": True, "pid": 55, "window": f"Doc {wid}", "window_id": wid, "frame": list(win_frames[wid])}
            if op == "ax_place":
                wid = cmd.get("window_id")
                frame = [int(v) for v in cmd["frame"]]
                if wid in win_frames:
                    win_frames[wid] = frame
                return {"ok": True, "frame": frame}
            if op == "ax_front":
                return {"ok": True}
            return {"ok": False}

    actuator = FakeActuator()

    class FakeWatch:
        live = True
        state = dw.DesktopState(
            displays=(user_disp, ghost_disp), app="Cursor", pid=99,
            window="work.py", frame=(0, 25, 1200, 800), running=({"app": "Notes", "pid": 55},),
        )

    leased_calls = []

    class FakeManager:
        async def get_window_state(self, window_id):
            return None

        async def record_teleportation(self, **kwargs):
            leased_calls.append(kwargs["window_id"])
            return True

        async def confirm_teleport(self, window_id):
            return True

    async def fake_truth():
        return dt.DesktopTruth(
            displays=(
                dt.Display(id=1, name="Built-in Retina Display", frame=(0, 0, 1920, 1080),
                           visible=(0, 25, 1920, 1055), scale=1.0, main=True, is_ghost=False, spaces=(1,)),
                dt.Display(id=2, name="JARVIS GHOST", frame=(1920, 0, 1920, 1080),
                           visible=(1920, 0, 1920, 1080), scale=1.0, main=False, is_ghost=True, spaces=(3,)),
            ),
            windows=(
                dt.Window(id=11, app="Notes", title="Doc 1", space=1,
                          display_id=2 if win_frames[11][0] >= 1920 else 1, reachable=True, minimized=False),
                dt.Window(id=12, app="Notes", title="Doc 2", space=1,
                          display_id=2 if win_frames[12][0] >= 1920 else 1, reachable=True, minimized=False),
                dt.Window(id=13, app="Notes", title="JARVIS HUD Overlay", space=1,
                          display_id=1, reachable=True, minimized=False),
            ),
        )

    async def fake_yabai(*args, **kwargs):
        if args[:2] == ("query", "--windows"):
            return dt.YabaiReply(status=dt.OK, data={"is-floating": True, "display": 1, "space": 1, "is-visible": True})
        return dt.YabaiReply(status=dt.OK, data={})

    monkeypatch.setattr(SilentActuator, "get_instance", lambda: actuator)
    monkeypatch.setattr(dw, "get_desktop_watch", lambda: FakeWatch())
    monkeypatch.setattr(dt, "bounded_truth", fake_truth)
    monkeypatch.setattr(dt, "yabai_ask", fake_yabai)
    monkeypatch.setattr(gpm, "get_persistence_manager", lambda: FakeManager())

    # Without consent: refuses before moving any window
    need = await ghost_placement.all_to_ghost("Notes", consent=None, actuator=actuator)
    assert len(need) == 1
    assert need[0].ended == ghost_placement.NEEDS_CONSENT
    assert win_frames[11][0] == 100

    # With consent: moves only non-JARVIS-UI windows (11 & 12), into non-overlapping tiles
    moved = await ghost_placement.all_to_ghost("Notes", consent=ghost_placement.NAMED, actuator=actuator)
    assert len(moved) == 2
    assert all(p.ended == ghost_placement.PLACED for p in moved)
    assert set(leased_calls) == {11, 12}
    assert 13 not in leased_calls
    ax, ay, aw, ah = win_frames[11]
    bx, by, bw, bh = win_frames[12]
    assert ax >= 1920 and bx >= 1920
    assert (min(ax + aw, bx + bw) - max(ax, bx)) <= 0 or (min(ay + ah, by + bh) - max(ay, by)) <= 0


# ---------------------------------------------------------------------------
# 2. proportion_between & hand_back
# ---------------------------------------------------------------------------


def test_proportion_between_scales_frame_between_displays():
    from backend.core import ghost_placement

    ghost_disp = {"visible": [1920, 0, 1920, 1080]}
    user_disp = {"visible": [0, 25, 1440, 875]}
    res = ghost_placement.proportion_between([2880, 540, 960, 540], ghost_disp, user_disp)
    # 50% right, 50% down, half width, half height inside user's visible frame
    assert res == [720, 462, 720, 438]


@pytest.mark.asyncio
async def test_hand_back_moves_resizes_focuses_and_keeps_lease_on_unknown(monkeypatch):
    from backend.core import desktop_truth as dt, desktop_watch as dw, ghost_placement
    from backend.ghost_hands.silent_actuator import SilentActuator
    from backend.vision import ghost_persistence_manager as gpm

    user_disp = {"id": 1, "index": 1, "name": "Built-in Retina Display", "main": True,
                 "frame": [0, 0, 1440, 900], "visible": [0, 25, 1440, 875]}
    ghost_disp = {"id": 2, "index": 2, "name": "JARVIS GHOST", "main": False,
                  "frame": [1920, 0, 1920, 1080], "visible": [1920, 0, 1920, 1080],
                  "space_ids": [3]}

    win_frame = [1920, 0, 960, 540]
    yabai_calls = []
    front_calls = []
    returned_ids = []

    class FakeActuator:
        async def request(self, cmd):
            op = cmd.get("cmd")
            if op == "ax_window":
                return {"ok": True, "pid": 88, "window": "Safari", "window_id": 501, "frame": list(win_frame)}
            if op == "ax_place":
                win_frame[:] = [int(v) for v in cmd["frame"]]
                return {"ok": True, "frame": list(win_frame)}
            if op == "ax_front":
                front_calls.append(cmd)
                return {"ok": True}
            return {"ok": False}

    actuator = FakeActuator()

    class FakeWatch:
        live = True
        state = dw.DesktopState(
            displays=(user_disp, ghost_disp), app="Notes", pid=10,
            window="a.txt", frame=(0, 25, 600, 400), running=(),
        )

    rec = types.SimpleNamespace(
        window_id=501, app_name="Safari",
        original_x=100, original_y=100, original_width=800, original_height=600,
    )
    where_state = {"val": gpm.ON_GHOST}

    class FakeManager:
        async def get_all_window_states(self):
            return {501: rec}

        async def where_is(self, wid):
            return where_state["val"]

        async def where(self, wid):
            from backend.vision import ghost_persistence_manager as _gpm
            found = await self.where_is(wid)
            return found, (_gpm.DISPLAYS_UNKNOWN if found == _gpm.UNKNOWN else "")

        async def record_return(self, wid):
            returned_ids.append(wid)
            return True

    async def fake_yabai(*args, **kwargs):
        yabai_calls.append(args)
        if args[:2] == ("query", "--windows"):
            return dt.YabaiReply(status=dt.OK, data={"is-floating": True, "display": 2, "space": 3, "is-visible": True})
        return dt.YabaiReply(status=dt.OK, data={})

    monkeypatch.setattr(SilentActuator, "get_instance", lambda: actuator)
    monkeypatch.setattr(dw, "get_desktop_watch", lambda: FakeWatch())
    monkeypatch.setattr(dt, "yabai_ask", fake_yabai)
    monkeypatch.setattr(gpm, "get_persistence_manager", lambda: FakeManager())

    # 1. UNKNOWN (screens asleep) keeps the lease intact and refuses
    where_state["val"] = gpm.UNKNOWN
    asleep = await ghost_placement.hand_back("Safari", actuator=actuator)
    assert len(asleep) == 1
    assert asleep[0].ended == ghost_placement.REFUSED
    assert returned_ids == []

    # 2. ON_GHOST moves back proportionally, focuses window & app, drops lease
    where_state["val"] = gpm.ON_GHOST
    ok = await ghost_placement.hand_back("Safari", actuator=actuator)
    assert len(ok) == 1
    assert ok[0].ended == ghost_placement.PLACED
    assert ok[0].frame == [0, 25, 720, 438]
    assert ("window", "--focus", "501") in yabai_calls
    assert any(c.get("pid") == 88 and c.get("bring") is True for c in front_calls)
    assert returned_ids == [501]


# ---------------------------------------------------------------------------
# 3 & 4. Conversational consent + DeepTask HELD/resume + narration + memory
# ---------------------------------------------------------------------------


class _Brain:
    """The plan auditor's brain, scripted: answers one tool with *args*
    (or raises *fault*), and records what it was asked."""

    def __init__(self, args: Optional[Dict[str, Any]] = None, *, fault: Optional[BaseException] = None) -> None:
        self.args, self.fault, self.asked = args, fault, []

    async def __call__(self, messages, tools):
        self.asked.append(messages[-1]["content"])
        if self.fault is not None:
            raise self.fault
        name = tools[0]["function"]["name"]
        call = types.SimpleNamespace(name=name, parsed_arguments=lambda: dict(self.args or {}))
        return types.SimpleNamespace(tool_calls=[call])


def _consent_world(monkeypatch):
    """Placement that asks without consent; hands that finish; speech,
    narration and memory recorded."""
    from backend.core import app_hands, console_view, ghost_mode, ghost_placement, ghost_task, voice_memory

    world = types.SimpleNamespace(spoken=[], narrated=[], recorded=[], consents=[])

    async def say(msg, **k):
        world.spoken.append(msg)

    async def to_ghost(app, *, consent=None, actuator=None, **kw):
        world.consents.append(consent)
        if consent is None:
            return ghost_placement.Placement(ghost_placement.NEEDS_CONSENT, app, f"{app} is on your screen",
                                             pid=9, window_id=77, frame=[0, 0, 500, 400],
                                             question=f"{app} is on your screen. Shall I move it to my display "
                                                      "while I work in it?")
        return ghost_placement.Placement(ghost_placement.PLACED, app, "moved", pid=9, window_id=77,
                                         frame=[1920, 0, 500, 400])

    async def operate(app, goal, **k):
        return app_hands.HandsOutcome(app_hands.DONE, app, "Exported PDF.", ["press Export: done"])

    async def own_window(app, *, actuator=None):
        # Preview here makes no window of JARVIS's own (Part 5 PR 2): the
        # user's window is the one, so consent is asked for it.
        return ghost_placement.Placement(ghost_placement.NO_OWN_WINDOW, app, "no new-window command", pid=9)

    @contextlib.asynccontextmanager
    async def kept(app, pid, own, *, actuator=None):
        yield True

    async def no_way(goal, app):
        return None

    async def keep(*a, **k):
        return None
    monkeypatch.setattr(ghost_mode, "say", say)
    monkeypatch.setattr(console_view, "narrate", lambda text, kind="note", **k: world.narrated.append((text, kind)))
    monkeypatch.setattr(voice_memory, "get_voice_memory",
                        lambda: types.SimpleNamespace(record_turn=lambda u, a, acts: world.recorded.append(acts)))
    monkeypatch.setattr(ghost_placement, "to_ghost", to_ghost)
    monkeypatch.setattr(ghost_placement, "own_window_on_ghost", own_window)
    monkeypatch.setattr(ghost_placement, "kept_on_ghost", kept)
    monkeypatch.setattr(app_hands, "operate", operate)
    monkeypatch.setattr(ghost_task, "_remembered_way", no_way)
    monkeypatch.setattr(ghost_task, "_keep_way", keep)
    return world


NOT_DIRECTED = {"directs": False, "reason": "acting inside the app"}


@pytest.mark.asyncio
async def test_consent_goes_unasked_awaiting_granted_and_only_a_grounded_yes_grants_it(monkeypatch):
    from backend.core import ghost_placement, ghost_task

    world = _consent_world(monkeypatch)
    asked = await ghost_task.run_in_background("Preview", "export as PDF", step_id="s1", words="export my preview",
                                               audit_brain=_Brain(NOT_DIRECTED))
    assert asked.ended == ghost_task.NEEDS_CONSENT and world.consents == [None]
    assert [r.state for r in ghost_task.awaiting()] == [ghost_task.AWAITING]
    assert "Shall I move it to my display" in world.spoken[-1]

    # A resume with no answer recorded: nothing moves, the question stands.
    early = await ghost_task.run_in_background("Preview", "export as PDF", step_id="s1",
                                               audit_brain=_Brain(NOT_DIRECTED))
    assert early.ended == ghost_task.REFUSED and "haven't answered" in early.summary
    assert world.consents == [None] and ghost_task.awaiting()

    # Words that are not an answer -- or a "yes" that quotes words not said -- grant nothing.
    assert await ghost_task.record_replies("what's the weather", brain=_Brain({"answer": "unclear"})) == []
    assert await ghost_task.record_replies("hmm", brain=_Brain({"answer": "yes", "quote": "yes please"})) == []
    assert ghost_task.awaiting()[0].state == ghost_task.AWAITING

    granted = await ghost_task.record_replies("yes, go ahead", brain=_Brain({"answer": "yes", "quote": "yes, go ahead"}))
    assert [r.state for r in granted] == [ghost_task.GRANTED]
    done = await ghost_task.run_in_background("Preview", "export as PDF", step_id="s1",
                                              audit_brain=_Brain(NOT_DIRECTED))
    assert done.ended == ghost_task.DONE and world.consents[-1] == ghost_placement.ASKED
    assert any(kind == "done" and "Exported PDF." in text for text, kind in world.narrated)
    assert "Done in Preview: Exported PDF. Want to see it?" in world.spoken
    assert world.recorded and world.recorded[0][0]["capability"] == "work_on_ghost"

    # The grant was consumed: the same step asks again next time.
    again = await ghost_task.run_in_background("Preview", "export as PDF", step_id="s1",
                                               audit_brain=_Brain(NOT_DIRECTED))
    assert again.ended == ghost_task.NEEDS_CONSENT


@pytest.mark.asyncio
async def test_a_grounded_no_denies_and_an_expired_question_fails_closed(monkeypatch):
    from backend.core import ghost_task

    world = _consent_world(monkeypatch)
    await ghost_task.run_in_background("Preview", "export", step_id="s2", audit_brain=_Brain(NOT_DIRECTED))
    await ghost_task.record_replies("no, leave it", brain=_Brain({"answer": "no", "quote": "no, leave it"}))
    out = await ghost_task.run_in_background("Preview", "export", step_id="s2", audit_brain=_Brain(NOT_DIRECTED))
    assert out.ended == ghost_task.DECLINED and world.consents == [None]

    await ghost_task.run_in_background("Preview", "export", step_id="s3", audit_brain=_Brain(NOT_DIRECTED))
    monkeypatch.setenv("JARVIS_CONVERSATION_IDLE_S", "1")
    record = ghost_task._CONSENTS[ghost_task._consent_key("s3", "Preview")]
    record.asked_at -= 5
    out = await ghost_task.run_in_background("Preview", "export", step_id="s3", audit_brain=_Brain(NOT_DIRECTED))
    assert out.ended == ghost_task.REFUSED and "timed out" in out.summary
    assert world.consents == [None, None]                                    # never moved


@pytest.mark.asyncio
@pytest.mark.parametrize("words,app,brain,directs", [
    ("take Spotify and play my focus playlist", "Spotify", {"directs": False}, False),
    ("move Notes to the top of the list", "Notes", {"directs": False}, False),
    ("put Safari on the second tab", "Safari", {"directs": False}, False),
    # the brain claims a direction the user never said, or that names no app
    ("export my report", "Preview", {"directs": True, "quote": "background my Preview window"}, False),
    ("background it please", "Preview", {"directs": True, "quote": "background it"}, False),
    ("background my Notes window", "Notes", {"directs": True, "quote": "background my Notes window"}, True),
])
async def test_only_the_users_own_words_directing_the_window_count_as_named(words, app, brain, directs):
    from backend.core import intent_audit

    verdict = await intent_audit.window_directive(app, words, brain=_Brain(brain))
    assert verdict.directs is directs


@pytest.mark.asyncio
async def test_a_judgement_that_fails_never_grants(monkeypatch):
    from backend.core import intent_audit

    assert not (await intent_audit.window_directive("Notes", "background my Notes window",
                                                    brain=_Brain(fault=TimeoutError()))).directs
    assert (await intent_audit.consent_reply("Move it?", "yes", brain=_Brain(fault=OSError()))).answer == \
        intent_audit.UNCLEAR
    assert not (await intent_audit.window_directive("Notes", None)).directs     # no words: ask


@pytest.mark.asyncio
async def test_a_directed_command_moves_the_window_as_named(monkeypatch):
    from backend.core import ghost_placement, ghost_task

    world = _consent_world(monkeypatch)
    out = await ghost_task.run_in_background(
        "Notes", "tidy the list", step_id="s4", words="background my Notes window and tidy the list",
        audit_brain=_Brain({"directs": True, "quote": "background my Notes window"}))
    assert out.ended == ghost_task.DONE and world.consents == [ghost_placement.NAMED]


def test_the_planner_cannot_grant_consent():
    from backend.core import runtime_task_orchestrator as rto

    src = inspect.getsource(rto)
    assert '"consent": "named | asked | own' not in src and "consent=args.get" not in src
    handler = inspect.getsource(rto.RuntimeTaskOrchestrator._dispatch_to_operate_app)
    assert "run_in_background(app, wanted, step_id=sid)" in handler and "consent" not in handler.split(
        "if args.get(\"background\"):")[1].split("return outcome.as_result()")[0].replace("# The step's own id: its consent record", "")


@pytest.mark.asyncio
async def test_the_planner_supplying_consent_in_args_moves_nothing(monkeypatch):
    from backend.core import ghost_task, runtime_task_orchestrator as rto

    seen: Dict[str, Any] = {}

    async def run_in_background(app, goal, **kw):
        seen.update(kw, app=app)
        return ghost_task.TaskOutcome(ghost_task.NEEDS_CONSENT, app, goal, "ask", question="ask")
    monkeypatch.setattr(ghost_task, "run_in_background", run_in_background)
    orchestrator = rto.RuntimeTaskOrchestrator.__new__(rto.RuntimeTaskOrchestrator)
    await orchestrator._dispatch_to_operate_app(
        "export", {"step_id": "s9", "args": {"app_name": "Preview", "goal": "export", "background": True,
                                            "consent": "named"}})
    assert seen == {"app": "Preview", "step_id": "s9"}                    # the planner's "consent" never arrives


@pytest.mark.asyncio
async def test_a_held_step_carries_no_consent_and_the_note_comes_from_the_records(monkeypatch):
    from backend.core import ghost_task, voice_deep_brain as vdb, voice_two_brain as vtb

    task = vdb.DeepTask("export Preview on ghost display", decision=vdb.lane.LaneDecision(allowed=True, reason="test"))
    task.report.add(vdb.StepRecord(sid="s1", goal="export", capability="operate_app",
                                   args={"app_name": "Preview", "background": True}))
    hooks = vdb._ChainHooks(task, ["s1"], {})
    await hooks.after_step(0, {"sid": "s1", "capability": "operate_app", "goal": "export"},
                           {"success": False, "needs_consent": True, "question": "Move Preview?"}, "")
    rec = task.report.steps["s1"]
    assert rec.status == vdb.HELD and "consent" not in rec.args and task.paused == ("s1", "Move Preview?")
    import time
    ghost_task._CONSENTS["s1::preview"] = ghost_task.ConsentRecord("s1", "Preview", "Move Preview?", ghost_task.AWAITING)
    mem = vtb.turn_memory()
    mem.paused = (task, time.monotonic())
    note = mem.context_notes()
    assert "yes or no to move a window" in note and "Move Preview?" in note and "nothing moves without a yes" in note


def test_a_resume_judges_the_users_reply_before_running_anything():
    from backend.core import voice_two_brain as vtb

    src = inspect.getsource(vtb)
    resume = src[src.index("if call.name == RESUME and paused is not None:"):]
    assert resume.index("await record_replies(self.text)") < resume.index("return await self._work(resume=True)")


# -- replay by description, in its own keyspace --------------------------------------------------------------

WINDOW = {"elements": [{"id": "e1", "kind": "button", "label": "New Note", "can": ["press"], "context": "Toolbar"},
                       {"id": "e2", "kind": "button", "label": "Save", "can": ["press"], "context": "Toolbar"},
                       {"id": "e3", "kind": "text area", "label": "Body", "can": ["set"]}]}


def _renumbered(view, start=10):
    return {"elements": [{**e, "id": f"e{start + i}"} for i, e in enumerate(view["elements"])]}


def test_a_replayed_step_finds_its_control_again_by_description_not_by_id():
    from backend.core import app_hands as h

    turn = {"structure_digest": h.structure_of(WINDOW), "ops": [h.describe_op({"op": "press", "id": "e2"}, WINDOW)]}
    assert turn["ops"][0]["control"] == {"kind": "button", "label": "Save", "context": "Toolbar"}
    ops, why = h.bind_replay(turn, _renumbered(WINDOW))
    assert why == "" and ops == [{"op": "press", "id": "e11"}]             # Save, wherever its id is now


@pytest.mark.parametrize("change,reason", [
    (lambda v: {"elements": [e for e in v["elements"] if e["label"] != "Save"]}, "not in"),
    (lambda v: {"elements": v["elements"] + [{**v["elements"][1], "id": "e9"}]}, "more than once"),
])
def test_a_control_gone_or_ambiguous_refuses_the_replay(change, reason):
    from backend.core import app_hands as h

    turn = {"structure_digest": h.structure_of(WINDOW), "ops": [h.describe_op({"op": "press", "id": "e2"}, WINDOW)]}
    ops, why = h.bind_replay(turn, change(WINDOW))
    assert ops is None and reason in why


def test_a_shifted_window_refuses_state_changing_steps_but_lets_typing_through():
    from backend.core import app_hands as h

    shifted = {"elements": WINDOW["elements"] + [{"id": "e4", "kind": "button", "label": "Delete All",
                                                  "can": ["press"], "context": "Toolbar"}]}
    press = {"structure_digest": h.structure_of(WINDOW), "ops": [h.describe_op({"op": "press", "id": "e2"}, WINDOW)]}
    ops, why = h.bind_replay(press, shifted)
    assert ops is None and "checked afresh" in why
    typing = {"structure_digest": h.structure_of(WINDOW),
              "ops": [h.describe_op({"op": "type", "id": "e3", "text": "milk", "mode": "replace_all"}, WINDOW)]}
    ops, _ = h.bind_replay(typing, shifted)
    assert ops == [{"op": "type", "text": "milk", "id": "e3", "mode": "replace_all"}]


def test_the_same_name_in_two_containers_is_two_controls():
    from backend.core import app_hands as h

    two = {"elements": [{"id": "e1", "kind": "button", "label": "Delete", "context": "Sidebar"},
                        {"id": "e2", "kind": "button", "label": "Delete", "context": "Toolbar"}]}
    turn = {"structure_digest": h.structure_of(two), "ops": [h.describe_op({"op": "press", "id": "e2"}, two)]}
    ops, _ = h.bind_replay(turn, _renumbered(two, 30))
    assert ops == [{"op": "press", "id": "e31"}]                           # the Toolbar one
    worker = inspect.getsource(sys.modules.get("backend.ghost_hands.cgevent_worker") or
                               __import__("backend.ghost_hands.cgevent_worker", fromlist=["x"]))
    assert 'entry["context"] = context' in worker and "_CONTAINER_ROLES" in worker


@pytest.mark.asyncio
async def test_the_hands_replay_without_a_brain_call_and_record_what_worked(monkeypatch):
    from backend.core import app_hands as h
    from tests.core.test_app_hands import Actuator, Gate

    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0")

    async def opened(name):
        from backend.core import desktop_open
        return desktop_open.OpenOutcome(True, "app", name, name, "open -a")
    from backend.core import desktop_open
    monkeypatch.setattr(desktop_open, "open_app", opened)
    written = {"elements": [*WINDOW["elements"][:2], {**WINDOW["elements"][2], "value": "milk"}]}

    async def never(*a, **k):
        raise AssertionError("the brain was asked during a replay")
    first_turn = {"structure_digest": h.structure_of(WINDOW),
                  "ops": [h.describe_op({"op": "type", "id": "e3", "text": "milk", "mode": "replace_all"}, WINDOW),
                          {"op": "done", "summary": "Wrote milk."}]}
    out = await h.operate("Notes", "write milk", actuator=Actuator([_renumbered(WINDOW), written]), gate=Gate(),
                          brain=never, replay={"turns": [first_turn]})
    assert out.ok and out.replayed_turns == 1 and out.record["turns"][0]["ops"][0]["control"]["label"] == "Body"


@pytest.mark.asyncio
async def test_hands_replays_live_in_their_own_keyspace_and_a_broken_one_is_forgotten(monkeypatch, tmp_path):
    from backend.core import app_hands, ghost_task, voice_memory
    from backend.neural_mesh.agents import step_plan_cache as spc

    memory = voice_memory.VoiceMemory(tmp_path / "memory.db", model="none")
    cache = spc.StepPlanCache(memory)
    monkeypatch.setattr(spc, "get_step_plan_cache", lambda: cache)
    record = {"turns": [{"structure_digest": "s", "ops": [{"op": "done", "summary": "ok"}]}]}
    hands = app_hands.HandsOutcome(app_hands.DONE, "Notes", "ok", [], record=record)
    await ghost_task._keep_way("write milk", "Notes", hands, None)
    key = spc.plan_key("Notes", "write milk")
    assert (await memory.plan(spc.AX_REPLAY, key)).namespace == spc.AX_REPLAY
    assert await memory.plan(spc.SIGHT_STEPS, key) is None                # the sight agent's keys untouched
    assert await ghost_task._remembered_way("write milk", "Notes") == record
    assert await cache.get_cached_plan("write milk", "Notes") is None      # nothing in the sight keyspace
    broken = app_hands.HandsOutcome(app_hands.FAILED, "Notes", "no", [], replay_rejected="Save is gone")
    await ghost_task._keep_way("write milk", "Notes", broken, record)
    assert await ghost_task._remembered_way("write milk", "Notes") is None
    await memory.close()


@pytest.mark.asyncio
async def test_the_sight_fallback_is_the_one_tool(monkeypatch):
    from backend.core import app_hands, ghost_task, look_and_act

    called: List[dict] = []

    async def by_sight(payload):
        called.append(payload)
        return {"success": True, "final_message": "done by sight", "actions": []}

    async def unreadable(app, goal, **k):
        return app_hands.HandsOutcome(app_hands.NO_CONTROLS, app, "no controls")
    monkeypatch.setattr(app_hands, "operate", unreadable)
    monkeypatch.setattr(ghost_task, "_vision_fallback_available", lambda: True)
    out = await ghost_task.act_on_ghost("Canvas", "draw", by_sight=by_sight)
    assert out.ok and called == [{"app_name": "Canvas", "goal": "draw"}]
    # Nothing stands in for it: the tool, which takes the lease itself.
    monkeypatch.setattr(look_and_act, "interact_with_app", by_sight)
    assert (await ghost_task.act_on_ghost("Canvas", "draw")).ok and len(called) == 2


@pytest.mark.asyncio
async def test_no_click_without_the_screen_lease(monkeypatch):
    from backend.core import ghost_mode, screen_lease

    sent: List[str] = []

    class Worker:
        async def request(self, cmd, timeout=None):
            sent.append(cmd["cmd"])
            return {"ok": True, "screen_locked": False}

    async def quiet(text):
        return None
    monkeypatch.setattr(ghost_mode, "say", quiet)
    workspace = ghost_mode.Workspace(True, pid=1, geometry=types.SimpleNamespace(
        display_id=21, name="G", frame=(0, 0, 10, 10), visible=(0, 0, 10, 10), scale=1.0))
    outside = await ghost_mode.gated_click(Worker(), workspace, {"point": [1, 1]})
    assert not outside["ok"] and "no screen lease" in outside["error"] and sent == []
    async with screen_lease.acting("the test"):
        inside = await ghost_mode.gated_click(Worker(), workspace, {"point": [1, 1]})
    assert inside["ok"] and "pid_click" in sent


@pytest.mark.parametrize("enabled,switched,boom,expected", [
    (True, True, False, True), (False, True, False, False), (True, False, False, False), (True, True, True, False)])
def test_vision_readiness_fails_closed(monkeypatch, enabled, switched, boom, expected):
    from backend.core import ghost_task
    from backend.core.ouroboros.governance import paid_lanes
    from backend.vision import local_vision_client as lvc

    client = types.SimpleNamespace(enabled=enabled)
    if boom:
        def broken():
            raise RuntimeError("probe unreadable")
        monkeypatch.setattr(lvc, "get_local_vision_client", broken)
    else:
        monkeypatch.setattr(lvc, "get_local_vision_client", lambda: client)
    monkeypatch.setattr(paid_lanes, "paid_lane_switched_on", lambda provider: switched)
    assert ghost_task._vision_fallback_available() is expected


# -- the per-turn lease note: bounded, read again only when the record changed ---------------------------------

@pytest.mark.asyncio
async def test_the_lease_note_rereads_only_when_its_file_changed(monkeypatch, tmp_path):
    import os
    from backend.core import ghost_task
    from backend.vision import ghost_persistence_manager as gpm

    state = tmp_path / "ghost_state.json"
    state.write_text("{}")
    reads: List[int] = []

    class Manager:
        state_file = state

        async def get_all_window_states(self):
            reads.append(1)
            return {7: types.SimpleNamespace(app_name="Notes")}
    monkeypatch.setattr(gpm, "get_persistence_manager", lambda **k: Manager())
    first = await ghost_task.lease_notes()
    again = await ghost_task.lease_notes()
    assert "Notes" in first and first == again and len(reads) == 1
    state.write_text('{"changed": true}')
    os.utime(state, ns=(os.stat(state).st_atime_ns, os.stat(state).st_mtime_ns + 10_000_000))
    await ghost_task.lease_notes()
    assert len(reads) == 2


def test_the_voice_turn_bounds_the_lease_note_by_the_desktop_budget():
    """The turn asks for the lease note through the bounded call (7b5707d008
    moved the bound out of VoiceTurn.run into ghost_task.bounded_lease_notes)."""
    from backend.core import desktop_truth, ghost_task, voice_two_brain as vtb

    assert "bounded_lease_notes()" in inspect.getsource(vtb.VoiceTurn.run)
    assert ghost_task.lease_notes_budget_s() == desktop_truth.query_budget_s()


@pytest.mark.asyncio
async def test_a_slow_lease_note_costs_the_turn_its_budget_and_no_more(monkeypatch):
    from backend.core import ghost_task

    async def stuck():
        await asyncio.sleep(30)
        return "never"

    async def quick():
        return "a lease note"

    monkeypatch.setattr(ghost_task, "lease_notes_budget_s", lambda: 0.05)
    monkeypatch.setattr(ghost_task, "lease_notes", stuck)
    loop = asyncio.get_running_loop()
    started = loop.time()
    assert await ghost_task.bounded_lease_notes() == ""
    assert loop.time() - started < 5.0
    monkeypatch.setattr(ghost_task, "lease_notes", quick)
    assert await ghost_task.bounded_lease_notes() == "a lease note"


# ---------------------------------------------------------------------------
# 5. Cost rule: active lease notes only in per-turn notes (never cached front)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lease_notes_stay_out_of_cached_prompt_front(monkeypatch):
    from backend.core import ghost_mode, ghost_task, voice_deep_brain as vdb, voice_two_brain as vtb
    from backend.vision import ghost_persistence_manager as gpm

    # Cached system prompts must remain static and free of lease state
    assert "leased on JARVIS's virtual display" not in vtb._FAST_SYSTEM
    assert "leased on JARVIS's virtual display" not in vdb._PLANNER_SYSTEM

    ws_note = ghost_mode.Workspace(ghost=True).note("Terminal")
    assert "leased on JARVIS's display" in ws_note
    assert ghost_mode.USER.note("Terminal") == ""

    fake_rec = types.SimpleNamespace(app_name="Terminal", window_id=101)
    monkeypatch.setattr(
        gpm, "get_persistence_manager",
        lambda: types.SimpleNamespace(get_all_window_states=lambda: _aval({101: fake_rec})),
    )
    notes = await ghost_task.lease_notes()
    assert "Terminal" in notes
    assert "leased on JARVIS's virtual display" in notes


@pytest.mark.asyncio
async def test_voice_turn_run_places_lease_notes_into_turn_notes(monkeypatch):
    from backend.core import desktop_truth as dt, ghost_task, voice_two_brain as vtb

    turn = vtb.VoiceTurn("what did you finish?")
    monkeypatch.setattr(dt, "desktop_notes", lambda: _aval(""))
    monkeypatch.setattr(ghost_task, "lease_notes", lambda: _aval("Windows currently leased on JARVIS's virtual display: Safari"))
    monkeypatch.setattr(turn, "_recalled", lambda: _aval(("", "")))
    monkeypatch.setattr(turn, "_unavailable", lambda: _aval(None))

    seen_notes: List[str] = []

    async def fake_converse(notes: str) -> Dict[str, Any]:
        seen_notes.append(notes)
        return {"success": True, "response": "Safari finished."}

    monkeypatch.setattr(turn, "_converse", fake_converse)
    res = await turn.run()
    assert res == {"success": True, "response": "Safari finished."}
    assert len(seen_notes) == 1
    assert "Windows currently leased on JARVIS's virtual display: Safari" in seen_notes[0]


# ---------------------------------------------------------------------------
# 6. Cost rule: StepPlanCache exact-request replay & invalidation
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 7. Cost rule: what_finished & show_me answer from local memory (zero vision)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_what_finished_and_show_me_make_zero_vision_calls(monkeypatch):
    from backend.core import console_view, ghost_mode, ghost_placement, ghost_task, voice_memory
    from backend.vision import ghost_persistence_manager as gpm, local_vision_client as lvc

    def _boom(*a, **k):
        raise AssertionError("Vision model must NEVER be called for what_finished or show_me")

    monkeypatch.setattr(lvc, "get_local_vision_client", _boom)

    mem_obj = types.SimpleNamespace(
        recall=lambda q, kinds=None: _aval([
            voice_memory.Memory(kind=voice_memory.TURN, ref=1, at=100.0, text="JARVIS: Built archive.zip via work_on_ghost."),
        ]),
    )
    monkeypatch.setattr(voice_memory, "get_voice_memory", lambda: mem_obj)
    monkeypatch.setattr(
        gpm, "get_persistence_manager",
        lambda: types.SimpleNamespace(get_all_window_states=lambda: _aval({
            91: types.SimpleNamespace(app_name="Terminal", window_id=91, teleported_at=100.0),
        })),
    )
    monkeypatch.setattr(console_view, "narrate", lambda *a, **k: None)
    monkeypatch.setattr(ghost_mode, "say", lambda *a, **k: _aval(None))
    monkeypatch.setattr(
        ghost_placement, "hand_back",
        lambda *a, **k: _aval([ghost_placement.Placement(ghost_placement.PLACED, "Terminal", "back", window_id=91, frame=[0, 25, 900, 600])]),
    )

    told = await ghost_task.what_finished("archive")
    assert told.ended == ghost_task.TOLD
    assert "Terminal" in told.summary
    assert "archive.zip" in told.summary

    shown = await ghost_task.show_me("Terminal", announce=False)
    assert shown.ended == ghost_task.SHOWN
    assert "Terminal is back on your screen." in shown.summary


# ---------------------------------------------------------------------------
# 8. Cost rule: wait_until_done waits on motion + AX events (zero model calls)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wait_until_done_waits_on_unchanged_ghost_display_with_zero_models(monkeypatch):
    from backend.core import desktop_watch as dw, ghost_geometry, ghost_mode, ghost_sight, ghost_task
    from backend.vision import local_vision_client as lvc

    monkeypatch.setattr(lvc, "get_local_vision_client", lambda *a, **k: (_ for _ in ()).throw(AssertionError("No vision")))

    geom = ghost_geometry.GhostGeometry(display_id=2, name="JARVIS GHOST", frame=(1920, 0, 1920, 1080),
                                        visible=(1920, 0, 1920, 1080), scale=1.0)
    monkeypatch.setattr(
        ghost_mode, "workspace_for",
        lambda act, app, require=True: _aval(ghost_mode.Workspace(True, pid=7, frame=(1920, 0, 800, 600), geometry=geom)),
    )

    class FakeWatch:
        def subscribe(self, cb):
            return lambda: None

    monkeypatch.setattr(dw, "get_desktop_watch", lambda: FakeWatch())

    calls = 0

    class QuietEyes:
        def __init__(self, g):
            self.geometry = g

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def look(self, *, after=None, budget_s=None, encode=True):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.03)
            return ghost_sight.Sight(
                jpeg_b64="", sent=(1920, 1080), captured=(1920, 1080),
                at=float(calls), changed=False, pixels=np.zeros((10, 10, 3), dtype=np.uint8),
            )

    monkeypatch.setattr(ghost_sight, "watching", lambda g: QuietEyes(g))
    res = await ghost_task.wait_until_done("Terminal", quiet_s=0.05, max_s=1.0, actuator=object())
    assert res.ended == ghost_task.DONE
    assert "settled on my display" in res.summary


# ---------------------------------------------------------------------------
# 9. VMSI retirement checks across VMA, ICH, and GhostPersistenceManager
# ---------------------------------------------------------------------------


def test_vmsi_legacy_paths_retired_in_source():
    # The visual monitor agent itself is gone (Ferrari PR2-8: tests/host_paths.py
    # TOMBSTONES); what remains of VMSI hands windows back through ghost_placement.
    from backend.voice.intelligent_command_handler import IntelligentCommandHandler
    from backend.vision.ghost_persistence_manager import GhostPersistenceManager

    ich_v66_src = inspect.getsource(IntelligentCommandHandler._execute_bring_back_command_v66)
    ich_bb_src = inspect.getsource(IntelligentCommandHandler._execute_bring_back_command)
    assert "ghost_placement.hand_back" in ich_v66_src
    assert "boomerang_voice_command_async" not in ich_v66_src
    assert "ghost_placement.hand_back" in ich_bb_src

    gpm_src = inspect.getsource(GhostPersistenceManager.restore_windows_async)
    assert "ghost_placement.hand_back" in gpm_src


async def _record_and_wait(lst: List[str], msg: str) -> None:
    lst.append(msg)
