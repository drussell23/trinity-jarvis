"""The capture scope: only apps that are named and not protected are captured, and it stays true while a stream runs.

No screen is captured and no stream is made: the keeper drives a scripted
stream and a scripted capture source; who is protected is the real
``protected_apps`` reading the real policy. Who is NAMED is declared here
(the policy's own list is the operator's): every test runs with a protected
app and the notification surface on the allow list, so each one also shows
that denial wins.
"""
from __future__ import annotations

import asyncio
import threading
import time
import types

import pytest

from backend.core import desktop_watch, policy_file, preference_files, protected_apps, recurring_failure
from backend.vision import capture_scope
from backend.vision.capture_scope import ScopeKeeper, ScopeUnsettled

TERMINAL = ("com.apple.Terminal", 100)
EDITOR = ("com.example.editor", 200)
VAULT = ("com.1password.mac", 300)                   # protected_apps' fixed denylist
BANNERS = ("com.apple.notificationcenterui", 400)    # the policy's sensitive classes
OTHER = ("com.example.other", 500)                   # protected by nothing, named by nobody
NAMED = ["com.apple.Terminal", "com.example.editor", "com.1password.mac", "com.apple.notificationcenterui"]


def declare(monkeypatch, **scope):
    """The policy as it is, with these keys of its capture scope replaced."""
    real = policy_file.section

    def section(name):
        found = real(name)
        if name != "vision_loop":
            return found
        capture = dict(found["capture"])
        capture["scope"] = {**capture["scope"], **scope}
        return {**found, "capture": capture}
    monkeypatch.setattr(policy_file, "section", section)


def allowed(running, granted=()):
    return capture_scope.allowed(running, capture_scope.may_be_seen(granted))


@pytest.fixture(autouse=True)
def _named(monkeypatch):
    declare(monkeypatch, allowed_apps=list(NAMED))


@pytest.fixture(autouse=True)
def _fresh():
    desktop_watch.reset_for_tests()
    recurring_failure.reset_for_tests()
    preference_files.reset_for_tests()
    yield
    desktop_watch.reset_for_tests()
    recurring_failure.reset_for_tests()


class Stream:
    """A native stream, as far as the scope asks and drives it."""

    def __init__(self, running, log):
        self.running, self.log, self.fail = list(running), log, None
        self.epoch, self.refuse = 1, 0
        self.applied = threading.Event()
        self.config = None

    def capturable_applications(self):
        self.log.append("list")
        if self.fail:
            raise RuntimeError(self.fail)
        return list(self.running)

    def update_config(self, config):
        self.config = config

    def quarantine(self):
        self.log.append("quarantine")
        self.epoch += 1
        return self.epoch

    def set_scope(self, bundle_ids, except_windows, timeout_ms):
        self.log.append(("set_scope", tuple(bundle_ids)))
        self.epoch += 1
        if self.refuse:
            self.refuse -= 1
            return 0
        self.applied.set()
        return self.epoch

    def last_error(self):
        return "the capture source refused the new filter: scripted"


async def until(predicate, within=5.0):
    """Wait for *predicate*, looking again as soon as the loop has run."""
    deadline = time.monotonic() + within
    while not predicate():
        assert time.monotonic() < deadline, "the condition did not come about"
        await asyncio.sleep(0.005)


def said(kind):
    watch = desktop_watch.get_desktop_watch()
    watch._deliver(desktop_watch.DesktopEvent(kind, None, None))


def keeper_for(running, monkeypatch, files=(), granted=()):
    log = []
    stream = Stream(running, log)
    monkeypatch.setattr(capture_scope, "authority_paths", lambda: list(files))
    return ScopeKeeper(stream, allowed(running, granted), granted), stream, stream, log


# ------------------------------------------------------------------ who may be seen
def test_only_apps_that_are_named_and_not_protected_are_in_a_scope():
    scope = allowed([TERMINAL, EDITOR, VAULT, BANNERS, OTHER])
    assert scope == frozenset({TERMINAL, EDITOR})


