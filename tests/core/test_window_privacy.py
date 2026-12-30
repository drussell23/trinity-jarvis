"""What a window is read for before a picture of it may leave: its pages, a password field, no more."""
from __future__ import annotations

import pytest

from backend.core.egress_verdict import CLEAN, sensitive, unknown
from backend.ghost_hands import window_privacy


class Url:
    def __init__(self, text):
        self.text = text

    def absoluteString(self):
        return self.text


def el(role="AXGroup", *children, **said):
    return {"AXRole": role, "AXChildren": list(children) or None, **said}


def page(address, *children):
    return el("AXWebArea", *children, AXURL=Url(address) if address else None)


def read(window, *, silent=(), asked=None, **limits):
    def ask(element, name):
        if asked is not None:
            asked.add(name)
        return (False, None) if (id(element), name) in silent else (True, element.get(name))
    given = {"holds_back": False, "max_elements": 100, "ends": 60.0, "clock": lambda: 0.0, **limits}
    return window_privacy.read(window, ask, **given)


PASSWORD = el("AXTextField", AXSubrole="AXSecureTextField")


def test_a_window_read_whole_with_no_password_field_says_so():
    assert read(el("AXWindow", el(), el("AXTextField"))) == {"pages": [], "fields": CLEAN}


def test_a_password_field_is_found_however_deep():
    assert read(el("AXWindow", el(), el("AXGroup", page("https://a.example", el("AXGroup", PASSWORD)))))["fields"] == sensitive("password_field")


def test_every_page_is_named_and_one_without_an_address_is_said():
    window = el("AXWindow", page("https://a.example/x", page("https://b.example")), page(None))
    assert read(window) == {"pages": ["https://a.example/x", None, "https://b.example"], "fields": CLEAN}


def test_an_address_that_cannot_be_read_is_no_address():
    assert read(el("AXWindow", el("AXWebArea", AXURL="not a url object")))["pages"] == [None]


def test_an_app_that_holds_its_pages_back_is_not_known_to_be_clear():
    assert read(el("AXWindow", el()), holds_back=True)["fields"] == unknown("page_kept_back")
    assert read(el("AXWindow", page("https://a.example")), holds_back=True)["fields"] == CLEAN


@pytest.mark.parametrize("name", ["AXRole", "AXSubrole", "AXVisibleRows", "AXChildren"])
def test_an_element_that_does_not_answer_leaves_it_unknown(name):
    inner = el()
    assert read(el("AXWindow", inner), silent={(id(inner), name)})["fields"] == unknown("element_silent")


def test_what_was_not_read_stays_unknown_when_the_rest_reads_well():
    silent = el()
    assert read(el("AXWindow", silent, el(), el()), silent={(id(silent), "AXChildren")})["fields"] == unknown("element_silent")


def test_an_app_that_holds_its_pages_back_and_does_not_answer_is_said_as_not_answering():
    assert read(el("AXWindow", el(None)), holds_back=True)["fields"] == unknown("element_silent")


def test_an_element_without_a_kind_leaves_it_unknown():
    assert read(el("AXWindow", el(None)))["fields"] == unknown("element_silent")


def test_a_password_field_found_beside_a_silent_element_is_still_found():
    inner = el()
    assert read(el("AXWindow", inner, PASSWORD), silent={(id(inner), "AXRole")}) == {
        "pages": [], "fields": sensitive("password_field")}


def test_a_reading_cut_short_is_not_known():
    window = el("AXWindow", el(), el())
    assert read(window, max_elements=3)["fields"] == CLEAN
    assert read(window, max_elements=2)["fields"] == unknown("read_cut_short")
    ticks = iter(range(100))
    assert read(window, ends=2.0, clock=lambda: float(next(ticks)))["fields"] == unknown("read_cut_short")


