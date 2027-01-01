"""What is read about every window before a picture of the screen may leave."""
from __future__ import annotations

import asyncio
import sys

import pytest

from backend.core import policy_file, preference_files, secure_input
from backend.core.egress_verdict import CLEAN, sensitive, unknown
from backend.core.secure_input import SecureInput
from backend.vision import protected_domains, sending_rule, system_layers, window_facts
from backend.vision.sending_rule import App, Kind, Unreadable
from backend.vision.window_facts import Glance, Placed

LEVELS = {"desktop_icon": -100, "normal": 0, "floating": 3, "modal_panel": 8, "main_menu": 24, "status": 25}
EDITOR, BROWSER, POST, SERVER = 11, 12, 13, 14
APPS = {EDITOR: App("com.example.Editor", "com.example.Editor", None, Kind.OTHER),
        BROWSER: App("com.example.browser", "com.example.browser", None, Kind.BROWSER),
        POST: App("com.example.post", "com.example.post", None, Kind.MAIL),
        SERVER: App(None, "com.apple.WindowServer", "com.apple.WindowServer")}
FRAME = (1.0, 2.0, 30.0, 40.0)
FIELDS_CLEAN = {"state": "confirmed_clean", "reason": ""}


class FakeMac:
    def __init__(self):
        self.asked = []

    def apps(self, pids):
        self.asked.append(pids)
        return {pid: APPS[pid] for pid in pids}


class Worker:
    def __init__(self, answer=None):
        self.answer, self.asked = answer, []

    async def request(self, cmd):
        self.asked.append(cmd)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer if self.answer is not None else {
            "ok": True, "windows": [{"window_id": w["window_id"], "pages": [], "fields": FIELDS_CLEAN} for w in cmd["windows"]]}


@pytest.fixture
def known(monkeypatch, tmp_path):
    monkeypatch.setattr(protected_domains, "personal_file", lambda declared=None: tmp_path / "none.yaml")
    monkeypatch.setattr(preference_files, "forbidden_apps", lambda root=None: frozenset())
    monkeypatch.setattr(system_layers.declared, "__defaults__", (LEVELS.__getitem__,))
    return sending_rule.rule()


def answers(known, worker, *windows, mac=None):
    seen = Glance(tuple(Placed(n, pid, layer, FRAME) for n, pid, layer in windows), SecureInput(False))
    return asyncio.run(window_facts.verdicts(seen, known, mac=mac or FakeMac(), worker=worker))


def test_only_windows_their_level_and_app_leave_open_are_looked_into_all_in_one_asking(known):
    worker = Worker()
    got = answers(known, worker, (4, POST, 0), (6, EDITOR, 0), (7, SERVER, -101), (8, SERVER, 24), (9, EDITOR, 103), (5, BROWSER, 0))
    assert got == {4: sensitive("mail_app"), 6: CLEAN, 7: CLEAN, 8: sensitive("system_layer"),
                   9: unknown("unrecognized_layer"), 5: unknown("page_address_unread")}
    assert worker.asked == [{"cmd": "window_privacy", **window_facts.limits(), "windows": [
        {"pid": EDITOR, "window_id": 6, "browser": False}, {"pid": BROWSER, "window_id": 5, "browser": True}]}]


def test_with_nothing_left_open_the_worker_is_not_asked(known):
    worker = Worker()
    assert answers(known, worker, (7, SERVER, -101)) == {7: CLEAN} and worker.asked == []


def said(pages, fields=FIELDS_CLEAN, window_id=5):
    return {"ok": True, "windows": [{"window_id": window_id, "pages": pages, "fields": fields}]}


@pytest.mark.parametrize("answer, verdict", [
    (said(["https://example.com"]), CLEAN), (said(["https://chase.com"]), sensitive("protected_page")),
    (said(["https://example.com"], {"state": "confirmed_sensitive", "reason": "password_field"}), sensitive("password_field")),
    (said(["https://example.com"], {"state": "unknown", "reason": "page_kept_back"}), unknown("page_kept_back")),
    (said(["https://example.com"], None), unknown("fields_unread")), (said(["https://example.com"], False), unknown("fields_unread")),
    (said(["https://example.com"], window_id=6), unknown("window_unread")), (said(None), unknown("window_unread")),
    ({**said(["https://example.com"]), "ok": False}, unknown("window_unread")), ({"ok": True}, unknown("window_unread")),
    ("nonsense", unknown("window_unread")), (OSError("scripted"), unknown("window_unread"))])
def test_what_the_worker_says_of_a_browser_decides_it(answer, verdict, known):
    assert answers(known, Worker(answer), (5, BROWSER, 0)) == {5: verdict}