def test_an_app_nobody_named_is_never_in_a_scope():
    assert not protected_apps.is_protected_app(OTHER[0])
    assert allowed([OTHER, TERMINAL]) == frozenset({TERMINAL})
    assert not capture_scope.permitted(OTHER[0], capture_scope.may_be_seen())


def test_a_protected_app_is_not_in_a_scope_though_the_allow_list_names_it():
    names = capture_scope.may_be_seen()
    assert {"com.1password.mac", "com.apple.notificationcenterui"} <= names
    assert not capture_scope.permitted(VAULT[0], names) and not capture_scope.permitted(BANNERS[0], names)
    assert capture_scope.permitted(TERMINAL[0], names)


def test_the_allow_list_is_exact_names_in_any_case_and_never_a_pattern(monkeypatch):
    declare(monkeypatch, allowed_apps=["  COM.Apple.TERMINAL ", "com.example.*", "*"])
    assert capture_scope.allow_list() == frozenset({"com.apple.terminal", "com.example.*", "*"})
    assert allowed([TERMINAL, EDITOR, OTHER]) == frozenset({TERMINAL})


def test_every_app_the_shipped_policy_names_may_really_be_seen():
    """The list as it ships (not this file's stand-in): it names something,
    and nothing on it is a protected app that denial would silently drop."""
    shipped = policy_file.parse_strict(policy_file.location().read_text(encoding="utf-8"))
    scope = shipped["vision_loop"]["capture"]["scope"]
    names = frozenset(name.strip().lower() for name in scope["allowed_apps"])
    assert scope["mode"] == capture_scope.ALLOWLIST and names
    assert [name for name in sorted(names) if not capture_scope.permitted(name, names)] == []


# ------------------------------------------------------------------ the whole desktop
@pytest.fixture
def unlocked(monkeypatch):
    """As it will be once protected pages are kept from being sent."""
    monkeypatch.setattr(capture_scope, "SENDING_RULE_ENFORCED", True)
    declare(monkeypatch, mode="whole_desktop")


def test_the_whole_desktop_is_locked_until_the_sending_rule_is_enforced(monkeypatch):
    assert capture_scope.SENDING_RULE_ENFORCED is False
    declare(monkeypatch, mode="whole_desktop")
    made = []
    with pytest.raises(ScopeUnsettled, match="nothing yet keeps protected pages from being sent"):
        capture_scope.scoped_stream(_scripted_extension([TERMINAL], made), 0, types.SimpleNamespace(capture_scope=None))
    assert made == []


def test_unlocked_it_shows_everything_without_asking_what_runs(unlocked):
    made = []
    stream, scope = capture_scope.scoped_stream(_scripted_extension([TERMINAL], made), 0,
                                                types.SimpleNamespace(capture_scope=None), granted=["com.example.x"])
    assert scope == capture_scope.EVERYTHING and stream.config.capture_scope == ["*"]
    assert "list" not in stream.log
    names = capture_scope.may_be_seen()
    assert capture_scope.permitted(OTHER[0], names) and capture_scope.permitted(VAULT[0], names)


def test_a_star_in_the_allow_list_or_a_grant_is_not_the_whole_desktop(monkeypatch):
    declare(monkeypatch, allowed_apps=["*"])
    named_star = ("*", 600)                                         # an app that calls itself so
    for granted in ((), ("*",)):
        assert allowed([TERMINAL, VAULT, named_star], granted) == frozenset()


async def test_going_back_to_the_allow_list_shuts_the_gate_before_anything_slower(unlocked, monkeypatch):
    log = []
    stream = Stream([TERMINAL, VAULT], log)
    keeper = ScopeKeeper(stream, capture_scope.EVERYTHING)
    keeper._settle()
    assert log == []                                                # nothing changed: nothing asked
    declare(monkeypatch, mode="allowlist")
    keeper._settle()
    assert log == ["quarantine", "list", ("set_scope", (TERMINAL[0],))]


