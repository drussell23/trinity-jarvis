"""site_permission: one site, one task, given by the user's own words and by nothing else."""
import ast
import asyncio
import copy
import logging
import pickle
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import intent_audit, site_origin, site_permission as sp
from backend.core.command_cancel import cancel_scope
from backend.core import voice_gate
from backend.core.command_identity import Utterance, utterance_scope, words_scope
from backend.core.egress_verdict import CLEAN, sensitive, unknown

ROOT = Path(__file__).resolve().parents[2]
SITE, PAGE = "example.com", "https://example.com/flights"
ASK = "find me a flight on example.com, please"


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def judge(directs=True, quote="a flight on example.com", seen=None):
    async def brain(messages, _tools):
        if seen is not None:
            seen.append(messages)
        args = {"directs": directs, "quote": quote, "reason": "r"}
        return SimpleNamespace(tool_calls=[SimpleNamespace(name="site_directive", parsed_arguments=lambda: args)])
    return brain


TYPED = Utterance(client="page")


def given(words=ASK, host=SITE, clock=None, utterance=TYPED, **said):
    with words_scope(words), utterance_scope(utterance):
        return asyncio.run(sp.from_words(host, brain=judge(**said), clock=clock or Clock()))


def refused(**kw):
    with pytest.raises(sp.AskFirst) as asked:
        given(**kw)
    return asked.value.reason


def policy(monkeypatch, **over):
    said = {**site_origin.declared(), **over}
    monkeypatch.setattr(site_origin, "declared", lambda: said)


def test_a_site_the_user_asks_for_may_be_read_for_the_task_and_no_longer():
    assert sp.verdict(PAGE) == unknown("no_site_permission")
    with sp.holding(given()) as held:
        assert sp.verdict(PAGE) == CLEAN and repr(held) == "SitePermission(live)"
    assert sp.verdict(PAGE) == unknown("no_site_permission")
    assert held.read(PAGE) == unknown("site_permission_over_task_ended") and repr(held) == "SitePermission(ended)"


def test_a_task_that_fails_ends_it_too():
    with pytest.raises(RuntimeError):
        with sp.holding(given()) as held:
            raise RuntimeError("no")
    assert held.read(PAGE).reason == "site_permission_over_task_ended" and sp.revoke_all("x") == 0


@pytest.mark.parametrize("words", ["look at https://example.com.", "open Example.com!", 'use "example.com" now'])
def test_the_site_is_found_however_it_is_written(words):
    said = " ".join(w for w in words.split() if "xample" in w)
    assert isinstance(given(words, quote=said), sp.SitePermission)


@pytest.mark.parametrize("words", ["find me a flight", "open mail.example.com", "open example.com.evil.io",
                                   "open notexample.com", "open example.com:8443", "open http://example.com",
                                   "open https://example.com@evil.io", "write to me@example.com", None])
def test_a_site_the_words_do_not_name_exactly_is_asked_about(words):
    assert refused(words=words) == "not_named"


def test_naming_it_is_not_asking_for_it():
    assert refused(words="don't open example.com", directs=False) == "not_asked_for"
    assert refused(quote="") == "not_asked_for" and refused(directs="yes") == "not_asked_for"
    assert refused(quote="open example.com now") == "not_asked_for"          # not the user's words
    assert refused(quote="find me a flight") == "not_asked_for"               # does not name the site


def spoken_by(standing, monkeypatch, mine=True, checked=True, **said):
    """A spoken command whose voice was judged *standing* (*mine*: the check is of this utterance)."""
    said = Utterance(client="mac", spoken=True, **said)
    settled = voice_gate.SpeakerResult(standing)
    check = voice_gate.SpeakerCheck(said if mine else TYPED, None, settled)
    begun = []
    monkeypatch.setattr(voice_gate.SpeakerCheck, "begin", classmethod(
        lambda cls, u: begun.append(u) or cls(u, None, voice_gate.SpeakerResult(voice_gate.Standing.CONFIRMED_REJECTED))))
    with voice_gate.speaker_scope(check if checked else None):
        try:
            return given(utterance=said), begun
        except sp.AskFirst as asked:
            return asked.reason, begun


def test_a_command_that_does_not_say_how_it_came_gives_nothing():
    assert refused(utterance=None) == "not_known_to_be_the_user"


def test_a_spoken_command_gives_it_in_the_owners_voice_only(monkeypatch):
    for standing in voice_gate.Standing:
        got, begun = spoken_by(standing, monkeypatch)
        owner = standing is voice_gate.Standing.VERIFIED_OWNER
        assert isinstance(got, sp.SitePermission) if owner else got == "not_known_to_be_the_user"
        assert begun == []                                                    # the turn's own check is used
    owner = voice_gate.Standing.VERIFIED_OWNER
    assert spoken_by(owner, monkeypatch, addressed=False)[0] == "not_known_to_be_the_user"


