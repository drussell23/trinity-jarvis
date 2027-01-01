"""page_words + page_reader: the words of the permitted page, sealed -- or why they stay home."""
import asyncio
import copy
from types import SimpleNamespace

import pytest

from backend.core import page_words as pw, screen_text, site_origin, site_permission as sp
from backend.core.egress_verdict import CLEAN, sensitive, to_wire, unknown
from backend.core.secure_input import SecureInput
from backend.ghost_hands import cgevent_worker, page_reader
from backend.vision import sending_rule, system_layers, window_facts
from tests.core.test_site_permission import PAGE, given
from tests.core.test_window_privacy import PASSWORD, Ax, el, page
from tests.vision.test_sending_rule import LEVELS

CHROME = sending_rule.App("com.google.chrome", "com.google.chrome", None, sending_rule.Kind.BROWSER)
OFF = SecureInput(enabled=False, screen_locked=False)
LIMITS = {"max_elements": 100, "budget_s": 2.0, "settle_ms": 250, "max_chars": 1000}


@pytest.fixture(autouse=True)
def _the_window_levels_of_any_machine(monkeypatch):
    """macOS names its window levels through Quartz, which a test machine may not have."""
    monkeypatch.setattr(system_layers.declared, "__defaults__", (LEVELS.__getitem__,))


def text(words):
    return el("AXStaticText", AXValue=words)


def window(*children, address=PAGE, title="Flights"):
    return el("AXWindow", text("My Bank - Accounts"), page(address, *children), AXDocument=address, AXTitle=title)


def reading(shown, *, secure=lambda: OFF, during=None, **over):
    """One reading of *shown*; *during* happens in the wait after it was read."""
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds
        if during is not None:
            during()

    def ask(element, name):
        return True, element.get(name)
    said = page_reader.read(shown, 40, ask, secure, **{**LIMITS, **over}, clock=lambda: now[0], sleep=sleep)
    return {"ok": True, **said}


# ------------------------------------------------------------------ the reader
def test_the_text_is_given_page_by_page_in_the_order_it_is_read():
    deep = el("AXGroup", el("AXGroup", text("one")), text("two"))
    ad = page("https://ads.example.net/x", text("BUY"))
    said = reading(window(deep, ad, text(" three "), text(""), el("AXTextField", AXValue="typed by the user")))
    assert said["pages"] == [{"address": PAGE, "text": ["one", "two", "three"]},
                             {"address": "https://ads.example.net/x", "text": ["BUY"]}]
    assert said["fields"] == to_wire(CLEAN) and said["elapsed_ms"] == 250
    assert "Bank" not in str(said) and "typed" not in str(said) and "Flights" not in str(said)


def test_the_text_is_cut_at_its_bound():
    assert reading(window(text("abc"), text("def"), text("ghi")), max_chars=5)["pages"][0]["text"] == ["abc", "de"]
    assert reading(window(text("abc"), text("def")), max_chars=3)["pages"][0]["text"] == ["abc"]


def test_the_second_mark_is_taken_after_the_wait():
    shown = window(text("a"))
    said = reading(shown, during=lambda: shown.update(AXDocument="https://evil.io/"))
    assert (said["before"]["document"], said["after"]["document"]) == (PAGE, "https://evil.io/")


def test_a_page_the_browser_does_not_name_has_no_mark():
    assert reading(el("AXWindow"))["before"] == {"window_id": 40, "document": None, "title": None,
                                                 "secure_input": False, "locked": False}


def test_the_window_read_is_the_one_named_or_the_one_worked_in(monkeypatch):
    from backend.core import secure_input
    from backend.ghost_hands import ax_windows, window_privacy
    asked, shown = [], window(text("a"))
    monkeypatch.setattr(ax_windows, "window_by_id", lambda pid, one, strict: asked.append((pid, one, strict)) or shown)
    monkeypatch.setattr(ax_windows, "describe_window", lambda pid, w: {"window_id": 41})
    monkeypatch.setattr(window_privacy, "asker", lambda: lambda element, name: (True, element.get(name)))
    monkeypatch.setattr(secure_input, "read", lambda: OFF)
    limits = {**LIMITS, "settle_ms": 0}
    said = page_reader.of(7, limits)
    assert said["ok"] is True and said["before"]["window_id"] == 41
    page_reader.of(7, limits, 40)
    assert asked == [(7, None, False), (7, 40, True)]
    shown = None
    assert page_reader.of(7, limits, 40)["ok"] is False