def test_a_running_whole_desktop_stream_keeps_no_frame_once_it_is_locked(unlocked, monkeypatch):
    log = []
    keeper = ScopeKeeper(Stream([TERMINAL], log), capture_scope.EVERYTHING)
    monkeypatch.setattr(capture_scope, "SENDING_RULE_ENFORCED", False)
    with pytest.raises(ScopeUnsettled):
        keeper._settle()
    assert log == ["quarantine"] and keeper.status()["held"]


def test_an_empty_allow_list_captures_nothing(monkeypatch):
    declare(monkeypatch, allowed_apps=[])
    assert allowed([TERMINAL, EDITOR]) == frozenset()
    made = []
    config = types.SimpleNamespace(capture_scope=None)
    stream, scope = capture_scope.scoped_stream(_scripted_extension([TERMINAL, EDITOR], made), 0, config)
    assert scope == frozenset() and stream.config.capture_scope == []


@pytest.mark.parametrize("scope", [
    {"allowed_apps": None}, {"allowed_apps": "com.apple.Terminal"}, {"allowed_apps": ["com.apple.Terminal", ""]},
    {"allowed_apps": ["com.apple.Terminal", 7]}, {"mode": "everything"}, {"mode": None},
])
def test_an_allow_list_that_is_missing_or_malformed_makes_no_stream(scope, monkeypatch):
    declare(monkeypatch, **scope)
    made = []
    with pytest.raises(ScopeUnsettled, match="vision_loop.capture.scope"):
        capture_scope.scoped_stream(_scripted_extension([TERMINAL], made), 0, types.SimpleNamespace(capture_scope=None))
    assert made == []                                  # not even made: nothing could start it


def test_an_app_granted_for_one_stream_is_in_its_scope_and_a_protected_one_is_not_even_then():
    assert allowed([TERMINAL, OTHER], granted=["COM.Example.Other"]) == frozenset({TERMINAL, OTHER})
    assert allowed([TERMINAL, ("com.bitwarden.desktop", 7)], granted=["com.bitwarden.desktop"]) == frozenset({TERMINAL})
    assert protected_apps.is_protected_app("com.bitwarden.desktop")
    assert allowed([TERMINAL, OTHER]) == frozenset({TERMINAL})          # the grant was that stream's alone


@pytest.mark.parametrize("bundle", [
    "com.apple.notificationcenterui", "com.apple.UserNotificationCenter", "com.apple.SecurityAgent",
    "com.apple.LocalAuthentication.UIAgent", "com.apple.NetAuthAgent", "com.apple.loginwindow",
])
def test_the_systems_notification_and_password_surfaces_are_never_in_a_scope(bundle):
    assert protected_apps.is_protected_app(bundle)
    assert allowed([(bundle, 1), TERMINAL], granted=[bundle]) == frozenset({TERMINAL})


def test_an_app_without_a_bundle_id_is_never_in_a_scope():
    assert allowed([("", 9), TERMINAL], granted=[""]) == frozenset({TERMINAL})


def test_every_process_of_an_allowed_app_is_in_the_scope_and_its_bundle_is_named_once():
    scope = allowed([TERMINAL, ("com.apple.Terminal", 101)])
    assert len(scope) == 2 and capture_scope.bundles(scope) == ["com.apple.Terminal"]


def test_an_app_the_user_forbade_is_not_in_a_scope(monkeypatch):
    monkeypatch.setattr(preference_files, "forbidden_apps", lambda root=None: frozenset({"com.example.editor"}))
    assert allowed([TERMINAL, EDITOR]) == frozenset({TERMINAL})


def test_a_policy_that_cannot_be_read_puts_no_app_in_a_scope(monkeypatch):
    names = capture_scope.may_be_seen()

    def unreadable(name):
        raise OSError("scripted: the policy is gone")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert capture_scope.allowed([TERMINAL, EDITOR], names) == frozenset()   # who is protected cannot be read
    with pytest.raises(ScopeUnsettled, match="cannot be read"):
        capture_scope.may_be_seen()                                         # nor who is named


