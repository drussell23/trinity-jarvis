"""What the sight daemon tells of the screen, read by the kernel (backend.vision.sight_events). Nothing is captured."""
from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import threading
import types
from contextlib import aclosing
from pathlib import Path

import pytest

from backend.core import policy_file
from backend.vision import sight_daemon as sd
from backend.vision import sight_events as se
from tests.vision.test_sight_daemon import NATIVE, STATES, Told, config, daemon, fast  # noqa: F401 -- fixtures

ROOT = Path(__file__).resolve().parents[2]
CAPTURE = ROOT / "JARVIS-Apple" / "JARVISKit" / "Sources" / "CSightCapture"


def event(seq=1, **over):
    return {"seq": seq, "kind": "changed", "epoch": 2, "display_time_ns": 30, "boxes": [[1, 2, 3, 4]], "whole": False,
            **over}


def message(*events, **over):
    return {"type": "changes", "events": list(events), "emitted_ns": 40, **over}


def test_a_message_is_read_whole():
    batch = se.parse(message(event(), event(2, kind="settled", boxes=[], whole=True)))
    assert batch.changes == (se.Change(1, "changed", 2, 30, ((1.0, 2.0, 3.0, 4.0),), False),
                             se.Change(2, "settled", 2, 30, (), True))
    assert (batch.emitted_ns, batch.missed, batch.provenance) == (40, False, "UNTRUSTED_SCREEN")
    assert se.parse(message(lagged={"dropped": 1, "since_seq": 0})).missed


def test_what_is_held_back_says_why_and_nothing_else_does():
    batch = se.parse(message(event(kind="withheld", why="password_field")))
    assert (batch.changes[0].kind, batch.changes[0].why) == ("withheld", "password_field")
    assert se.parse(message(event())).changes[0].why == ""


def test_both_sides_have_the_same_kinds_and_reasons():
    import re
    folder = ROOT / "JARVIS-Apple" / "JARVISKit" / "Sources" / "JARVISSight"
    reasons = re.search(r"enum Withheld.*?\n}", (folder / "HiddenPlaces.swift").read_text(), re.S).group()
    assert set(re.findall(r'= "(\w+)"', reasons)) == se.REASONS
    kinds = re.search(r"enum Kind: String, Sendable \{ case ([\w, ]+) }", (folder / "ScreenDelta.swift").read_text()).group(1)
    assert set(kinds.split(", ")) == se.KINDS


def test_a_stream_sends_what_is_hidden_and_asks_for_it_again(fast):
    asked = []
    told = Told()
    stream = sd.RemoteStream(told, STATES, 0, config(), se.SightEvents(lambda: asked.append(1)))
    assert stream.hide({"number": 1}) and told.told[-1] == ("hidden", {"number": 1})
    stream.heard({"type": "hidden_due"})
    assert asked == [1]
    told.up = False
    assert not stream.hide({"number": 2})
    sd.RemoteStream(Told(), STATES, 0, config()).heard({"type": "hidden_due"})       # no one is told its changes


def test_what_is_hidden_is_sent_in_the_points_of_the_pictures():
    found = {"number": 4, "secure_input": False, "places": [{"box": [1500, 30.5, 20, 10], "why": "password_field"}]}
    assert se.hidden(found, 77, (1440, 20)) == {
        "number": 4, "read_ns": 77, "secure_input": False,
        "places": [{"box": [60, 10.5, 20, 10], "why": "password_field"}]}
    assert se.hidden({**found, "secure_input": None}, 77, (0, 0))["secure_input"] is True


def test_a_new_reading_is_asked_of_whoever_reads_and_a_failure_is_not_the_daemons(caplog):
    asked = []
    se.SightEvents(lambda: asked.append(1)).hidden_due()
    se.SightEvents().hidden_due()

    def fails():
        raise RuntimeError("My Bank")
    se.SightEvents(fails).hidden_due()
    assert asked == [1] and "RuntimeError" in caplog.text and "My Bank" not in caplog.text


