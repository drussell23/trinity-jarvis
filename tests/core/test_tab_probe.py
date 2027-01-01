"""The tab-switch probe's arithmetic and its promises; it never starts a browser here."""
import pytest

from scripts.benchmarks.sight import tab_probe as tp


def lag(*looks, wanted="/red", give_up_ms=100):
    now, said = [0.0], iter(looks)

    def sleep(seconds):
        now[0] += seconds
    return tp.lag_ms(wanted, lambda: next(said, (None, None)), poll_ms=10, give_up_ms=give_up_ms,
                     clock=lambda: now[0], sleep=sleep)


BLUE, RED = "http://h/blue", "http://h/red"


def test_the_lag_is_from_the_page_shown_to_its_address_said():
    assert lag((BLUE, "blue page"), (BLUE, "red page"), (BLUE, "red page"), (RED, "red page")) == pytest.approx(20)
    assert lag((RED, "blue page"), (RED, "red page")) == 0
    assert lag((None, None), (RED, "red page")) == 0
    assert lag((BLUE, "red page")) is None and lag((RED, "blue page")) is None
    late = [(BLUE, "red page")] * 10
    assert lag(*late, (RED, "red page"), give_up_ms=101) == pytest.approx(100)
    assert lag(*late, (RED, "red page"), give_up_ms=99) is None
    assert lag((BLUE, "red page"), (RED, "blue page"), (RED, "red page")) == pytest.approx(10)      # each once, the first time
    assert lag((RED, "blue page"), (RED, "blue page"), (RED, "red page")) == 0


def test_the_middle_and_the_slowest_keep_one_decimal():
    said = tp.verdict([1.26, 3.14, 2.71], 1.0)
    assert (said["median_ms"], said["slowest_ms"], said["settle_ms"]) == (2.7, 3.1, 4)


def test_the_wait_asked_for_is_the_slowest_with_its_margin():
    assert tp.verdict([10.0, 0.0, 41.0], 1.5) == {"changes": 3, "unanswered": 0, "median_ms": 10.0, "slowest_ms": 41.0,
                                                  "settle_ms": 62}
    assert tp.verdict([10.0, None], 1.5) == {"changes": 2, "unanswered": 1, "settle_ms": None}
    assert tp.verdict([], 1.5)["settle_ms"] is None


def test_an_accepted_reading_with_the_other_pages_text_is_mixed():
    def said(document, *text, after=None, ok=True):
        return {"ok": ok, "before": {"document": document}, "after": {"document": after or document},
                "pages": [{"address": document, "text": list(text)}]}
    assert tp.mixed(said(RED, "blue page")) and tp.mixed(said(RED, "red page", "blue page"))
    assert not tp.mixed(said(RED, "red page")) and not tp.mixed(said(RED, "blue page", after=BLUE))
    assert not tp.mixed(said(None, "blue page")) and not tp.mixed({"ok": False})


def test_it_takes_no_picture_moves_nothing_and_uses_no_profile_of_the_users():
    source = open(tp.__file__).read()
    for word in ("screencapture", "ScreenCaptureKit", "CGEvent", "AXManualAccessibility", "Application Support"):
        assert word not in source
    assert "--user-data-dir={profile}" in source and "TemporaryDirectory" in source
