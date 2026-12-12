"""The supervisor's terminal has one writer, one line format, and shows a conversation live.

What `python unified_supervisor.py` printed (2026-11-14, found by replaying a
boot through the real pipeline -- scripts/dev/terminal_rehearsal.py):

* log lines written UNDER the live status region, so copies of the region
  piled up in the scrollback and the boot checklist was overwritten (the
  region's handler hunt could not see a handler behind the log queue);
* the kernel's lines in one format and every module's in another;
* a 17-row logo, a tree of the kernel's source layout and a 30-row
  completion panel around the view;
* nothing while a turn was being heard, worked on or spoken.

The routing itself is tested in tests/core/test_elite_dashboard.py; the line
format in tests/core/test_console_view.py.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import console_view as cv
from backend.core import voice_activity as va

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fresh() -> None:
    va.reset()
    yield
    va.reset()


def _narrated(caplog: pytest.LogCaptureFixture) -> List[tuple]:
    return [(r.getMessage(), r.console_tone) for r in caplog.records if r.name == cv.NARRATIVE_LOGGER]


# -- what the voice surface is doing ---------------------------------------------------

def test_voice_activity_holds_the_state_its_words_and_its_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    assert va.current().state == va.IDLE
    va.note(va.HEARING)
    began = va.current().since
    va.note(va.HEARING, "jarvis open")
    va.note(va.HEARING, "jarvis open whatsapp")
    now = va.current()
    assert (now.state, now.text, now.since) == (va.HEARING, "jarvis open whatsapp", began)   # same state: same clock
    va.note(va.HEARING)                                           # a confirmation keeps the words
    assert va.current().text == "jarvis open whatsapp"
    va.note(va.THINKING, "open whatsapp")
    assert va.current().state == va.THINKING and va.current().since >= began
    va.note(va.SPEAKING)
    assert va.current().text == ""                                # another state: its own words
    va.note("levitating")                                         # not a state: idle
    assert va.current().state == va.IDLE


def test_a_state_nothing_confirms_goes_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    """A daemon that died mid-utterance must not leave "Listening" on screen."""
    monkeypatch.setenv("JARVIS_VOICE_ACTIVITY_STALE_S", "0.05")
    va.note(va.HEARING, "hello")
    assert va.current().state == va.HEARING
    time.sleep(0.08)
    assert va.current().state == va.IDLE
    monkeypatch.setenv("JARVIS_VOICE_ACTIVITY_STALE_S", "not a number")
    assert va.stale_after_s() == 30.0


def test_the_voice_loop_says_what_it_hears_and_what_it_ignores(monkeypatch: pytest.MonkeyPatch,
                                                               caplog: pytest.LogCaptureFixture) -> None:
    from backend.audio import mac_voice_loop as mvl
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "true")

    class Proc:
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            return {"response": "", "spoken": True}

    async def speak(_key: str, _text: str) -> bool:
        return True

    async def go() -> None:
        loop = mvl.VoiceLoop(speak=speak, processor=Proc())
        await loop.handle("speech_start", {"utterance_id": "u1"})
        assert va.current().state == va.HEARING
        await loop.handle("transcript_partial", {"utterance_id": "u1", "text": "remind me to call"})
        assert va.current().text == "remind me to call"
        with caplog.at_level(logging.INFO):
            await loop.handle("turn_end", {"utterance_id": "u1", "text": "remind me to call the dentist"})
            for _ in range(200):
                if _narrated(caplog):
                    break
                await asyncio.sleep(0.01)
        # By its shape, never its words: it was not said to JARVIS (mac_voice_loop.unaddressed_shape).
        assert _narrated(caplog) == [("heard, not for JARVIS (6 words)", "heard")]
        assert "dentist" not in caplog.text
        assert va.current().state == va.IDLE
        await loop.handle("speech_started", {"request_id": "r1"})
        assert va.current().state == va.SPEAKING
        await loop.handle("speech_finished", {"request_id": "r1"})
        assert va.current().state == va.IDLE
        await loop.handle("speech_start", {"utterance_id": "u2"})
        await loop.handle("link_down", {})                       # the daemon is gone: nobody is being heard
        assert va.current().state == va.IDLE

    asyncio.run(go())


# -- the status region ------------------------------------------------------------------

def _region_text() -> str:
    from rich.console import Console
    from backend.core.supervisor import elite_dashboard as ed
    import io
    out = io.StringIO()
    Console(file=out, width=100, color_system=None).print(ed._build_status_region(ed.DashboardState()))
    return out.getvalue()


def test_the_region_shows_the_turn_as_it_happens() -> None:
    assert "Listening" not in _region_text()
    va.note(va.HEARING, "jarvis open whatsapp")
    assert re.search(r"🎙 Listening\s+“jarvis open whatsapp”", _region_text())
    va.note(va.THINKING, "open whatsapp")
    assert re.search(r"💭 Working\s+\d", _region_text())          # and for how long
    va.note(va.SPEAKING)
    assert "🔊 Speaking" in _region_text()


def test_the_footer_says_nothing_that_is_zero() -> None:
    text = _region_text()
    for counter in ("events 0", "agents 0/0", "faults 0", "recoveries 0"):
        assert counter not in text


# -- the session's opening and its "online" line -------------------------------------------

def _kernel() -> Any:
    import unified_supervisor as us
    kernel = us.JarvisSystemKernel.__new__(us.JarvisSystemKernel)
    kernel.config = type("Config", (), {"backend_port": 8123})()
    kernel._frontend_process = None
    return kernel


def _opening_kernel(**switches: bool) -> Any:
    kernel = _kernel()
    kernel.config = type("Config", (), {"backend_port": 8123, **switches})()
    return kernel


def test_the_boot_opens_with_its_mark_in_one_record_drawn_by_the_one_writer(
        caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture) -> None:
    import unified_supervisor as us
    with caplog.at_level(logging.INFO):
        _opening_kernel(voice_enabled=True, gcp_enabled=False)._print_startup_banner()
    lines = _narrated(caplog)
    assert len(lines) == 1 and lines[0][1] == "masthead"         # one record: log, viewers and terminal alike
    text = lines[0][0]
    assert text.splitlines()[0] == f"⚡ JARVIS  ·  Unified System Kernel v{us.KERNEL_VERSION} ⚡"
    said, _, quiet = text.partition("\n\n")
    assert "🎤 voice" in said and "GCP" not in said               # what is ON is said; read from this boot's config
    assert "off: 🌐 GCP" in quiet and "🔑" in quiet                # what is off, and the keys: quietly
    assert "Docker" not in text                                  # a switch the config does not carry is not claimed
    assert capsys.readouterr().out == ""                          # nothing printed around the view
    assert not hasattr(us.JarvisSystemKernel, "_ZONE_DATA") and not hasattr(us.JarvisSystemKernel, "_JARVIS_ASCII_LOGO")


def test_the_pillars_are_named_as_the_health_matrix_names_them() -> None:
    from backend.core.supervisor.elite_dashboard import pillar_label
    kernel = _opening_kernel()
    targets = kernel._dashboard_health_targets()
    pillars = "  ←→  ".join(pillar_label(t) for t in targets)
    assert pillars in kernel._masthead_lines()
    assert pillars.startswith("🏠 JARVIS (Body)") and all(t.display_name in pillars for t in targets)


def test_every_glyph_in_the_opening_is_one_a_terminal_draws_two_cells_wide() -> None:
    """An emoji that needs a variation selector (⚠️, ⚛️) is drawn wide by some
    terminals over ONE cell: the box's edge then bends. Only natively wide ones."""
    import unicodedata
    import unified_supervisor as us
    from backend.core.supervisor import elite_dashboard as ed
    glyphs = [g for g, _, _ in us.JarvisSystemKernel._MASTHEAD_CAPABILITIES] + list(ed._PILLAR_GLYPHS.values()) \
        + [ed._PILLAR_GLYPH_DEFAULT, "⚡", "✅", "🟡", "👤", "🔑", "🚀", "💾", "🟢"]
    assert all(len(g) == 1 and unicodedata.east_asian_width(g) == "W" for g in glyphs)
    assert cv._cells("⚠️ a") == 3 and cv._cells("e\u0301") == 1        # selectors and combining marks take no cell