@pytest.mark.parametrize("bad", [event(kind="withheld"), event(kind="withheld", why="My Bank"),
                                 event(why="not_known"), event(kind="secret-word"), event(boxes=[[1, 2, 3]]), event(boxes=[["a", 1, 2, 3]]),
                                 {k: v for k, v in event().items() if k != "epoch"}, None])
def test_one_that_cannot_be_read_is_refused_without_its_words(bad):
    with pytest.raises(ValueError) as refused:
        se.parse(message(bad))
    assert "secret-word" not in str(refused.value)


def test_the_policy_declares_every_number_and_each_has_one_home():
    found, notice = se.settings(), policy_file.section("vision_loop")["notice"]
    assert found["burst"]["max_waste"] == notice["max_waste"]
    assert found["regions"]["noise_levels"] == notice["noise_levels"]
    declared = policy_file.section("vision_loop")["events"]
    assert "max_waste" not in declared["burst"] and "noise_levels" not in declared["regions"]
    assert found["outbox"]["max_bytes"] < sd.setting("max_frame_bytes")


@pytest.mark.parametrize("missing", ["events", "notice"])
def test_without_the_policy_nothing_is_guessed(monkeypatch, missing):
    whole = {k: v for k, v in policy_file.section("vision_loop").items() if k != missing}
    monkeypatch.setattr(policy_file, "section", lambda _name: whole)
    with pytest.raises(RuntimeError, match="not told"):
        se.settings()


async def _read(events, tell):
    async with aclosing(events.follow()) as told:
        first = asyncio.ensure_future(anext(told))
        await asyncio.sleep(0)
        tell()
        return await asyncio.wait_for(first, 5)


def test_a_reader_hears_from_another_thread_in_one_wake():
    async def run():
        events, wakes = se.SightEvents(), []
        loop = asyncio.get_running_loop()
        real = loop.call_soon_threadsafe
        loop.call_soon_threadsafe = lambda f, *a, **k: (wakes.append(f), real(f, *a, **k))[1]

        def tell():
            thread = threading.Thread(target=lambda: [events.heard(message(event(i))) for i in range(3)])
            thread.start()
            thread.join()
        batch = await _read(events, tell)
        assert [c.seq for c in batch.changes] == [0, 1, 2] and not batch.missed and len(wakes) == 1
        assert events._readers == []                              # gone with its reader
    asyncio.run(run())


def test_a_slow_reader_keeps_the_newest_and_is_told_it_missed_some():
    async def run():
        events = se.SightEvents()
        events.settings["outbox"]["max_events"] = 2
        async with aclosing(events.follow()) as told:
            first = asyncio.ensure_future(anext(told))
            await asyncio.sleep(0)
            for i in range(5):
                events.heard(message(event(i)))
            batch = await first
            assert [c.seq for c in batch.changes] == [3, 4] and batch.missed
            events.heard(message(event(9)))
            batch = await anext(told)
            assert [c.seq for c in batch.changes] == [9] and not batch.missed
    asyncio.run(run())


def test_as_many_as_fit_are_no_loss_and_a_loss_is_not_forgotten_by_what_comes_after():
    async def run():
        events = se.SightEvents()
        events.settings["outbox"]["max_events"] = 2
        async with aclosing(events.follow()) as told:
            first = asyncio.ensure_future(anext(told))
            await asyncio.sleep(0)
            events.heard(message(event(1), event(2)))
            assert not (await first).missed
            events.heard(message(lagged={"dropped": 1, "since_seq": 2}))
            events.heard(message(event(3)))
            batch = await anext(told)
            assert batch.missed and [c.seq for c in batch.changes] == [3]
            waiting = asyncio.ensure_future(anext(told))
            for _ in range(5):
                await asyncio.sleep(0)
            assert not waiting.done()                             # nothing new: it is not woken with nothing
            events.heard(message(lagged={"dropped": 1, "since_seq": 3}))
            events.ended("gone")
            assert (await asyncio.wait_for(waiting, 5)).missed    # the loss is told before the end
            with pytest.raises(se.EventsDown):
                await anext(told)
    asyncio.run(run())