def test_a_long_list_is_read_by_the_rows_that_show():
    table = el("AXTable", *[el("AXRow") for _ in range(500)], AXVisibleRows=[el("AXRow", PASSWORD)])
    assert read(el("AXWindow", table), max_elements=20)["fields"] == sensitive("password_field")
    empty = el("AXTable", *[el("AXRow") for _ in range(500)], AXVisibleRows=[])
    assert read(el("AXWindow", empty), max_elements=20)["fields"] == CLEAN


def test_no_title_label_or_text_is_ever_asked_for():
    asked = set()
    read(el("AXWindow", page("https://a.example", el("AXTextField"))), asked=asked)
    assert asked == {"AXRole", "AXSubrole", "AXURL", "AXVisibleRows", "AXChildren"}


def test_nothing_is_set_on_any_app():
    from pathlib import Path
    assert "SetAttributeValue" not in Path(window_privacy.__file__).read_text()


class Ax:
    trusted = True

    def AXIsProcessTrusted(self):
        return self.trusted


COMMAND = {"cmd": "window_privacy", "windows": [{"pid": 7, "window_id": 9, "browser": False}], "max_elements": 50,
           "app_budget_s": 0.5, "side_by_side": 2}


@pytest.fixture
def worker(monkeypatch):
    from backend.ghost_hands import cgevent_worker
    monkeypatch.setattr(cgevent_worker, "_ax", Ax)
    monkeypatch.setattr(cgevent_worker, "_bound_ax_calls", lambda: None)
    return cgevent_worker


def test_the_worker_answers_for_the_windows_it_was_asked_about(worker, monkeypatch):
    asked = []
    monkeypatch.setattr(window_privacy, "of", lambda wanted, **limits: asked.append((wanted, limits)) or ["said"])
    assert worker._do_window_privacy(COMMAND) == {"ok": True, "windows": ["said"]}
    assert asked == [(COMMAND["windows"], {"max_elements": 50, "app_budget_s": 0.5, "side_by_side": 2})]


def test_windows_the_worker_cannot_read_are_said_and_not_described(worker, monkeypatch):
    def of(*_, **__):
        raise RuntimeError("My Bank - Accounts")
    monkeypatch.setattr(window_privacy, "of", of)
    said = worker._do_window_privacy(COMMAND)
    assert said["ok"] is False and "Bank" not in str(said)
    assert worker._do_window_privacy({"cmd": "window_privacy"})["ok"] is False
    monkeypatch.setattr(Ax, "trusted", False)
    refused = worker._do_window_privacy(COMMAND)
    assert refused["ok"] is False and "permission" in refused["error"]


def test_an_app_that_never_answers_is_given_up_on_before_any_window_is_read(worker, monkeypatch):
    order = []
    monkeypatch.setattr(worker, "_bound_ax_calls", lambda: order.append("bounded"))
    monkeypatch.setattr(window_privacy, "of", lambda *_a, **_k: order.append("read") or [])
    worker._do_window_privacy(COMMAND)
    assert order == ["bounded", "read"]


class Desk:
    """The apps' windows, as Accessibility would give them: ``{(pid, window_id): window}``."""

    def __init__(self, monkeypatch, windows, settable=(-25205, False), broken=()):
        AS = pytest.importorskip("ApplicationServices")
        from backend.ghost_hands import ax_windows
        self.threads = {}

        def window_by_id(pid, window_id, strict):
            import threading
            self.threads.setdefault(pid, set()).add(threading.get_ident())
            if pid in broken:
                raise OSError("scripted")
            return windows.get((pid, window_id)) if strict else "another window"
        monkeypatch.setattr(ax_windows, "window_by_id", window_by_id)
        monkeypatch.setattr(AS, "AXUIElementCreateApplication", lambda pid: pid)
        monkeypatch.setattr(AS, "AXUIElementIsAttributeSettable", lambda element, name, _: settable if name == "AXManualAccessibility" else (0, False))
        monkeypatch.setattr(window_privacy, "_asker", lambda: lambda element, name: (True, element.get(name)))

    def said(self, *wanted, budget=5.0, side_by_side=4):
        got = window_privacy.of([{"pid": p, "window_id": w, "browser": b} for p, w, b in wanted],
                                max_elements=50, app_budget_s=budget, side_by_side=side_by_side)
        return {one["window_id"]: (one["fields"]["state"], one["fields"]["reason"], one["pages"]) for one in got}


