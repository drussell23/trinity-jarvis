"""What desktop_open opens is brought in front, or the outcome says it is not.

Everything after an open acts on the foreground window; on Windows a program
started by a background process is not given it (the vision loop once typed
a search into the terminal that stayed in front).
"""
from __future__ import annotations

import asyncio

import pytest

from backend.core import desktop_open as d

TERMINAL, BROWSER, OTHER = 1, 2, 3


def _scripted(monkeypatch, frames, front=TERMINAL, bring_ok=True):
    """frames: successive _win_top_windows() results (first = before the open)."""
    seq = iter(frames)
    last = {}

    def top():
        nonlocal last
        last = next(seq, last)
        return last

    brought = []
    monkeypatch.setattr(d, "_IS_WINDOWS", True)
    monkeypatch.setattr(d, "_win_top_windows", top)
    monkeypatch.setattr(d, "_win_foreground", lambda: front)
    monkeypatch.setattr(d, "_win_bring_forward", lambda h: brought.append(h) or bring_ok)
    monkeypatch.setenv("JARVIS_OPEN_WINDOW_WAIT_S", "0.5")
    monkeypatch.setenv("JARVIS_OPEN_WINDOW_POLL_S", "0.01")
    return brought


async def _ok():
    return d.OpenOutcome(True, "url", "https://x", "https://x", "shell")


def test_the_handlers_retitled_window_is_brought_forward_even_if_it_was_in_front(monkeypatch):
    # The user typed the command into the browser: the browser IS the front
    # window and is the one the URL retitles. The terminal spins meanwhile.
    before = [(TERMINAL, "⠋ claude", "windowsterminal.exe"), (BROWSER, "JARVIS", "chrome.exe")]
    after = [(TERMINAL, "⠙ claude", "windowsterminal.exe"), (BROWSER, "dogs - Google", "chrome.exe")]
    brought = _scripted(monkeypatch, [before, after], front=BROWSER)
    out = asyncio.run(d._opened_in_front(_ok(), "chrome.exe"))
    assert brought == [BROWSER] and out.in_front is True and out.window == "dogs - Google"


def test_unknown_handler_never_picks_the_window_that_was_in_front(monkeypatch):
    before = [(TERMINAL, "⠋ claude", "windowsterminal.exe")]
    after = [(TERMINAL, "⠙ claude", "windowsterminal.exe"), (OTHER, "Untitled - Notepad", "notepad.exe")]
    brought = _scripted(monkeypatch, [before, after], front=TERMINAL)
    out = asyncio.run(d._opened_in_front(_ok()))
    assert brought == [OTHER] and out.window == "Untitled - Notepad"


def test_nothing_appearing_is_reported_not_assumed(monkeypatch):
    same = [(TERMINAL, "claude", "windowsterminal.exe")]
    brought = _scripted(monkeypatch, [same, same], front=TERMINAL)
    out = asyncio.run(d._opened_in_front(_ok(), "chrome.exe"))
    assert brought == [] and out.ok and out.in_front is False


def test_a_window_that_refuses_the_foreground_is_reported(monkeypatch):
    before = [(TERMINAL, "claude", "windowsterminal.exe")]
    after = before + [(BROWSER, "dogs", "chrome.exe")]
    _scripted(monkeypatch, [before, after], bring_ok=False)
    out = asyncio.run(d._opened_in_front(_ok(), "chrome.exe"))
    assert out.in_front is False and out.window == "dogs"


def test_failed_open_is_returned_untouched(monkeypatch):
    brought = _scripted(monkeypatch, [[], []])

    async def fail():
        return d.OpenOutcome(False, "app", "nope", error="not found")

    out = asyncio.run(d._opened_in_front(fail()))
    assert not out.ok and out.in_front is None and brought == []


@pytest.mark.parametrize("plat", [False])
def test_unobserved_platform_leaves_in_front_unknown(monkeypatch, plat):
    monkeypatch.setattr(d, "_IS_WINDOWS", plat)
    out = asyncio.run(d._opened_in_front(_ok()))
    assert out.in_front is None