def test_the_opening_box_fits_the_terminal_it_is_drawn_on() -> None:
    text = "⚡ JARVIS  ·  Unified System Kernel v9 ⚡\n🏠 JARVIS (Body)  ←→  🧠 J-Prime (Mind)\n\n🔑 keys: v view"
    wide = cv._boxed(text, "masthead", color=False, columns=120).splitlines()[1:]
    assert wide[0].lstrip().startswith("╭") and wide[-1].lstrip().startswith("╰")
    assert all(cv._cells(row) == cv._cells(wide[0]) for row in wide)      # a closed box: every row as wide
    # ...centred on the terminal: as much room on its left as on its right (to a cell).
    left = len(wide[0]) - len(wide[0].lstrip())
    assert abs(left - (120 - cv._cells(wide[0]))) <= 1 and left > 0
    assert any(cv.MARK[0].strip() in row for row in wide)                 # the mark is in it
    assert any("Unified System Kernel v9" in row for row in wide)
    # The mark is centred as a block: its rows keep the art's own alignment.
    inner = [row.strip()[2:-2] for row in wide[1:1 + len(cv.MARK)]]
    pad = (len(inner[0]) - len(inner[0].lstrip())) - (len(cv.MARK[0]) - len(cv.MARK[0].lstrip()))
    assert [r.rstrip() for r in inner] == [(" " * pad + m).rstrip() for m in cv.MARK]
    # A paragraph after a blank line is drawn quietly, under an empty row.
    coloured = cv._boxed(text, "masthead", columns=120).splitlines()
    keys = next(row for row in coloured if "keys: v view" in row)
    pillars = next(row for row in coloured if "J-Prime (Mind)" in row)
    assert cv._DIM in keys and cv._DIM not in pillars
    words_only = cv._boxed(text, "masthead", color=False, columns=cv._cells(cv.MARK[0]) + 2)
    assert cv.MARK[0].strip() not in words_only and "╭" in words_only     # too narrow for the mark: words only
    narrow = cv._boxed(text, "masthead", color=False, columns=20)
    assert "╭" not in narrow and narrow.lstrip("\n").startswith("✻ ⚡ JARVIS")  # too narrow for a box: plain lines
    unknown = cv._boxed(text, "masthead", color=False, columns=0).splitlines()[1]
    assert unknown.startswith("╭")                                        # width unknown: at the left edge
    assert cv.render(text, "masthead", color=False).startswith("\n")      # a milestone: set apart