def test_the_worker_reads_a_page_and_sets_nothing(monkeypatch):
    monkeypatch.setattr(cgevent_worker, "_ax", Ax)
    monkeypatch.setattr(cgevent_worker, "_bound_ax_calls", lambda: None)
    read = cgevent_worker._WINDOW_READS["page_read"]
    monkeypatch.setattr(page_reader, "of", lambda *a: {"ok": True, "asked": a})
    assert read({"pid": "7", "limits": {"x": 1}, "window_id": 40})["asked"] == (7, {"x": 1}, 40)

    def fails(*_):
        raise RuntimeError("My Bank")
    monkeypatch.setattr(page_reader, "of", fails)
    assert read({"pid": 7, "limits": {}}) == {"ok": False, "error": "the page could not be read: RuntimeError"}
    monkeypatch.setattr(Ax, "trusted", False)
    assert "permission" in read({"pid": 7, "limits": {}})["error"]
    assert "SetAttribute" not in open(page_reader.__file__).read()


# ------------------------------------------------------------------ the judgement
def judged(said, *, app=CHROME, held=True, limit=3000):
    rule = sending_rule.rule()
    if not held:
        return pw.judged(said, 7, app, rule, limit)
    with sp.holding(given()):
        return pw.judged(said, 7, app, rule, limit)


def words(sealed):
    return screen_text._opened(sealed)


def test_the_words_of_the_permitted_page_are_let_through_sealed():
    said, sealed = judged(reading(window(text("Paris 90"), text("Rome 80"))))
    assert said == CLEAN and words(sealed) == "Paris 90\nRome 80"
    assert sealed.trust is screen_text.Trust.UNTRUSTED_SCREEN and sealed.egress is screen_text.Egress.MAY_SEND


def test_a_frame_of_another_site_is_left_out():
    frames = [page("https://pay.example.net/", text("card")), page(None, text("unnamed")),
              page("https://example.com/login", text("sign in")), page("https://example.com/more", text("more"))]
    assert words(judged(reading(window(text("a"), *frames)))[1]) == "a\nmore"


def test_a_frame_the_protected_list_names_is_left_out_of_a_permitted_site():
    from backend.vision import protected_domains
    named = protected_domains.Site("example.com", "/diary", "personal")
    base = sending_rule.rule()
    rule = sending_rule.Rule(base.private_apps, base.pages + protected_domains.Rules((named,)), base.layers)
    said = reading(window(text("a"), page("https://example.com/diary/1", text("secret"))))
    with sp.holding(given()):
        assert words(pw.judged(said, 7, CHROME, rule, 3000)[1]) == "a"


def test_a_password_field_anywhere_keeps_the_whole_page_home():
    for shown in (window(text("a"), PASSWORD), window(text("a"), page("https://pay.example.net/", PASSWORD))):
        assert judged(reading(shown)) == (sensitive("password_field"), None)


@pytest.mark.parametrize("change", [{"AXDocument": "https://evil.io/"}, {"AXTitle": "Other"}, {"AXDocument": None}])
def test_a_page_that_changed_while_it_was_read_stays_home(change):
    shown = window(text("a"))
    assert judged(reading(shown, during=lambda: shown.update(change))) == (unknown("page_changed"), None)


@pytest.mark.parametrize("missing", ["window_id", "document", "title"])
def test_a_page_not_known_before_stays_home(missing):
    said = reading(window(text("a")))
    said["before"][missing] = said["after"][missing] = None
    assert judged(said) == (unknown("page_changed"), None)
    assert judged({**said, "before": None, "after": None}) == (unknown("page_changed"), None)


@pytest.mark.parametrize("now, why", [(SecureInput(enabled=True, screen_locked=False), "secure_input"),
                                      (SecureInput(enabled=None, screen_locked=False), "secure_input"),
                                      (SecureInput(enabled=False), "screen_locked"),
                                      (SecureInput(enabled=False, screen_locked=True), "screen_locked")])
def test_secret_typing_and_a_locked_screen_keep_it_home(now, why):
    assert judged(reading(window(text("a")), secure=lambda: now)) == (unknown(why), None)


@pytest.mark.parametrize("took", [250.1, None, "1", -1])
def test_a_reading_that_took_too_long_stays_home(took):
    said = reading(window(text("a")))
    assert judged(said, limit=250)[0] == judged({**said, "elapsed_ms": 0})[0] == CLEAN
    assert judged({**said, "elapsed_ms": took}, limit=250) == (unknown("read_took_too_long"), None)


