"""sight_hidden: which places are held back, answered at once and then again once windows were looked into."""
from __future__ import annotations

import asyncio

import pytest

from backend.core.egress_verdict import CLEAN, sensitive, to_wire, unknown
from backend.core.secure_input import SecureInput
from backend.vision import sight_hidden as sh
from backend.vision import system_layers
from backend.vision.sending_rule import App, Kind
from backend.vision.window_facts import Glance, Placed

NOTES, BANK, NAMELESS = 10, 20, 30
APPS = {NOTES: App("com.example.notes", kind=Kind.OTHER), BANK: App("com.example.vault", kind=Kind.OTHER), NAMELESS: App()}
LAYERS = (system_layers.Layer("wallpaper", "send", below=-10, owners=("com.apple.windowserver",)),
          system_layers.Layer("apps", "judge", at=(0,)), system_layers.Layer("menu", "keep_home", at=(24,)))
OFF = SecureInput(enabled=False)


def window(number, pid=NOTES, layer=0, x=0.0):
    return Placed(number, pid, layer, (x, 0.0, 100.0, 50.0))


@pytest.fixture(autouse=True)
def rules(monkeypatch):
    monkeypatch.setattr(sh.protected_apps, "is_protected_app", lambda name: name == "com.example.vault")
    monkeypatch.setattr(sh.system_layers, "declared", lambda: LAYERS)
    monkeypatch.setattr(sh, "times", lambda: sh.Times(2.0, 1.0))
    monkeypatch.setattr("backend.vision.window_facts.limits", lambda: {"max_elements": 5})


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class Mac:
    def __init__(self, *windows):
        self.windows, self.secure_input, self.fails = windows, OFF, False

    def glance(self):
        if self.fails:
            raise RuntimeError("a title")
        return Glance(self.windows, self.secure_input)

    def apps(self, pids):
        return {pid: APPS[pid] for pid in pids}


class Worker:
    def __init__(self, fields=CLEAN):
        self.fields, self.asked, self.gate = fields, [], None

    async def request(self, request):
        self.asked.append([w["window_id"] for w in request["windows"]])
        if self.gate is not None:
            await self.gate.wait()
        return {"ok": True, "windows": [{"window_id": w["window_id"], "pages": [], "fields": to_wire(self.fields)}
                                        for w in request["windows"]]}


async def until(true):
    for _ in range(500):
        if true():
            return
        await asyncio.sleep(0.002)
    raise AssertionError("it never came")


def reading(mac, worker, then, origin=(0.0, 0.0)):
    """Run *then(reader, sent)* beside a started reader."""
    async def run():
        sent = []
        reader = sh.HiddenReader(lambda said: sent.append(said) or True, lambda: origin, mac=mac, worker=worker)
        reader.start()
        try:
            await then(reader, sent)
        finally:
            await reader.stop()
        return sent
    return asyncio.run(run())


def whys(said):
    return [p["why"] for p in said["places"]]


def test_a_window_is_hidden_until_it_is_known_to_hold_no_password_field():
    worker = Worker()

    async def then(_reader, sent):
        await until(lambda: len(sent) == 2)
    first, second = reading(Mac(window(1, x=30.0)), worker, then, origin=(10.0, 5.0))
    assert first["places"] == [{"box": [20.0, -5.0, 100.0, 50.0], "why": "not_known"}]
    assert second["places"] == [] and second["number"] > first["number"] and second["read_ns"] > first["read_ns"]
    assert worker.asked == [[1]]


def test_the_first_answer_does_not_wait_for_a_slow_app():
    worker = Worker()

    async def then(_reader, sent):
        worker.gate = asyncio.Event()
        await until(lambda: worker.asked)
        assert len(sent) == 1 and whys(sent[0]) == ["not_known"]
        worker.gate.set()
        await until(lambda: len(sent) == 2)
    reading(Mac(window(1)), worker, then)


@pytest.mark.parametrize("fields, readings", [(sensitive("password_field"), 2), (unknown("read_cut_short"), 1)])
def test_a_window_with_a_password_field_or_one_that_cannot_be_told_stays_hidden(fields, readings):
    worker = Worker(fields)

    async def then(reader, sent):
        await until(lambda: len(sent) == readings and worker.asked)
        await asyncio.sleep(0.02)
        reader.due()
        await until(lambda: len(sent) == readings + 1)
    sent = reading(Mac(window(1)), worker, then)
    assert all(whys(said) == ["not_known"] for said in sent) and worker.asked == [[1]]


def test_what_the_app_or_the_level_settles_is_not_looked_into():
    worker = Worker()

    async def then(_reader, sent):
        await until(lambda: sent)
        await asyncio.sleep(0.02)
    sent = reading(Mac(window(1, BANK), window(2, NAMELESS), window(3, layer=24), window(4, layer=99), window(5, BANK, 24)),
                   worker, then)
    assert whys(sent[0]) == ["protected_app", "not_known", "not_known", "protected_app"]
    assert len(sent) == 1 and worker.asked == []


@pytest.mark.parametrize("enabled", [True, None])
def test_secure_entry_hides_everything_and_so_does_not_knowing(enabled):
    mac = Mac(window(3, layer=24))
    mac.secure_input = SecureInput(enabled=enabled)

    async def then(_reader, sent):
        await until(lambda: sent)
    assert reading(mac, Worker(), then)[0]["secure_input"] is True


def test_what_cannot_be_read_is_not_sent_and_the_next_reading_is(caplog):
    mac = Mac(window(3, layer=24))
    mac.fails = True

    async def then(reader, sent):
        await until(lambda: "cannot be read" in caplog.text)
        assert sent == []
        mac.fails = False
        reader.due()
        await until(lambda: sent)
    reading(mac, Worker(), then)
    assert "a title" not in caplog.text