def test_the_check_of_another_utterance_says_nothing(monkeypatch):
    got, begun = spoken_by(voice_gate.Standing.VERIFIED_OWNER, monkeypatch, mine=False)
    assert got == "not_known_to_be_the_user" and len(begun) == 1
    assert len(spoken_by(voice_gate.Standing.VERIFIED_OWNER, monkeypatch, checked=False)[1]) == 1


def test_no_judge_no_permission():
    async def broken(_messages, _tools):
        raise RuntimeError("down")
    with words_scope(ASK), utterance_scope(TYPED), pytest.raises(sp.AskFirst) as asked:
        asyncio.run(sp.from_words(SITE, brain=broken))
    assert asked.value.reason == "not_asked_for"


def test_the_judge_sees_the_users_words_and_the_site_only():
    seen = []
    given(seen=seen)
    (system, user), = seen
    assert user["content"] == f"Site: {SITE}\nCommand: {ASK}" and ASK not in system["content"]


def test_the_policy_can_have_it_always_ask(monkeypatch):
    for value in (True, None, "false"):
        policy(monkeypatch, require_explicit_confirm=value)
        assert refused() == "always_asked"


@pytest.mark.parametrize("host", ["localhost", "192.168.1.1", "example.com/login", "https://example.com"])
def test_what_is_no_site_is_never_permitted(host):
    with pytest.raises(site_origin.NotASite):
        given(words=f"open {host}", host=host)


@pytest.mark.parametrize("address, said", [
    ("https://mail.example.com/", unknown("another_site")), ("https://example.com:8443/", unknown("another_site")),
    ("https://evil.io/example.com", unknown("another_site")), ("http://example.com/", unknown("address_scheme")),
    (None, unknown("address_scheme")), ("https://example.com@evil.io/", unknown("address_userinfo")),
    ("https://example.com/account/login", sensitive("private_page")), ("https://example.com/#/checkout", sensitive("private_page"))])
def test_another_site_and_a_private_page_stay_home_under_it(address, said):
    held = given()
    assert held.read(address) == said and held.read(PAGE) == CLEAN


def test_it_ends_when_nothing_is_read_and_a_read_keeps_it():
    clock = Clock()
    held = given(clock=clock)
    clock.now += 599.9
    assert held.read(PAGE) == CLEAN
    clock.now += 599.9
    assert held.read(PAGE) == CLEAN
    clock.now += 600
    assert held.read(PAGE) == unknown("site_permission_over_idle")
    clock.now -= 600
    assert held.read(PAGE) == unknown("site_permission_over_idle")            # over is over


def test_a_page_that_is_refused_does_not_keep_it():
    clock = Clock()
    held = given(clock=clock)
    clock.now += 599
    assert held.read("https://evil.io/") != CLEAN
    clock.now += 1
    assert held.read(PAGE) == unknown("site_permission_over_idle")


def test_reading_without_a_pause_does_not_make_it_last():
    clock = Clock()
    held = given(clock=clock)
    for _ in range(35):
        clock.now += 100
        assert held.read(PAGE) == CLEAN
    clock.now += 100
    assert held.read(PAGE) == unknown("site_permission_over_lifetime")


def test_it_holds_for_so_many_reads(monkeypatch):
    policy(monkeypatch, max_reads_per_task=2)
    held = given()
    assert [held.read(PAGE).reason for _ in range(3)] == ["", "", "site_permission_over_reads"]


def test_all_are_ended_at_once_and_the_first_reason_stays(caplog):
    caplog.set_level(logging.INFO)
    with sp.holding(given()) as one, sp.holding(given()) as two:
        assert sp.revoke_all("stop_looking") == 2 and sp.revoke_all("later") == 2
        assert {one.read(PAGE).reason, two.read(PAGE).reason} == {"site_permission_over_stop_looking"}
    assert sp.revoke_all("stop_looking") == 0
    assert "2 ended: stop_looking" in caplog.text and SITE not in caplog.text


def test_it_is_for_the_first_window_it_reads():
    assert sp.bound(7, 40) == unknown("no_site_permission") and sp.covers(PAGE) == unknown("no_site_permission")
    assert not sp.held()
    with sp.holding(given()):
        assert sp.held() and sp.bound(7, 40) == CLEAN and sp.bound(7, 40) == CLEAN
        assert sp.bound(7, 41) == sp.bound(8, 40) == unknown("another_window")


def test_a_frame_of_the_page_is_no_read_of_its_own(monkeypatch):
    policy(monkeypatch, max_reads_per_task=1)
    with sp.holding(given()):
        assert [sp.covers(PAGE) for _ in range(3)] == [CLEAN] * 3 and sp.covers("https://evil.io/") != CLEAN
        assert sp.verdict(PAGE) == CLEAN and sp.verdict(PAGE) != CLEAN