def test_another_site_a_private_page_and_a_protected_one_stay_home():
    assert judged(reading(window(text("a"), address="https://evil.io/")))[0] == unknown("another_site")
    assert judged(reading(window(text("a"), address="https://example.com/account/payment")))[0] == sensitive("private_page")
    assert judged(reading(window(text("a"), address="https://example.com/login")))[0] == sensitive("protected_page")


def test_the_page_and_the_address_the_window_shows_must_both_be_the_site():
    said = reading(window(text("a")))
    for at in ("before", "after"):
        said[at]["document"] = "https://evil.io/"
    assert judged(said)[0] == unknown("another_site")
    said = reading(window(text("a")))
    said["pages"][0]["address"] = "https://evil.io/"
    assert judged(said)[0] == unknown("another_site")


def test_what_cannot_be_read_stays_home():
    said = reading(window(text("a")))
    assert judged({"ok": False}) == (unknown("page_unread"), None)
    assert judged({**said, "fields": None}) == (unknown("fields_unread"), None)
    assert judged(reading(window(text("a")), max_elements=2))[0] == unknown("read_cut_short")
    assert judged(reading(window()))[0] == unknown("page_has_no_words")
    assert judged({**said, "pages": []})[0] == unknown("page_not_known_clear")


def test_another_window_and_no_permission_read_nothing():
    said, other = reading(window(text("a"))), reading(window(text("a")))
    for at in ("before", "after"):
        other[at]["window_id"] = 41
    with sp.holding(given()):
        assert judged(said, held=False)[0] == CLEAN and judged(other, held=False) == (unknown("another_window"), None)
    assert judged(said, held=False) == (unknown("no_site_permission"), None)


# ------------------------------------------------------------------ one read, whole
class Worker:
    def __init__(self, said):
        self.said, self.asked = said, []

    async def request(self, cmd):
        self.asked.append(cmd)
        if isinstance(self.said, Exception):
            raise self.said
        return copy.deepcopy(self.said)


@pytest.fixture
def mac(monkeypatch):
    apps = {7: CHROME, 8: sending_rule.App("com.x.editor", "com.x.editor", None, sending_rule.Kind.OTHER),
            10: sending_rule.App("com.apple.mail", "com.apple.mail", None, sending_rule.Kind.MAIL),
            9: sending_rule.App("com.google.chrome", None, None, sending_rule.Kind.BROWSER)}
    monkeypatch.setattr(window_facts, "this_mac", lambda: SimpleNamespace(apps=lambda pids: {p: apps[p] for p in pids}))


def test_nothing_is_read_without_a_permission(mac):
    worker = Worker(reading(window(text("a"))))
    assert asyncio.run(pw.read(7, worker=worker)) == (unknown("no_site_permission"), None) and worker.asked == []


def test_the_page_is_read_with_the_policys_limits(mac):
    worker = Worker(reading(window(text("a"))))
    with sp.holding(given()):
        said, sealed = asyncio.run(pw.read(7, window_id=40, worker=worker))
    assert said == CLEAN and words(sealed) == "a"
    assert worker.asked == [{"cmd": "page_read", "pid": 7, "window_id": 40,
                             "limits": dict(site_origin.declared()["page_read"])}]


def test_only_a_confirmed_browser_is_read(mac):
    worker = Worker(reading(window(text("a"))))
    with sp.holding(given()):
        assert asyncio.run(pw.read(8, worker=worker))[0] == unknown("not_a_browser")
        assert asyncio.run(pw.read(9, worker=worker))[0] == unknown("app_unverified")
        assert asyncio.run(pw.read(10, worker=worker))[0].state is sensitive("x").state
    assert worker.asked == []


def test_a_fault_is_said_and_never_its_text(mac, caplog):
    with sp.holding(given()):
        said = asyncio.run(pw.read(7, worker=Worker(RuntimeError("My Bank"))))
    assert said == (unknown("page_unread"), None) and "RuntimeError" in caplog.text and "Bank" not in caplog.text


def test_the_helper_is_asked_where_none_is_given(mac, monkeypatch):
    from backend.ghost_hands import silent_actuator
    worker = Worker(reading(window(text("a"))))
    monkeypatch.setattr(silent_actuator.SilentActuator, "get_instance", classmethod(lambda cls: worker))
    with sp.holding(given()):
        assert asyncio.run(pw.read(7))[0] == CLEAN
