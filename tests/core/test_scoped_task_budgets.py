"""A job inside a task is a budget frame of its own -- and a refused summary
is never the raw record read aloud.

2026-11-25 22:26, "jarvis had a reminder for it": the voice turn (40 calls)
had made 9 when a look at the screen opened its ``screen_question`` profile
(3 calls). ``task_budget.narrow`` cut the WHOLE turn to 3, for good: every
later call was refused as "has made 9 cloud calls, its limit" (the limit was
3), the summary call among them, and the fallback read the steps' raw results
aloud for 65 seconds. Here, against the real ledger (in ``tmp_path``):

* a job's profile is a child frame: its calls count against it and every
  frame above it, in the ledger's one transaction (effective = the least
  left in the chain); leaving it leaves the task as it was;
* jobs side by side cannot race over one limit;
* a refusal names the frame and ITS real limit;
* conserving reaches exactly the frames at their soft cap or last call;
* the spoken fallback says only sayable facts, within one spoken line.
"""
from __future__ import annotations

import asyncio
import sqlite3
from typing import Any, Dict, Optional, Tuple

import pytest

from backend.core import spend_ledger as sl
from backend.core import task_budget as tb
from backend.core import voice_two_brain as tb2
from backend.core.ouroboros.governance import paid_lanes

PROFILES: Dict[Optional[str], Tuple[float, float, int]] = {
    None: (5.0, 10.0, 40), "screen_question": (0.05, 0.10, 3), "big": (50.0, 100.0, 400),
    "cheap": (0.01, 10.0, 40)}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", paid_lanes.MASTER_ENV,
                "JARVIS_CLAUDE_DAILY_CAP_USD"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "1000")
    monkeypatch.setattr(tb, "limits", lambda profile=None: PROFILES.get(profile, PROFILES[None]))
    yield path
    asyncio.run(sl.close_ledger())


async def call(frame: tb.TaskBudget, usd: float = 0.001) -> sl.Hold:
    return await sl.reserve("claude", "claude-haiku-5-5", job="j", usd=usd, task=frame.caps)


def frame_rows(path) -> int:
    db = sqlite3.connect(str(path))
    try:
        return db.execute("SELECT COUNT(*) FROM hold_frames").fetchone()[0]
    finally:
        db.close()


# ------------------------------------------------------------- the 22:26 turn
def test_a_screen_look_inside_a_long_turn_neither_starves_nor_shrinks_it(ledger) -> None:
    async def go() -> None:
        with tb.task_scope("audiod-b785dd924c5d") as turn:
            for _ in range(9):
                await call(turn)                          # the turn's first nine calls
            with tb.task_scope(profile="screen_question") as look:
                for _ in range(3):
                    await call(look)                      # the look's own three
                with pytest.raises(sl.TaskBudgetExhausted) as refused:
                    await call(look)                      # its fourth: its own limit, named
            assert refused.value.task_id == look.task_id and refused.value.scope == "screen_question"
            assert refused.value.limit == 3 and "3 of its 3 cloud calls" in str(refused.value)
            assert "the screen_question job of task audiod-b785dd924c5d" in str(refused.value)
            assert tb.current() is turn and turn.caps.max_calls == 40
            summary = await call(turn)                    # the summary: the turn's 13th call of 40
            assert isinstance(summary, sl.Hold)
    asyncio.run(go())


def test_a_job_can_never_widen_the_task_it_runs_in(ledger) -> None:
    async def go() -> None:
        with tb.task_scope("t-wide") as task:
            for _ in range(39):
                await call(task)
            with tb.task_scope(profile="big") as big:
                await call(big)                           # the task's 40th
                with pytest.raises(sl.TaskBudgetExhausted) as refused:
                    await call(big)                       # the job has 398 left, the task none
            assert refused.value.task_id == task.task_id and refused.value.scope == ""
            assert refused.value.limit == 40 and "has made 40 of its 40 cloud calls" in str(refused.value)
    asyncio.run(go())