def test_the_reported_window_is_the_loaded_page_not_the_first_flash(monkeypatch):
    """Chrome first shows "Untitled"; the eyes must start on the loaded page."""
    before = [(TERMINAL, "claude", "windowsterminal.exe"), (BROWSER, "JARVIS", "chrome.exe")]
    flash = [(TERMINAL, "claude", "windowsterminal.exe"), (BROWSER, "Untitled - Google Chrome", "chrome.exe")]
    loaded = [(TERMINAL, "claude", "windowsterminal.exe"),
              (BROWSER, "cat videos - YouTube - Google Chrome", "chrome.exe")]
    _scripted(monkeypatch, [before, flash, flash, loaded], front=BROWSER)
    monkeypatch.setenv("JARVIS_OPEN_WINDOW_WAIT_S", "2")
    monkeypatch.setenv("JARVIS_OPEN_TITLE_SETTLE_S", "0.05")
    out = asyncio.run(d._opened_in_front(_ok(), "chrome.exe"))
    assert out.in_front is True and out.window == "cat videos - YouTube - Google Chrome"


def test_a_title_that_is_still_the_address_is_not_loaded():
    url = "https://www.youtube.com/results?search_query=cat+videos"
    assert d._names_address("youtube.com/results?search_query=cat+videos - Google Chrome", url)
    assert not d._names_address("(178) cat videos - YouTube - Google Chrome", url)
    assert not d._names_address("Untitled - Notepad", "")


# ---------------------------------------------------------------- the opener's process (2026-11-13 10:27)
def test_an_opener_past_its_time_is_reaped_and_answered_never_raised():
    """The asyncio kill after a timeout raised ProcessLookupError when the child
    exited in that instant: WhatsApp opened, "Could not open WhatsApp"."""
    rc, out = asyncio.run(d._run(["sleep", "5"], 0.2))
    assert rc == 124 and "did not finish within" in out


def test_an_opener_that_finishes_gives_its_code_and_output():
    assert asyncio.run(d._run(["sh", "-c", "echo opened"], 5.0)) == (0, "opened\n")
    rc, out = asyncio.run(d._run(["sh", "-c", "echo no such app >&2; exit 1"], 5.0))
    assert rc == 1 and out == "no such app\n"


def test_a_hung_opener_never_trips_a_breaker_against_the_next_request():
    from backend.core import bounded_subprocess as bs
    bs.reset_for_tests()
    for _ in range(bs._breaker_trips() + 1):
        asyncio.run(d._run(["sleep", "5"], 0.05))
    assert not bs.breaker_open(["sleep"]) and "sleep" not in bs.breaker_state()["consecutive_failures"]


def test_a_mac_app_is_opened_or_brought_forward_by_one_open(monkeypatch):
    """`open -a` launches the app or activates it when running: no pgrep (it
    matched any command line naming the app), no AppleScript activate (it
    waits on an app still launching)."""
    # The app's bundle is not resolved here (tests/core/test_ghost_pr1_gaps.py
    # holds that): this is about the one open, whatever it opens.
    from backend.ghost_hands import installed_apps
    monkeypatch.setattr(installed_apps, "find", lambda name: None)
    ran = []

    async def run(argv, timeout):
        ran.append(argv)
        return 0, ""

    monkeypatch.setattr(d, "_run", run)
    outcome = asyncio.run(d._open_app_macos("WhatsApp"))
    assert outcome.ok and outcome.method == "open -a" and ran == [["open", "-a", "WhatsApp"]]


def test_an_opener_never_holds_the_terminal_a_read_of_stdin_ends_at_once():
    rc, out = asyncio.run(d._run(["sh", "-c", "read line; echo got:$?"], 5.0))
    assert rc == 0 and out.startswith("got:1")             # EOF, not a wait