def test_titles_are_judged_app_by_app_from_the_policy(known):
    assert window_facts.words_verdicts(frozenset({EDITOR, BROWSER, POST}), mac=FakeMac()) == {
        EDITOR: CLEAN, BROWSER: unknown("page_address_unread"), POST: sensitive("mail_app")}


def test_the_apps_are_read_through_the_processs_one_reader(known, monkeypatch):
    made = []
    monkeypatch.setattr(window_facts, "Mac", lambda: made.append(FakeMac()) or made[-1])
    window_facts.this_mac.cache_clear()
    try:
        for _ in range(2):
            assert window_facts.words_verdicts(frozenset({EDITOR})) == {EDITOR: CLEAN}
    finally:
        window_facts.this_mac.cache_clear()
    assert len(made) == 1


def test_apps_that_cannot_be_read_are_no_picture(known):
    class Broken:
        def apps(self, pids):
            raise OSError("scripted")
    with pytest.raises(Unreadable):
        answers(known, Worker(), (5, BROWSER, 0), mac=Broken())


@pytest.mark.parametrize("given", [
    None, {}, {"max_elements": 0, "app_budget_s": 1, "side_by_side": 1}, {"max_elements": 5, "app_budget_s": float("inf"), "side_by_side": 1},
    {"max_elements": 5, "app_budget_s": 1}, {"max_elements": 5, "app_budget_s": -1, "side_by_side": 1},
    {"max_elements": 5, "app_budget_s": 1, "side_by_side": 0}])
def test_without_a_limit_no_window_is_looked_into(given, known, monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {"sending": {"window_read": given}})
    worker = Worker()
    with pytest.raises(Unreadable, match="window_read"):
        answers(known, worker, (6, EDITOR, 0))
    assert worker.asked == []


def test_the_worker_is_told_the_limits_by_the_names_it_reads(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {
        "sending": {"window_read": {"max_elements": 1, "app_budget_s": 0.5, "side_by_side": 1}}})
    assert window_facts.limits() == {"max_elements": 1, "app_budget_s": 0.5, "side_by_side": 1}


def raw(number, alpha=1.0, **more):
    return {"kCGWindowOwnerPID": 7, "kCGWindowNumber": number, "kCGWindowLayer": 3, "kCGWindowAlpha": alpha,
            "kCGWindowBounds": {"X": 1, "Y": 2, "Width": 30, "Height": 40}, **more}


@pytest.fixture
def screen(monkeypatch):
    Quartz = pytest.importorskip("Quartz")
    shown = []

    def listed(options, relative_to):
        assert options == Quartz.kCGWindowListOptionOnScreenOnly          # the desktop's own windows too
        return shown[0]
    monkeypatch.setattr(Quartz, "CGWindowListCopyWindowInfo", listed)
    monkeypatch.setattr(secure_input, "read", lambda: SecureInput(True, 7))
    return shown


def test_a_glance_tells_every_window_that_shows_front_to_back_and_who_holds_secure_entry(screen):
    screen.append([raw(5), raw(6, alpha=0.0), raw(7, alpha=0.01)])
    assert window_facts.Mac().glance() == Glance((Placed(5, 7, 3, FRAME), Placed(7, 7, 3, FRAME)), SecureInput(True, 7))


@pytest.mark.parametrize("shown", [None, [], [{"kCGWindowOwnerPID": 7}], [raw(5, alpha=0.0)]])
def test_a_screen_that_cannot_be_read_is_no_picture(shown, screen):
    screen.append(shown)
    with pytest.raises(Unreadable):
        window_facts.Mac().glance()


@pytest.mark.parametrize("name, web, mail, kind", [
    ("com.A.b", {"com.a.b"}, {"com.a.b"}, Kind.BROWSER), ("com.A.b", {"x"}, {"com.a.b"}, Kind.MAIL), ("com.a.b", {"x"}, {"y"}, Kind.OTHER),
    ("com.a.b", {}, {"y"}, Kind.UNKNOWN), ("com.a.b", {"com.a.b"}, {}, Kind.UNKNOWN), (None, {"x"}, {"y"}, Kind.UNKNOWN)])
def test_what_an_app_opens_says_what_it_is(name, web, mail, kind):
    assert window_facts.kind_of(name, frozenset(web), frozenset(mail)) is kind


class Code:
    """The Security framework, saying what it is told to."""
    kSecGuestAttributePid, kSecCodeInfoIdentifier = "pid", "identifier"

    def __init__(self, found=0, valid=0, told=0, name="com.example.Editor", apple=True, readable=0):
        self.found, self.valid, self.told, self.name, self.apple, self.readable = found, valid, told, name, apple, readable

    def SecRequirementCreateWithString(self, text, flags, out):
        assert flags == 0
        return self.readable, text

    def SecCodeCopyGuestWithAttributes(self, host, which, flags, out):
        assert flags == 0
        return self.found, which["pid"]

    def SecCodeCheckValidity(self, code, flags, need):
        assert flags == 0
        return self.valid or (0 if need is None or (need == "anchor apple" and self.apple) else -67050)

    def SecCodeCopySigningInformation(self, code, flags, out):
        assert flags == 0
        return self.told, {"identifier": self.name} if self.name else self.name


