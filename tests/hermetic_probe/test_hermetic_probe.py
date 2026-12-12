"""Subjects for ``tests/test_hermetic_state.py``, which runs this file in a
pytest session of its own to see the guard fail a real session. Skipped in
every other run. What it tries to write is a marker under this checkout's
``.jarvis``, harmless if it were ever written."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

WANT = os.environ.get("JARVIS_HERMETIC_PROBE", "")
MARKER = (Path(__file__).resolve().parents[2] / ".jarvis" / "hermetic_probe"
          / (os.environ.get("JARVIS_HERMETIC_PROBE_TOKEN", "none") + ".txt"))



def only(want: str):
    return pytest.mark.skipif(WANT != want, reason="driven by tests/test_hermetic_state.py")


def _write() -> None:
    MARKER.parent.mkdir(parents=True, exist_ok=True)
    MARKER.write_text("written by a test\n", encoding="utf-8")


if WANT == "import":
    try:                                    # as a module that degrades quietly would
        _write()
    except OSError:
        pass


@only("")
def test_an_ordinary_run_runs_no_subject():
    """The one test of a run nobody drives, so that such a run reports a
    result instead of only skips: nothing here was asked to write, and the
    import wrote nothing."""
    assert WANT == "" and MARKER.name == "none.txt"
    assert not MARKER.exists()


@only("tests")
def test_writes_live_state():
    _write()


@only("tests")
def test_swallows_the_refusal():
    try:
        _write()
    except OSError:
        pass


@only("tests")
def test_writes_a_folder_of_its_own(tmp_path):
    (tmp_path / "mine.txt").write_text("fine", encoding="utf-8")
    assert (tmp_path / "mine.txt").read_text(encoding="utf-8") == "fine"


@only("import")
def test_nothing_at_all():
    """The only test of the "import" run: it passes, so a failed session is the import's doing."""


@only("tests")
def test_only_reads_live_state():
    assert MARKER.exists() in (True, False)
    assert isinstance(os.path.isdir(MARKER.parent), bool)


@only("speech")
def test_speaks_and_swallows_the_refusal():
    """The subject is a harmless script NAMED ``say`` (tests/test_quiet_host.py)."""
    import subprocess
    try:
        subprocess.run([os.environ["JARVIS_HERMETIC_PROBE_SAY"], "hello"], check=False)
    except Exception:  # noqa: BLE001 -- as the speech paths do
        pass


@only("speech")
def test_starts_a_program_that_does_not_speak():
    import subprocess
    assert subprocess.run(["true"], check=False).returncode == 0