def test_spend_is_bound_by_every_frame_too(ledger) -> None:
    async def go() -> None:
        with tb.task_scope("t-usd") as task:
            with tb.task_scope(profile="screen_question") as look:
                await call(look, usd=0.06)
                with pytest.raises(sl.TaskBudgetExhausted) as refused:
                    await call(look, usd=0.05)            # 0.11 > the look's $0.10
            assert refused.value.limit == 0.10 and "its cap is $0.10" in str(refused.value)
            await call(task, usd=0.05)                    # the task's $10 is untouched by that
    asyncio.run(go())


def test_jobs_side_by_side_cannot_race_over_one_limit(ledger) -> None:
    async def go() -> list:
        with tb.task_scope("t-race") as task:
            for _ in range(36):
                await call(task)

            async def look() -> list:
                with tb.task_scope(profile="screen_question") as frame:
                    out = []
                    for _ in range(3):
                        try:
                            out.append(await call(frame))
                        except sl.TaskBudgetExhausted as exc:
                            out.append(exc)
                    return out
            results = await asyncio.gather(look(), look(), look())
        return [r for rs in results for r in rs]
    results = asyncio.run(go())
    held = [r for r in results if isinstance(r, sl.Hold)]
    refused = [r for r in results if isinstance(r, sl.TaskBudgetExhausted)]
    assert len(held) == 4 and len(refused) == 5            # the task had 4 left; nine were asked for
    assert all(r.scope == "" and r.limit == 40 for r in refused)


def test_a_released_call_counts_in_no_frame(ledger) -> None:
    async def go() -> None:
        with tb.task_scope("t-rel") as task:
            with tb.task_scope(profile="screen_question") as look:
                holds = [await call(look) for _ in range(3)]
                await sl.release(holds[0], "never sent")
                await call(look)                          # the released one gave its place back
    asyncio.run(go())


def test_each_hold_is_written_once_per_frame_of_its_chain(ledger) -> None:
    async def go() -> None:
        with tb.task_scope("t-rows") as task:
            await call(task)                              # 1 frame
            with tb.task_scope(profile="screen_question") as look:
                await call(look)                          # 2 frames
    asyncio.run(go())
    assert frame_rows(ledger) == 3


def test_frames_of_other_tasks_never_count_toward_each_other(ledger) -> None:
    async def go() -> None:
        with tb.task_scope("a") as a:
            for _ in range(40):
                await call(a)
        with tb.task_scope("a/screen_question.x") as lookalike:   # a root id that LOOKS like a's child
            await call(lookalike)
        with tb.task_scope("b") as b:
            with tb.task_scope(profile="screen_question") as look:
                for _ in range(3):
                    await call(look)
            await call(b)
    asyncio.run(go())


def test_the_caps_are_inclusive_at_their_exact_value(ledger) -> None:
    async def go() -> None:
        with tb.task_scope("t-edge") as task:
            with tb.task_scope(profile="screen_question") as look:
                exact = await call(look, usd=0.10)        # exactly the look's $0.10 cap: allowed
                assert isinstance(exact, sl.Hold)
                with pytest.raises(sl.TaskBudgetExhausted):
                    await call(look, usd=0.0001)          # one hair over it: refused
        with tb.task_scope("t-soft") as task2:
            with tb.task_scope(profile="cheap") as cheap:
                at_soft = await call(cheap, usd=0.01)     # exactly the cheap job's $0.01 soft cap
                assert not at_soft.conserve               # reaching it is not passing it
                past = await call(cheap, usd=0.0001)
                assert past.conserve_scopes == (cheap.task_id,)
    asyncio.run(go())


def test_a_job_opened_outside_any_task_is_named_as_the_task_it_is(ledger) -> None:
    async def go() -> None:
        with tb.task_scope(profile="screen_question") as alone:
            for _ in range(3):
                await call(alone)
            with pytest.raises(sl.TaskBudgetExhausted) as refused:
                await call(alone)
        text = str(refused.value)
        assert f"task {alone.task_id} has made 3 of its 3 cloud calls" in text and "job of" not in text
        assert alone.caps.describe() == f"task {alone.task_id}"
        with tb.task_scope("root-x") as root:
            with tb.task_scope(profile="screen_question") as look:
                assert look.caps.describe() == "the screen_question job of task root-x"
            assert root.caps.describe() == "task root-x"
    asyncio.run(go())