@pytest.mark.parametrize("kind", sorted(se.KINDS))
def test_every_kind_the_daemon_says_is_known(kind):
    assert se.parse(message(event(kind=kind, **({"why": "not_known"} if kind == "withheld" else {})))).changes[0].kind == kind
    source = (ROOT / "JARVIS-Apple/JARVISKit/Sources/JARVISSight/ScreenDelta.swift").read_text(encoding="utf-8")
    said = next(line for line in source.splitlines() if "enum Kind" in line)
    assert kind in said and said.split("case ")[1].count(",") + 1 == len(se.KINDS)


def test_words_that_cannot_be_read_are_a_loss_and_an_empty_message_is_no_wake():
    async def run():
        events = se.SightEvents()

        def tell():
            events.heard(message())
            assert not events._readers[0]._ready.is_set() and not events._readers[0]._missed
            events.heard({"type": "changes"})
        batch = await _read(events, tell)
        assert batch.changes == () and batch.missed
    asyncio.run(run())


def test_a_stream_that_ends_is_told_after_what_waited_and_to_those_who_come_later():
    async def run():
        events = se.SightEvents()
        async with aclosing(events.follow()) as told:
            first = asyncio.ensure_future(anext(told))
            await asyncio.sleep(0)
            events.heard(message(event(7)))
            events.ended("it is gone")
            assert [c.seq for c in (await asyncio.wait_for(first, 5)).changes] == [7]
            with pytest.raises(se.EventsDown, match="it is gone"):
                await asyncio.wait_for(anext(told), 5)
        with pytest.raises(se.EventsDown, match="it is gone"):
            await asyncio.wait_for(anext(events.follow()), 5)
        assert events._readers == []
    asyncio.run(run())


def test_a_reader_is_told_once_when_the_daemon_is_lost(fast):  # noqa: F811
    ends = []
    listener = types.SimpleNamespace(settings={}, heard=None, ended=ends.append)
    one = sd.RemoteStream(Told(), STATES, 0, config(), listener)
    one.lost("jarvis-sightd is gone")
    one.lost("it was stopped")
    assert ends == ["jarvis-sightd is gone"]


def test_a_reader_whose_loop_ended_does_not_stop_the_others():
    events, reader = se.SightEvents(), None

    async def make():
        return se._Reader(4)
    reader = asyncio.run(make())
    events._readers.append(reader)
    events.heard(message(event()))


def test_a_stream_with_a_listener_asks_and_passes_on_and_one_without_does_not(fast):  # noqa: F811
    heard = []
    listener = types.SimpleNamespace(settings={"a": 1}, heard=heard.append)
    extension = types.SimpleNamespace(ring_layout=lambda: {"states": STATES})
    told = Told()
    one = sd.Capture(told, extension, listener).CaptureStream(0, config())
    assert told.told[0][1]["events"] == {"a": 1}
    one.heard(message(event()))
    assert heard == [message(event())] and "changes" not in one._answers
    quiet = sd.Capture(Told(), extension).CaptureStream(0, config())
    quiet.heard(message(event()))
    assert "changes" not in quiet._answers


@NATIVE
def test_the_real_program_takes_the_policys_numbers_and_names_one_it_cannot(daemon):  # noqa: F811
    events = se.SightEvents()
    one = sd.RemoteStream(daemon, STATES, 0, config(), events)
    assert one.start(), one.last_error()
    one.stop()
    del events.settings["media"]["min_fps"]
    with pytest.raises(sd.Unavailable, match="events.media.min_fps"):
        sd.RemoteStream(daemon, STATES, 0, config(), events)


# -- the exact hash and the noise check, compiled on their own ------------------------------------------