def test_a_worker_that_fails_leaves_the_window_hidden():
    class Broken(Worker):
        async def request(self, request):
            self.asked.append(request)
            raise RuntimeError("gone")
    worker = Broken()

    async def then(_reader, sent):
        await until(lambda: worker.asked)
        await asyncio.sleep(0.02)
        assert len(sent) == 1
    reading(Mac(window(1)), worker, then)


def test_no_limit_in_the_policy_looks_into_nothing(monkeypatch, caplog):
    def none():
        raise RuntimeError("no policy")
    monkeypatch.setattr("backend.vision.window_facts.limits", none)

    async def then(_reader, sent):
        await until(lambda: "cannot be looked into" in caplog.text)
        assert [whys(said) for said in sent] == [["not_known"]]
    reading(Mac(window(1)), Worker(), then)


def test_asked_many_times_it_reads_once_and_after_the_end_not_at_all():
    mac = Mac(window(3, layer=24))

    async def then(reader, sent):
        await until(lambda: len(sent) == 1)
        for _ in range(20):
            reader.due()
        await until(lambda: len(sent) == 2)
        await asyncio.sleep(0.02)
        assert len(sent) == 2
        await reader.stop()
        reader.due()
        await asyncio.sleep(0.02)
        assert len(sent) == 2
    reading(mac, Worker(), then)


def test_a_window_that_moved_is_hidden_at_once_and_looked_into_again():
    mac, worker = Mac(window(1)), Worker()

    async def then(reader, sent):
        await until(lambda: len(sent) == 2)
        mac.windows = (window(1, x=7.0),)
        reader.due()
        await until(lambda: len(sent) == 4)
    sent = reading(mac, worker, then)
    assert [whys(said) for said in sent] == [["not_known"], [], ["not_known"], []] and worker.asked == [[1], [1]]


def test_the_daemon_may_ask_after_the_reader_and_its_loop_have_ended():
    kept = []

    async def then(reader, sent):
        kept.append(reader)
        await until(lambda: sent)
    reading(Mac(window(3, layer=24)), Worker(), then)
    kept[0].due()                                                 # its loop is closed: nothing, and no error


# -- what is kept of a window ------------------------------------------------

def checked(*windows):
    clock = Clock()
    kept = sh.Checked(sh.Times(2.0, 1.0), clock)
    kept.shown(windows)
    return kept, clock


def test_an_answer_is_asked_for_again_before_it_ends():
    kept, clock = checked(window(1))
    kept.finish(kept.begin(1), False)
    clock.now += 0.99
    assert kept.begin(1) is None and kept.holds(1) is False
    clock.now += 0.01
    again = kept.begin(1)
    assert again is not None and kept.holds(1) is False           # the old answer still stands
    kept.finish(again, False)
    clock.now += 1.99
    assert kept.holds(1) is False
    clock.now += 0.01
    assert kept.holds(1) is None


def test_one_that_could_not_be_told_waits_and_a_change_of_it_does_not():
    kept, clock = checked(window(1))
    kept.finish(kept.begin(1), None)
    assert kept.begin(1) is None
    kept.shown([window(1, x=5.0)])
    assert kept.begin(1) is not None


def test_an_answer_about_a_window_that_moved_meanwhile_is_not_kept_and_it_is_asked_again():
    kept, _clock = checked(window(1))
    check = kept.begin(1)
    kept.shown([window(1, x=5.0)])
    kept.finish(check, False)
    assert kept.holds(1) is None and kept.begin(1) is not None


def test_another_window_in_front_or_one_that_closed_lets_what_is_known_go():
    kept, _clock = checked(window(1), window(2))
    for number in (1, 2):
        kept.finish(kept.begin(number), False)
    kept.shown([window(9, layer=24), window(1), window(2)])       # the menu bar is not in front
    assert (kept.holds(1), kept.holds(2)) == (False, False)
    kept.shown([window(2), window(1)])
    assert (kept.holds(1), kept.holds(2)) == (None, None) and kept.begin(1) is not None
    kept.finish(kept.begin(2), False)
    kept.shown([window(2)])
    kept.shown([window(2), window(1)])
    assert kept.holds(2) is False and kept.begin(1) is not None   # closed and back: nothing is known of it


def test_a_closed_windows_number_is_free_for_another_at_once():
    kept, _clock = checked(window(2), window(1))
    kept.finish(kept.begin(1), None)
    kept.shown([window(2)])
    kept.shown([window(2), window(1)])                            # the same place in front throughout
    assert kept.begin(1) is not None


def test_the_policy_says_how_long():
    assert 0 < REAL_TIMES().recheck_s < REAL_TIMES().check_ttl_s


def test_the_policys_milliseconds_are_seconds_here(monkeypatch):
    monkeypatch.setattr(sh.policy_file, "section", lambda _name: {"hidden": {"check_ttl_ms": 2000, "recheck_ms": 500}})
    assert REAL_TIMES() == sh.Times(2.0, 0.5)


@pytest.mark.parametrize("said", [None, {}, {"check_ttl_ms": 5}, {"check_ttl_ms": 5, "recheck_ms": 5}, {"check_ttl_ms": 5, "recheck_ms": 0},
                                  {"check_ttl_ms": True, "recheck_ms": 0.5}, {"check_ttl_ms": float("inf"), "recheck_ms": 1},
                                  {"check_ttl_ms": "5", "recheck_ms": 1}])
def test_without_usable_numbers_nothing_is_read(monkeypatch, said):
    monkeypatch.setattr(sh.policy_file, "section", lambda _name: {"hidden": said})
    with pytest.raises(RuntimeError, match="vision_loop.hidden"):
        REAL_TIMES()


REAL_TIMES = sh.times