OK = ("confirmed_clean", "", [])


@pytest.mark.parametrize("settable, browser, said", [
    ((-25205, False), False, OK), ((0, False), False, OK), ((0, True), False, ("unknown", "page_kept_back", [])),
    ((-25204, False), False, ("unknown", "page_kept_back", [])), ((-25205, False), True, ("unknown", "page_kept_back", [])),
    ((-25205, False), None, ("unknown", "page_kept_back", []))])
def test_an_app_that_may_keep_a_page_back_has_not_said_there_is_no_password_field(settable, browser, said, monkeypatch):
    """Chrome shows no page and lets nothing be set (live, 2026-12-29): it was read as having no password field."""
    assert Desk(monkeypatch, {(7, 9): el("AXWindow")}, settable).said((7, 9, browser)) == {9: said}


def test_a_window_the_app_does_not_list_is_said_and_its_others_are_still_read(monkeypatch):
    """Terminal in full screen (live, 2026-12-29): its toolbar's window has no accessibility window."""
    said = Desk(monkeypatch, {(7, 9): el("AXWindow")}).said((7, 8, False), (7, 9, False))
    assert said == {8: ("unknown", "no_accessibility_window", []), 9: OK}


def test_an_app_that_fails_costs_only_its_own_windows(monkeypatch):
    desk = Desk(monkeypatch, {(7, 9): el("AXWindow")}, broken=(5,))
    failed = ("unknown", "app_unreadable", [])
    assert desk.said((5, 1, False), (7, 9, False), (5, 2, False)) == {1: failed, 2: failed, 9: OK}


def test_apps_are_read_side_by_side_and_one_apps_windows_in_turn(monkeypatch):
    import threading
    met = threading.Barrier(2, timeout=5)                    # both apps are in it at once, or it breaks
    desk = Desk(monkeypatch, {(p, w): el("AXWindow") for p in (1, 2) for w in (10 * p, 10 * p + 1)})
    monkeypatch.setattr(window_privacy, "read", lambda window, ask, **_: (met.wait(), {"pages": [], "fields": CLEAN})[1])
    said = desk.said((1, 10, False), (2, 20, False), (1, 11, False), (2, 21, False))
    assert list(said.values()) == [OK] * 4 and all(len(ids) == 1 for ids in desk.threads.values())


def test_an_app_past_its_time_leaves_the_rest_of_its_windows_unknown(monkeypatch):
    desk = Desk(monkeypatch, {(7, 9): el("AXWindow")})
    assert desk.said((7, 9, False), budget=0.0) == {9: ("unknown", "read_cut_short", [])}
    assert window_privacy.of([], max_elements=5, app_budget_s=1.0, side_by_side=2) == []


@pytest.mark.parametrize("err, said", [
    (0, (True, "x")), (-25205, (True, None)), (-25212, (True, None)),       # no such attribute, no value: answers
    (-25204, (False, None)), (-25211, (False, None)), (-25202, (False, None))])   # no reply, not allowed, gone
def test_only_a_real_answer_counts_as_one(err, said, monkeypatch):
    AS = pytest.importorskip("ApplicationServices")
    monkeypatch.setattr(AS, "AXUIElementCopyAttributeValue", lambda element, name, _: (err, "x"))
    assert window_privacy._asker()("element", "AXRole") == said


def test_the_worker_runs_it_by_its_command():
    from backend.ghost_hands import cgevent_worker
    assert cgevent_worker._WINDOW_READS["window_privacy"] is cgevent_worker._do_window_privacy
    assert cgevent_worker._WINDOW_READS["window_layout"] is cgevent_worker._do_window_layout