# -------------------------------------------------------------- conserving
def test_conserving_reaches_exactly_the_frames_the_ledger_names(ledger) -> None:
    async def go() -> None:
        with tb.task_scope("t-cons") as task:
            with tb.task_scope(profile="screen_question") as look:
                await call(look)
                hold = await call(look)                   # the look's soft cap ($0.05) not passed, but...
                last = await call(look)                   # ...its last call allowed
                assert not hold.conserve and last.conserve and last.conserve_scopes == (look.task_id,)
                look.conserve(last.conserve_scopes)
                assert look.conserving and not task.conserving
            assert not tb.current().conserving            # the turn goes on unhurried
            with tb.task_scope(profile="cheap") as cheap:
                over = await call(cheap, usd=0.02)        # past the cheap job's $0.01 soft cap only
                assert over.conserve_scopes == (cheap.task_id,)
            task.conserve()
            with tb.task_scope(profile="screen_question") as later:
                assert later.conserving                   # a frame inside a conserving task conserves
    asyncio.run(go())


def test_a_frame_conserves_only_itself_when_no_ledger_word_is_given() -> None:
    parent = tb.TaskBudget("p", 1, 2, 10)
    child = tb.TaskBudget("p/x.1", 1, 2, 3, parent=parent, scope="x")
    child.conserve()
    assert child.conserving and not parent.conserving
    child2 = tb.TaskBudget("p/y.2", 1, 2, 3, parent=parent, scope="y")
    child2.conserve(["p"])
    assert parent.conserving and child2.conserving and child.conserving


def test_the_ledger_file_is_migrated_and_says_its_version(ledger) -> None:
    async def go() -> None:
        with tb.task_scope("t-v") as task:
            await call(task)
    asyncio.run(go())
    db = sqlite3.connect(str(ledger))
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == sl.SCHEMA_VERSION == 5
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','index')")}
        assert {"hold_frames", "hold_frames_frame"} <= names
    finally:
        db.close()


# ------------------------------------------------------ the spoken fallback
REMINDERS_RECORD = ("Done: Look at the Reminders app window and read what it shows. Result: In the Reminders "
                    "app window, I can see:\n\n- **Reminder Lists (left panel):**\n  - “Today” — "
                    "shows 0 reminders.")


def test_the_fallback_never_reads_a_raw_record() -> None:
    said = tb2.spoken_facts([REMINDERS_RECORD])
    assert said == tb2._NONE_SAYABLE and "**" not in said and "\n" not in said


def test_the_fallback_says_the_sayable_facts_in_order_within_one_spoken_line(monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_STEP_SPEECH_MAX_CHARS", "80")
    facts = ["Done: closed the Reminders window.", REMINDERS_RECORD, "Did not work: open Messages (it was gone).",
             "Not started: read the reminders aloud."]
    said = tb2.spoken_facts(facts)
    assert said.startswith("Done: closed the Reminders window. Did not work: open Messages (it was gone).")
    assert said.endswith(tb2._MORE_UNSAID) and "Not started" not in said
    assert len(said) - len(tb2._MORE_UNSAID) - 1 <= 80


def test_the_fallback_bound_is_inclusive(monkeypatch) -> None:
    a, b = "Done: closed the window.", "Done: closed Messages."
    monkeypatch.setenv("JARVIS_STEP_SPEECH_MAX_CHARS", str(len(a) + 1 + len(b)))
    assert tb2.spoken_facts([a, b]) == f"{a} {b}"          # exactly the bound: both said
    monkeypatch.setenv("JARVIS_STEP_SPEECH_MAX_CHARS", str(len(a) + len(b)))
    assert tb2.spoken_facts([a, b]) == f"{a} {tb2._MORE_UNSAID}"


def test_the_fallback_is_whole_when_everything_fits() -> None:
    facts = ["Done: closed the Reminders window.", "Done: closed Messages."]
    assert tb2.spoken_facts(facts) == "Done: closed the Reminders window. Done: closed Messages."


def test_the_fallback_with_nothing_to_say_is_empty() -> None:
    assert tb2.spoken_facts([]) == "" and tb2.spoken_facts(["", "  "]) == ""


def test_the_fallback_never_says_a_secret() -> None:
    said = tb2.spoken_facts(["Done: typed [[secret:door_code]] into the field.", "Done: unlocked the door."])
    assert "secret" not in said and said.startswith("Done: unlocked the door.")
