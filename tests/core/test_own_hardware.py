"""What is JARVIS's own on this Mac, so it is never reported as the user's.

2026-11-12: JARVIS told the user, twice, that "the 5K JARVIS GHOST monitor"
was one of their screens -- its own virtual display, as system_profiler
lists it.
"""
from __future__ import annotations

import subprocess
import sys

from backend.core import own_hardware as oh


def test_the_ghost_display_is_named_by_configuration_and_spelled_as_the_mac_shows_it(monkeypatch):
    monkeypatch.delenv(oh.GHOST_NAME_ENV, raising=False)
    assert oh.ghost_display_name() == "JARVIS_GHOST"
    assert oh.ghost_display_spellings() == ["JARVIS GHOST", "JARVIS_GHOST"]
    monkeypatch.setenv(oh.GHOST_NAME_ENV, "  Shadow_Screen ")
    assert oh.ghost_display_name() == "Shadow_Screen"
    (note,) = oh.own_hardware_notes()
    assert '"Shadow Screen" / "Shadow_Screen"' in note and "not one of the user's screens" in note


def test_the_hardware_manager_reads_its_name_from_the_same_place(monkeypatch):
    import inspect
    from backend.system import phantom_hardware_manager as phm
    source = inspect.getsource(phm.PhantomHardwareManager.__init__)
    assert "from backend.core.own_hardware import ghost_display_name" in source
    assert 'os.getenv("JARVIS_GHOST_DISPLAY_NAME"' not in inspect.getsource(phm)


def test_it_is_a_leaf_the_brains_can_read_every_turn():
    """The hardware manager takes seconds to import; this must not."""
    out = subprocess.run([sys.executable, "-c",
                          "import sys, backend.core.own_hardware as m; "
                          "heavy=[n for n in sys.modules if n.startswith(('backend.system','backend.vision'))]; "
                          "print('HEAVY', heavy)"], capture_output=True, text=True, timeout=60)
    assert "HEAVY []" in out.stdout, out.stdout + out.stderr[-500:]