@pytest.mark.parametrize("code, name, by_apple", [
    (Code(), "com.example.Editor", "com.example.Editor"), (Code(apple=False), "com.example.Editor", None),
    (Code(readable=-1), "com.example.Editor", None), (Code(found=100001), None, None), (Code(valid=-67061), None, None),
    (Code(told=-1), None, None), (Code(name=None), None, None), (Code(name=""), None, None)])
def test_a_signature_names_the_app_only_when_it_holds(code, name, by_apple, monkeypatch):
    monkeypatch.setitem(sys.modules, "Security", code)
    assert window_facts.signed_as(7) == name and window_facts.signed_as(7, window_facts._APPLE) == by_apple


@pytest.fixture
def running(monkeypatch):
    AppKit = pytest.importorskip("AppKit")
    state = {"name": "com.example.Editor", "launched": 100.0, "signed": "com.example.Editor", "checks": 0, "web": {"w"}, "mail": {"m"}}

    class Running:
        def bundleIdentifier(self):
            return state["name"]

        def launchDate(self):
            return None if state["launched"] is None else type("D", (), {"timeIntervalSince1970": lambda s: state["launched"]})()

    def signed(pid, required=""):
        state["checks"] += not required
        return None if required else state["signed"]
    monkeypatch.setattr(AppKit, "NSRunningApplication", type("R", (), {
        "runningApplicationWithProcessIdentifier_": staticmethod(lambda pid: Running() if pid == 7 else None)}))
    monkeypatch.setattr(window_facts, "signed_as", signed)
    monkeypatch.setattr(window_facts.Mac, "_opens", lambda self, address: frozenset(state["web" if "https" in address else "mail"]))
    return state


def test_an_app_is_checked_once_a_launch(running):
    mac, both = window_facts.Mac(), frozenset({7, 8})
    first = mac.apps(both)
    assert first == {7: App("com.example.Editor", "com.example.Editor", None, Kind.OTHER), 8: App(None, "com.example.Editor", None)}
    assert mac.apps(frozenset({7})) == {7: first[7]}
    assert running["checks"] == 2
    running.update(launched=200.0, signed="com.example.other")           # the number was given to a new process
    assert mac.apps(frozenset({7}))[7].signed_as == "com.example.other"


def test_what_could_not_be_told_for_good_is_asked_again(running):
    mac = window_facts.Mac()
    for unanswered in ("web", "mail"):
        running[unanswered], was = set(), running[unanswered]
        assert mac.apps(frozenset({7}))[7].kind is Kind.UNKNOWN
        running[unanswered] = was
    running["web"] = {"com.example.editor"}
    assert mac.apps(frozenset({7}))[7].kind is Kind.BROWSER
    running["launched"] = None                                           # no launch time: never remembered
    before = running["checks"]
    mac.apps(frozenset({7})), mac.apps(frozenset({7}))
    assert running["checks"] == before + 2


def test_an_app_without_a_name_has_none(running):
    for unnamed in (None, ""):
        running["name"] = unnamed
        assert window_facts.Mac().apps(frozenset({7}))[7].bundle_id is None


@pytest.mark.parametrize("urls, names", [
    (["a", "b"], {"com.example.a", "com.example.b"}), (["a", "gone", "unnamed"], {"com.example.a"}), ([], set()), (None, set())])
def test_the_apps_that_open_an_address_are_named_as_macos_says(urls, names, monkeypatch):
    AppKit = pytest.importorskip("AppKit")
    asked = []

    class Workspace:
        def URLsForApplicationsToOpenURL_(self, url):
            asked.append(url)
            return urls

    def bundle(url):
        name = None if url == "unnamed" else f"com.Example.{url}"
        return None if url == "gone" else type("B", (), {"bundleIdentifier": lambda self: name})()
    monkeypatch.setattr(AppKit, "NSWorkspace", type("W", (), {"sharedWorkspace": staticmethod(Workspace)}))
    monkeypatch.setattr(AppKit, "NSURL", type("U", (), {"URLWithString_": staticmethod(lambda text: text)}))
    monkeypatch.setattr(AppKit, "NSBundle", type("N", (), {"bundleWithURL_": staticmethod(bundle)}))
    assert window_facts.Mac()._opens("an address") == names and asked == ["an address"]