def _scripted_extension(running, made, fail=None):
    """A capture extension whose stream starts nothing and records how it was made."""
    class NativeStream(Stream):
        def __init__(self, window_id, config):
            super().__init__(running, [])
            self.fail, self.window_id, self.made_with = fail, window_id, dict(vars(config))
            made.append(self)

        def start(self):
            return True

        def stop(self):
            self.log.append("stopped")

    return types.SimpleNamespace(StreamConfig=types.SimpleNamespace, CaptureStream=NativeStream)


def test_a_stream_is_made_with_its_scope_from_one_question_to_the_source():
    made = []
    config = types.SimpleNamespace(capture_scope=None)
    stream, scope = capture_scope.scoped_stream(_scripted_extension([EDITOR, TERMINAL, VAULT], made), 0, config)
    assert stream is made[0] and scope == frozenset({TERMINAL, EDITOR})
    assert stream.made_with["capture_scope"] is None           # it could not start as it was made...
    assert stream.config.capture_scope == ["com.apple.Terminal", "com.example.editor"]   # ...only as it was scoped
    assert stream.made_with["content_timeout_ms"] == capture_scope.setting("list_timeout_ms")
    assert stream.log == ["list"]                              # asked once: its filter is built from that answer


def test_a_capture_source_that_does_not_say_what_runs_gives_no_scope():
    made = []
    config = types.SimpleNamespace(capture_scope=None)
    extension = _scripted_extension([TERMINAL], made, fail="the capture source did not say what can be shared")
    with pytest.raises(ScopeUnsettled, match="did not say"):
        capture_scope.scoped_stream(extension, 0, config)
    assert config.capture_scope is None and made[0].config is None


def test_the_scopes_timeouts_are_the_policys_and_missing_they_stop_the_stream(monkeypatch):
    assert capture_scope.setting("list_timeout_ms") > 0 and capture_scope.setting("update_timeout_ms") > 0
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name: {"capture": {}} if name == "vision_loop" else real(name))
    with pytest.raises(RuntimeError, match="vision_loop.capture.scope.list_timeout_ms"):
        capture_scope.setting("list_timeout_ms")


# ------------------------------------------------------------------ kept true while the stream runs
async def test_a_scope_that_is_still_true_changes_nothing(monkeypatch):
    keeper, _source, _stream, log = keeper_for([TERMINAL, VAULT], monkeypatch)
    keeper.start()
    try:
        await until(lambda: "list" in log)
        said(desktop_watch.APP_TERMINATED)
        await until(lambda: log.count("list") >= 2)
    finally:
        await keeper.stop()
    assert all(entry == "list" for entry in log) and keeper.changes == 0


async def test_an_app_that_starts_is_judged_and_then_seen(monkeypatch):
    keeper, source, stream, log = keeper_for([TERMINAL], monkeypatch)
    keeper.start()
    try:
        await until(lambda: "list" in log)
        source.running.append(EDITOR)
        said(desktop_watch.APP_LAUNCHED)
        await until(stream.applied.is_set)
    finally:
        await keeper.stop()
    assert ("set_scope", ("com.apple.Terminal", "com.example.editor")) in log
    assert "quarantine" not in log and keeper.status()["applications"] == 2


class Clock:
    """The keeper's clock, moved by hand."""

    now = 1000.0

    def __call__(self):
        return self.now


def filters(log):
    return [entry for entry in log if isinstance(entry, tuple)]


@pytest.fixture
def slow(monkeypatch):
    """A long grouping time, so that nothing but the clock can end it."""
    declare(monkeypatch, allowed_apps=[*NAMED, OTHER[0]], filter_debounce_ms=40)
    return 0.040


async def asked_again(log):
    """Until the keeper has judged the scope once more, from its start to its end."""
    seen = log.count("list")
    await until(lambda: log.count("list") >= seen + 2)


async def test_apps_that_start_together_are_one_change_of_the_filter(slow, monkeypatch):
    keeper, source, stream, log = keeper_for([TERMINAL], monkeypatch)
    keeper._clock = clock = Clock()
    keeper.start()
    try:
        for app in (EDITOR, OTHER):
            source.running.append(app)
            said(desktop_watch.APP_LAUNCHED)
            await asked_again(log)
        assert filters(log) == [] and "quarantine" not in log
        clock.now += slow
        await until(stream.applied.is_set)
        await until(lambda: keeper.changes == 1)
    finally:
        await keeper.stop()
    assert filters(log) == [("set_scope", (TERMINAL[0], EDITOR[0], OTHER[0]))]