PROBE = r"""
#include "region_hash.h"
#include <cstdio>
#include <vector>
using namespace jarvis::vision;
int main() {
    const uint32_t W = 40, H = 20, STRIDE = W * 4 + 16;                      // two pixels a point, padded rows
    std::vector<uint8_t> px(STRIDE * H);
    for (size_t i = 0; i < px.size(); ++i) px[i] = (uint8_t)(i * 7 % 200 + 10);
    PictureView v{px.data(), W, H, STRIDE, 2.0};
    auto hash = [&](double x, double y, double w, double h) { return region_hash(v, x, y, w, h); };
    printf("%016llx\n", (unsigned long long)hash(3, 2, 5, 4));
    uint64_t before = hash(3, 2, 5, 4);
    px[4 * STRIDE + 5 * 4]++;  printf("%d", hash(3, 2, 5, 4) == before);      // the pixel left of it
    px[4 * STRIDE + 6 * 4]++;  printf("%d", hash(3, 2, 5, 4) == before);      // its first pixel
    px[4 * STRIDE + 6 * 4]--;
    px[11 * STRIDE + 15 * 4 + 3]++; printf("%d", hash(3, 2, 5, 4) == before); // its last
    px[11 * STRIDE + 15 * 4 + 3]--; printf("%d", hash(3, 2, 5, 4) == before);
    printf("%d%d", hash(3.4, 2, 4.6, 4) == before, hash(20, 0, 5, 5) == 0);   // parts of a pixel count; outside: none
    printf("%d%d\n", hash(-5, -5, 100, 100) == hash(0, 0, 20, 10), hash(0, 0, 0, 5) == 0);

    PictureBaseline told;
    auto noise = [&](int levels) { return (int)told.is_noise(v, 3, 2, 5, 4, levels); };
    printf("%d", noise(2));                                                   // nothing told yet
    told.keep(v, 0, 0, 20, 10);
    printf("%d", noise(2));                                                   // no difference in what it keeps
    uint8_t& kept = px[6 * STRIDE + 8 * 4 + 1];                               // a pixel it keeps (even, even)
    kept += 2; printf("%d", noise(2)); kept += 1; printf("%d", noise(2)); printf("%d", noise(3));
    kept -= 6; printf("%d", noise(2)); printf("%d", noise(3)); kept += 3;
    px[7 * STRIDE + 9 * 4] += 90; printf("%d", noise(2));                     // one it does not keep: not noise
    kept += 9; told.keep(v, 0, 0, 3, 10); printf("%d", noise(2));             // told of elsewhere
    told.keep(v, 3, 2, 5, 4); kept += 1; printf("%d", noise(2));              // told of: compared with that now
    PictureView other{px.data(), W, H / 2, STRIDE, 2.0};
    printf("%d\n", (int)told.is_noise(other, 3, 2, 5, 4, 200));               // another size says nothing
}
"""


@pytest.fixture(scope="module")
def probed(tmp_path_factory):
    compiler = shutil.which("c++") or shutil.which("clang++")
    if compiler is None or sys.platform == "win32":
        pytest.skip("no C++ compiler here")
    made = tmp_path_factory.mktemp("region")
    (made / "probe.cpp").write_text(PROBE)
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Werror", f"-I{CAPTURE}", str(made / "probe.cpp"), "-o",
                    str(made / "probe")], check=True, capture_output=True, text=True, timeout=120)
    return subprocess.run([str(made / "probe")], check=True, capture_output=True, text=True, timeout=30).stdout.split()


def test_the_hash_is_xxh3_of_the_places_size_and_pixels(probed):
    xxhash = pytest.importorskip("xxhash")
    stride, pixels = 176, bytes(i * 7 % 200 + 10 for i in range(176 * 20))
    rows = b"".join(pixels[y * stride + 6 * 4:y * stride + 16 * 4] for y in range(4, 12))
    size = (10).to_bytes(4, "little") + (8).to_bytes(4, "little")
    assert probed[0] == xxhash.xxh3_64_hexdigest(size + rows)
    assert probed[1] == "10011111"


def test_noise_is_a_level_or_two_from_what_was_told_and_nothing_else(probed):
    assert probed[2] == "00101010010"
