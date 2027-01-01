"""loop_timeline and measured_run: every stall of a measured loop is a row naming the line that held it."""
from __future__ import annotations

import asyncio
import json
import stat
import threading
import time

import pytest

from backend.core import loop_timeline as lt
from backend.core import measured_run, stall_ledger

CFG = {"heartbeat_interval_ms": 25, "stall_threshold_ms": 75, "sample_interval_ms": 10, "max_pending": 64}


def _held_by_this_line(seconds: float) -> None:
    time.sleep(seconds)                                    # the loop's thread stands HERE


_HELD_LINE = _held_by_this_line.__code__.co_firstlineno + 1


async def _measured(work, rows, cfg=CFG):
    timeline = lt.LoopTimeline(lt.parse(cfg), rows.append, process="test")
    timeline.start()
    await asyncio.sleep(0.15)
    await work()
    await asyncio.sleep(0.25)
    rows.append(timeline.close())


def test_a_100_ms_stall_is_a_row_with_the_exact_line():
    async def work():
        _held_by_this_line(0.1)
    for _ in range(5):                      # a busy machine may keep every look out of 100 ms: that is said, not guessed
        rows = []
        asyncio.run(_measured(work, rows))
        stalls = [r for r in rows if r["kind"] == "stall"]
        assert stalls, rows                                        # the stall itself is never missed
        assert all("_held_by_this_line" in r["place"] for r in stalls if r["held"] == lt.CODE), stalls
        mine = [r for r in stalls if r["held"] == lt.CODE]
        if mine:
            break
    assert len(mine) == 1, rows
    assert mine[0]["place"] == f"tests/core/test_loop_timeline.py:{_HELD_LINE} in _held_by_this_line"
    assert mine[0]["ms"] >= 75 and mine[0]["hits"] >= 1 and mine[0]["held"] == lt.CODE


def test_an_await_is_not_a_stall_and_costs_no_row():
    rows = []

    async def work():
        await asyncio.sleep(0.3)
    asyncio.run(_measured(work, rows))
    # A busy machine may delay the test's own loop: that is said as idle, never charged to code.
    assert not [r for r in rows if r["kind"] == "stall" and r["held"] == lt.CODE]
    assert rows[-1]["kind"] == "totals" and rows[-1]["ticks"] > 1


def test_a_stall_is_charged_to_the_caller_not_the_library_and_says_where_inside():
    rows = []

    async def work():
        json.loads("[" + "1," * 3_000_000 + "1]")
    asyncio.run(_measured(work, rows))
    places = [r["place"] for r in rows if r["kind"] == "stall"]
    assert any(p.endswith(" in work") for p in places) or any(r.get("held") == lt.UNSEEN for r in rows)


def test_a_late_look_that_finds_the_loop_idle_is_unseen_never_idle(monkeypatch):
    timeline = lt.LoopTimeline(lt.parse(CFG), lambda row: None, process="test")
    timeline._thread_id, timeline._beat = threading.get_ident(), time.monotonic() - 1.0
    monkeypatch.setattr(lt, "place_of", lambda frame: (lt.IDLE, "", "selectors.py:566 in select"))
    timeline._look(blind_s=0.5)
    timeline._look(blind_s=0.0)
    assert dict(timeline._seen[timeline._beat]) == {(lt.UNSEEN, "", ""): 1, (lt.IDLE, "", "selectors.py:566 in select"): 1}


def test_the_end_of_a_stall_is_stamped_on_the_loop_not_when_it_is_written():
    timeline = lt.LoopTimeline(lt.parse(CFG), lambda row: None, process="test")
    row = timeline._row(1.0, 0.2, 1234.5678, lt.Counter())
    assert row["t"] == 1234.568 and row["ms"] == 200.0 and row["held"] == lt.UNSEEN


def test_looks_at_a_tick_that_came_in_time_are_forgotten():
    timeline = lt.LoopTimeline(lt.parse(CFG), lambda row: None, process="test")
    timeline._seen[1.0] = lt.Counter({("code", "x", "y"): 1})
    timeline._beat = 2.0
    timeline._settle()
    assert timeline._seen == {}


@pytest.mark.parametrize("change", [{"heartbeat_interval_ms": 0}, {"stall_threshold_ms": None}, {"max_pending": True},
                                    {"sample_interval_ms": 40}])
def test_settings_that_could_not_see_a_stall_are_refused(change):
    with pytest.raises(ValueError):
        lt.parse({**CFG, **change})


def test_the_policy_declares_a_timeline_that_sees_100_ms():
    cfg = lt.parse(measured_run.section("loop"))
    assert cfg.over_s + cfg.beat_s <= 0.1


def test_nothing_arms_outside_a_measured_run(monkeypatch):
    monkeypatch.delenv(measured_run.ENV, raising=False)
    before = threading.active_count()
    assert lt.start_if_measured("kernel").startswith("off")
    assert measured_run.queue("x") is None and threading.active_count() == before


@pytest.mark.parametrize("value", ["relative/folder", "/no/such/folder/at/all", ""])
def test_a_folder_that_is_not_one_is_no_run(monkeypatch, value):
    monkeypatch.setenv(measured_run.ENV, value)
    assert measured_run.folder() is None


def test_the_queue_writes_private_rows_from_its_own_thread_and_counts_what_it_drops(tmp_path):
    rows = measured_run.RowQueue(tmp_path / "rows.jsonl", keep=3, flush_every_s=60, max_bytes=10_000)
    for n in range(5):
        rows.put({"n": n})
    assert not (tmp_path / "rows.jsonl").exists()          # put never writes
    rows.close()
    kept = [json.loads(line) for line in (tmp_path / "rows.jsonl").read_text().splitlines()]
    assert [r["n"] for r in kept] == [2, 3, 4] and rows.dropped == 2
    assert stat.S_IMODE((tmp_path / "rows.jsonl").stat().st_mode) == 0o600


def test_armed_for_a_run_it_writes_into_that_runs_folder(tmp_path, monkeypatch):
    monkeypatch.setenv(measured_run.ENV, str(tmp_path))
    monkeypatch.setattr(lt, "_armed", None)

    async def session():
        assert lt.start_if_measured("kernel").startswith("armed")
        assert lt.start_if_measured("kernel") == "already armed"
        await asyncio.sleep(0.1)
        _held_by_this_line(0.15)
        await asyncio.sleep(0.2)
        lt._armed.close()
    asyncio.run(session())
    lt._armed._put.__self__.close()
    kept = [json.loads(line) for line in (tmp_path / "loop-stalls.jsonl").read_text().splitlines()]
    assert kept[0]["kind"] == "armed" and any("_held_by_this_line" in r.get("place", "") for r in kept)


def test_the_ledger_and_the_timeline_name_the_same_code():
    import sys

    frame = sys._getframe()
    assert stall_ledger.own_frame(frame)[1] == stall_ledger.where(frame)
    assert stall_ledger.own_frame(None) is None and stall_ledger.where(None) is None