async def test_apps_that_keep_starting_do_not_put_the_change_off(slow, monkeypatch):
    keeper, source, stream, log = keeper_for([TERMINAL, EDITOR], monkeypatch)
    source.running[:] = [TERMINAL]
    keeper._clock = clock = Clock()
    keeper.start()
    try:
        await asked_again(log)
        clock.now += slow / 2
        source.running.append(OTHER)
        said(desktop_watch.APP_LAUNCHED)
        await asked_again(log)
        assert filters(log) == []
        clock.now += slow / 2                           # the first one's time is up, the second one's is not
        await until(stream.applied.is_set)
    finally:
        await keeper.stop()


async def test_what_must_be_hidden_never_waits_for_a_group(slow, monkeypatch):
    keeper, source, stream, log = keeper_for([TERMINAL, EDITOR], monkeypatch)
    keeper._clock = Clock()                             # it stands still: a wait would never end
    keeper.start()
    try:
        source.running.append(OTHER)
        said(desktop_watch.APP_LAUNCHED)
        await asked_again(log)
        assert filters(log) == []
        monkeypatch.setattr(preference_files, "forbidden_apps", lambda root=None: frozenset({EDITOR[0]}))
        said(desktop_watch.APP_TERMINATED)
        await until(stream.applied.is_set)
    finally:
        await keeper.stop()
    assert log.index("quarantine") < log.index(("set_scope", (TERMINAL[0], OTHER[0])))


async def test_the_next_group_waits_its_own_time(slow, monkeypatch):
    keeper, source, stream, log = keeper_for([TERMINAL], monkeypatch)
    keeper._clock = clock = Clock()
    keeper.start()
    try:
        source.running.append(EDITOR)
        said(desktop_watch.APP_LAUNCHED)
        await asked_again(log)
        clock.now += slow
        await until(lambda: keeper.changes == 1)
        source.running.append(OTHER)
        said(desktop_watch.APP_LAUNCHED)
        await asked_again(log)
        assert len(filters(log)) == 1
    finally:
        await keeper.stop()


async def test_a_protected_app_that_starts_changes_nothing(monkeypatch):
    keeper, source, _stream, log = keeper_for([TERMINAL], monkeypatch)
    keeper.start()
    try:
        await until(lambda: "list" in log)
        source.running.append(VAULT)
        said(desktop_watch.APP_LAUNCHED)
        await until(lambda: log.count("list") >= 2)
    finally:
        await keeper.stop()
    assert all(entry == "list" for entry in log)


async def test_an_app_started_again_under_a_new_pid_is_put_back_in_the_filter(monkeypatch):
    keeper, source, stream, log = keeper_for([TERMINAL, EDITOR], monkeypatch)
    keeper.start()
    try:
        await until(lambda: "list" in log)
        source.running[:] = [TERMINAL, ("com.example.editor", 201)]
        said(desktop_watch.APP_LAUNCHED)
        await until(stream.applied.is_set)
    finally:
        await keeper.stop()
    assert ("set_scope", ("com.apple.Terminal", "com.example.editor")) in log


async def test_an_app_that_becomes_off_limits_is_quarantined_before_anything_else(monkeypatch):
    keeper, _source, stream, log = keeper_for([TERMINAL, EDITOR], monkeypatch)
    keeper.start()
    try:
        await until(lambda: "list" in log)
        del log[:]
        monkeypatch.setattr(preference_files, "forbidden_apps", lambda root=None: frozenset({"com.example.editor"}))
        said(desktop_watch.APP_TERMINATED)
        await until(stream.applied.is_set)
    finally:
        await keeper.stop()
    assert log[:3] == ["quarantine", "list", ("set_scope", ("com.apple.Terminal",))]
    assert not keeper.status()["held"] and keeper.status()["bundles"] == ["com.apple.Terminal"]