def test_online_is_one_record_at_the_tier_the_boot_reached(caplog: pytest.LogCaptureFixture,
                                                           capsys: pytest.CaptureFixture) -> None:
    """The signature that JARVIS can be used: one record -- online, how long
    it took, how to speak to it, where it is -- drawn as a box."""
    with caplog.at_level(logging.INFO):
        _kernel()._print_completion_banner(138.0)
    lines = _narrated(caplog)
    assert len(lines) == 1 and lines[0][1] == "online"
    said, _, quiet = lines[0][0].partition("\n\n")
    assert said.splitlines() == ["✅ JARVIS is online", "ready in 2.3m"]
    assert "say “Hey JARVIS”" in quiet and "http://localhost:8123/docs" in quiet
    assert "web app" not in quiet                                  # no frontend running: no link to nothing
    caplog.clear()
    with caplog.at_level(logging.INFO):
        _kernel()._print_completion_banner(40.0, is_fully_ready=False, readiness_message="voice is degraded",
                                           blocking_components=["backend"], degraded_components=["trinity"])
    lines = _narrated(caplog)
    assert lines[0][1] == "degraded" and lines[0][0].startswith("🟡 JARVIS is online, degraded\nready in 40s")
    assert ("not ready: backend", "failed") in lines and ("degraded: trinity", "note") in lines
    assert capsys.readouterr().out == ""