@pytest.fixture
def desktop(monkeypatch):
    from backend.core import desktop_watch
    watch = desktop_watch.DesktopWatch()
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: watch)
    monkeypatch.setattr(sp, "_FOLLOWED", [])

    def tell(kind, **detail):
        for told in list(watch._subscribers):
            told(desktop_watch.DesktopEvent(kind, desktop_watch.DesktopState(), None, detail))
    return SimpleNamespace(watch=watch, tell=tell)


def test_the_screens_sleeping_end_it(desktop):
    with sp.holding(given()), sp.holding(given()) as held:
        assert len(desktop.watch._subscribers) == 1
        desktop.tell("screens_woke")
        assert held.read(PAGE) == CLEAN
        desktop.tell("screens_slept")
        assert held.read(PAGE) == unknown("site_permission_over_screens_slept")


def test_a_new_watch_of_the_desktop_is_followed_too(desktop, monkeypatch):
    from backend.core import desktop_watch
    with sp.holding(given()):
        pass
    later = desktop_watch.DesktopWatch()
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: later)
    with sp.holding(given()):
        assert len(later._subscribers) == len(desktop.watch._subscribers) == 1


def test_the_browser_quitting_ends_it_and_another_app_does_not(desktop):
    with sp.holding(given()) as held:
        desktop.tell("app_terminated", pid=7)                                 # nothing was read yet
        assert held.bound(7, 40) == CLEAN
        desktop.tell("app_terminated", pid=8)
        desktop.tell("app_launched", pid=7)
        desktop.tell("app_terminated")
        assert held.read(PAGE) == CLEAN
        desktop.tell("app_terminated", pid=7)
        assert held.read(PAGE) == unknown("site_permission_over_browser_quit")


def test_stop_looking_ends_it():
    from backend.core import leases
    with sp.holding(given()) as held:
        try:
            asyncio.run(leases.revoke_all_sight_leases("stop_looking"))
        finally:
            leases.resume_sight()
        assert held.read(PAGE) == unknown("site_permission_over_stop_looking")


@pytest.mark.parametrize("locked", [True, False])
def test_the_screen_locking_ends_it(monkeypatch, locked):
    import sys
    from backend.macos_helper import system_event_monitor as sem
    monkeypatch.setitem(sys.modules, "voice_unlock.objc.server.screen_lock_detector",
                        SimpleNamespace(is_screen_locked=lambda: locked))
    emitted = []

    async def emit(event):
        emitted.append(event)
    monitor = SimpleNamespace(_is_screen_locked=not locked, _emit_event=emit)
    with sp.holding(given()) as held:
        assert asyncio.run(sem.SystemEventMonitor._update_screen_lock_status(monitor)) is True and emitted
        assert held.read(PAGE) == (unknown("site_permission_over_screen_locked") if locked else CLEAN)


def test_a_stopped_command_has_none():
    with cancel_scope("r-1") as token, sp.holding(given()):
        assert sp.verdict(PAGE) == CLEAN
        token.cancel("stop")
        assert sp.verdict(PAGE) == unknown("site_permission_over_command_stopped")


def test_it_is_not_made_copied_or_written_down():
    held, known = given(), site_origin.limits()
    with pytest.raises(TypeError):
        sp.SitePermission(site_origin.named(SITE, known), known, Clock(), mint=object())
    for act in (copy.copy, copy.deepcopy, pickle.dumps):
        with pytest.raises(TypeError):
            act(held)
    assert SITE not in repr(held) + str(held)


def test_the_clock_goes_on_while_the_machine_sleeps(monkeypatch):
    asked = []
    monkeypatch.setattr(sp.time, "CLOCK_BOOTTIME", 77, raising=False)
    monkeypatch.setattr(sp.time, "clock_gettime", lambda clock: asked.append(clock) or 5.0, raising=False)
    assert sp._now() == 5.0 and asked == [77]
    monkeypatch.delattr(sp.time, "CLOCK_BOOTTIME")
    monkeypatch.setattr(sp.time, "CLOCK_MONOTONIC", 78, raising=False)
    assert sp._now() == 5.0 and asked == [77, 78]
    monkeypatch.delattr(sp.time, "CLOCK_MONOTONIC")
    monkeypatch.setattr(sp.time, "monotonic", lambda: 6.0)
    assert sp._now() == 6.0


def test_only_the_two_known_places_say_what_the_users_words_are():
    """A permission is judged on them: a third place that set them could give one."""
    found = {}
    for path in (ROOT / "backend").rglob("*.py"):
        text = path.read_text(errors="replace")
        if "command_words" in text or "words_scope" in text:
            for call in (n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call)):
                said = ast.unparse(call.func)
                if said.endswith(("command_words.set", "words_scope")):
                    found.setdefault(said.rsplit(".", 1)[-1], set()).add(str(path.relative_to(ROOT)))
    assert found.get("set") == {"backend/core/command_identity.py", "backend/core/voice_two_brain.py"}
    assert found.get("words_scope") == WORDS_FROM


#: Where a command enters JARVIS.
WORDS_FROM = {"backend/api/unified_command_processor.py"}