async def test_an_app_taken_off_the_allow_list_is_quarantined_before_anything_else(monkeypatch):
    keeper, _source, stream, log = keeper_for([TERMINAL, EDITOR], monkeypatch)
    keeper.start()
    try:
        await until(lambda: "list" in log)
        del log[:]
        declare(monkeypatch, allowed_apps=["com.apple.Terminal"])
        said(desktop_watch.APP_TERMINATED)
        await until(stream.applied.is_set)
    finally:
        await keeper.stop()
    assert log[:3] == ["quarantine", "list", ("set_scope", ("com.apple.Terminal",))]
    assert keeper.status()["bundles"] == ["com.apple.Terminal"]


async def test_an_allow_list_that_stops_being_readable_shuts_the_gate_and_changes_no_filter(monkeypatch):
    keeper, _source, _stream, log = keeper_for([TERMINAL], monkeypatch)
    declare(monkeypatch, mode="everything")
    keeper.start()
    try:
        await until(lambda: keeper.status()["held"] and keeper.failure)
    finally:
        await keeper.stop()
    assert "quarantine" in log and not any(isinstance(entry, tuple) for entry in log)
    assert "vision_loop.capture.scope.mode" in keeper.failure


async def test_a_keeper_keeps_what_its_stream_was_granted_and_judges_a_new_app_by_the_same_names(monkeypatch):
    keeper, source, stream, log = keeper_for([TERMINAL, OTHER], monkeypatch, granted=["com.example.other"])
    assert keeper.status()["bundles"] == ["com.apple.Terminal", "com.example.other"]
    keeper.start()
    try:
        await until(lambda: "list" in log)
        source.running.append(("com.example.unnamed", 600))
        source.running.append(EDITOR)
        said(desktop_watch.APP_LAUNCHED)
        await until(stream.applied.is_set)
    finally:
        await keeper.stop()
    assert "quarantine" not in log
    assert keeper.status()["bundles"] == ["com.apple.Terminal", "com.example.editor", "com.example.other"]


async def test_a_change_the_source_refuses_keeps_the_gate_shut_and_is_tried_again(monkeypatch):
    keeper, source, stream, log = keeper_for([TERMINAL], monkeypatch)
    stream.refuse = 1
    keeper.start()
    try:
        await until(lambda: "list" in log)
        source.running.append(EDITOR)
        said(desktop_watch.APP_LAUNCHED)
        await until(lambda: keeper.changes == 1 and keeper.failure == "")
    finally:
        await keeper.stop()
    tries = [entry for entry in log if entry != "list"]
    assert tries == [("set_scope", ("com.apple.Terminal", "com.example.editor"))] * 2
    assert not keeper.status()["held"] and keeper.failure == "" and keeper.changes == 1


async def test_while_a_refused_change_stands_the_keeper_says_it_keeps_nothing(monkeypatch):
    keeper, source, stream, log = keeper_for([TERMINAL], monkeypatch)
    stream.refuse = 10 ** 6
    keeper.start()
    try:
        await until(lambda: "list" in log)
        source.running.append(EDITOR)
        said(desktop_watch.APP_LAUNCHED)
        await until(lambda: keeper.status()["held"] and keeper.failure)
    finally:
        await keeper.stop()
    assert "refused the new filter" in keeper.failure and keeper.changes == 0
    assert keeper.status()["applications"] == 1      # what it last made true, not what it wanted


async def test_a_policy_that_cannot_be_read_shuts_the_gate_and_changes_no_filter(monkeypatch):
    keeper, _source, _stream, log = keeper_for([TERMINAL], monkeypatch)

    def unreadable():
        raise ValueError("scripted: half written")
    monkeypatch.setattr(policy_file, "refresh", unreadable)
    keeper.start()
    try:
        await until(lambda: keeper.status()["held"] and keeper.failure)
    finally:
        await keeper.stop()
    assert "quarantine" in log and not any(isinstance(entry, tuple) for entry in log)
    assert "the policy cannot be read" in keeper.failure