def test_online_is_a_box_centred_on_the_terminal_in_the_colour_of_its_tier() -> None:
    text = "✅ JARVIS is online\nready in 2.3m\n\n🎤 say “Hey JARVIS”  ·  Ctrl+C stops it"
    box = cv._boxed(text, "online", color=False, columns=100).splitlines()[1:]
    assert box[0].lstrip().startswith("╭") and all(cv._cells(row) == cv._cells(box[0]) for row in box)
    assert not any(cv.MARK[0].strip() in row for row in box)              # the mark opens the session, once
    green, yellow = cv._TONES["online"][1], cv._TONES["degraded"][1]
    assert green in cv._boxed(text, "online", columns=100) and yellow in cv._boxed(text, "degraded", columns=100)
    assert green != yellow
    # A caller's suffix (how long it took) is a line of the box, under the title.
    assert "ready in 9s" in cv.render("JARVIS is online", "online", color=False, suffix="ready in 9s")
    # Too narrow for a box: the same words as lines, the first in the tone's own glyph.
    assert cv._boxed(text, "online", color=False, columns=24).lstrip("\n").startswith("● ✅ JARVIS is online")


def test_a_turn_and_a_milestone_are_set_apart() -> None:
    assert cv.render("what time is it", "command", color=False) == "\n› what time is it"
    assert cv.render("JARVIS is online", "online", color=False).startswith("\n")
    assert cv.render("It is noon.", "reply", color=False) == "⏺ It is noon."
    assert cv.render("heard, not for JARVIS: “hello”", "heard", color=False).startswith("🎙 heard")


# -- the view applies from the first record --------------------------------------------------

def test_the_kernel_configures_logging_before_its_imports() -> None:
    """A module that logs while it is imported is shown by the view, not in
    a format of its own from a stray basicConfig."""
    kernel = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    start = kernel.index('start_session_log("supervisor")')
    early = kernel.index("_configure_logging()", start)
    assert early - start < 1500
    # ...and the heavy import section (Zone 1) comes after it.
    assert kernel.index("from rich.console import Console", start) > early


def test_a_piped_run_is_records_only(tmp_path: Path) -> None:
    """Without a terminal the output is the handlers' JSON records -- the
    phases and the narrative included -- and no second line format."""
    env = dict(os.environ, JARVIS_LOG_DIR=str(tmp_path), HOME=os.environ.get("HOME", str(tmp_path)))
    done = subprocess.run([sys.executable, str(REPO / "scripts" / "dev" / "terminal_rehearsal.py"), "--speed", "0"],
                          capture_output=True, text=True, env=env, cwd=str(REPO),
                          timeout=float(os.environ.get("JARVIS_TEST_REHEARSAL_BUDGET_S", "180")))
    assert done.returncode == 0, done.stderr[-2000:]
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    stray = [line for line in lines if not line.startswith("{")]
    assert not stray, stray[:5]
    assert not any("[PHASE_END]" in line for line in lines)
    import json
    records = [json.loads(line) for line in lines]
    done_phases = [r["msg"] for r in records if r.get("tone") == "done"]
    assert done_phases == ["Clean slate", "Loading experience", "Preflight", "Resources", "Backend",
                           "Intelligence", "Trinity"]              # each phase once
    kernel_warnings = [r for r in records if r["logger"] == "jarvis.kernel" and r["level"] == "WARNING"]
    assert [r["msg"] for r in kernel_warnings] == ["[Kernel] Docker is not running; container features are off"]
    assert [r["msg"] for r in records if r.get("tone") == "command"] == [
        "jarvis what time is it", "open whatsapp and message zach saying running late"]