async def test_a_source_that_does_not_say_what_runs_leaves_a_true_scope_open_and_is_tried_again(monkeypatch):
    keeper, source, _stream, log = keeper_for([TERMINAL], monkeypatch)
    source.fail = "the capture source did not say what can be shared within 2000 ms"
    keeper.start()
    try:
        await until(lambda: log.count("list") >= 2)  # the first failure is tried again at once
        assert "did not say" in keeper.failure and not keeper.status()["held"]
        source.fail = None
        said(desktop_watch.APP_LAUNCHED)
        await until(lambda: keeper.failure == "")
    finally:
        await keeper.stop()
    assert "quarantine" not in log


async def test_a_changed_authority_file_wakes_the_keeper(monkeypatch, tmp_path):
    from backend.core import file_watch
    if not file_watch.available():
        pytest.skip("this system does not say when files change")
    memory = tmp_path / "forbidden.md"
    memory.write_text("one")
    keeper, _source, _stream, log = keeper_for([TERMINAL], monkeypatch, files=[memory])
    keeper.start()
    try:
        await until(lambda: "list" in log and keeper.followed)
        seen = log.count("list")
        memory.write_text("two")
        await until(lambda: log.count("list") > seen)
    finally:
        await keeper.stop()
    assert not keeper.followed


async def test_a_stopped_keeper_is_told_nothing_more(monkeypatch):
    keeper, source, _stream, log = keeper_for([TERMINAL], monkeypatch)
    keeper.start()
    await until(lambda: "list" in log)
    await keeper.stop()
    seen = len(log)
    source.running.append(EDITOR)
    said(desktop_watch.APP_LAUNCHED)
    await asyncio.sleep(0)
    assert len(log) == seen and desktop_watch.get_desktop_watch().status()["subscribers"] == 0


# ------------------------------------------------------------------ the pipeline's stream
def test_the_pipelines_stream_is_given_its_scope_before_it_starts_and_its_keeper_with_it():
    from backend.vision.realtime.frame_pipeline import FramePipeline
    made = []
    pipeline = FramePipeline(use_sck=True, display_id=16)
    pipeline._extension = pipeline._engine = _scripted_extension([TERMINAL, VAULT, BANNERS, EDITOR], made)
    try:
        assert pipeline._start_sck_background_thread(15, 3) is True
        assert made[0].config.capture_scope == ["com.apple.Terminal", "com.example.editor"]
        assert isinstance(pipeline.scope_keeper, ScopeKeeper)
        assert pipeline.scope_keeper.status()["bundles"] == ["com.apple.Terminal", "com.example.editor"]
    finally:
        pipeline._sck_thread_stop.set()


def test_what_a_pipeline_was_granted_reaches_its_streams_scope_and_its_keeper():
    from backend.vision.realtime.frame_pipeline import FramePipeline
    made = []
    pipeline = FramePipeline(use_sck=True, display_id=16, granted_apps=["com.example.other"])
    pipeline._extension = pipeline._engine = _scripted_extension([TERMINAL, OTHER, VAULT], made)
    try:
        assert pipeline._start_sck_background_thread(15, 3) is True
        assert made[0].config.capture_scope == ["com.apple.Terminal", "com.example.other"]
        assert pipeline.scope_keeper._granted == frozenset({"com.example.other"})
    finally:
        pipeline._sck_thread_stop.set()


def test_a_pipeline_whose_scope_cannot_be_decided_makes_no_stream_and_says_why():
    from backend.vision.realtime.frame_pipeline import FramePipeline
    made = []
    pipeline = FramePipeline(use_sck=True, display_id=16)
    pipeline._extension = pipeline._engine = _scripted_extension([TERMINAL], made,
                                              fail="the capture source did not say what can be shared")
    assert pipeline._start_sck_background_thread(15, 3) is False
    assert "stopped" not in made[0].log and pipeline.scope_keeper is None and pipeline._native_stream is None
    assert "ScopeUnsettled: the capture source did not say what can be shared" in pipeline._start_error
