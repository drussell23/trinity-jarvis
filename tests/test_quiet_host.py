"""No test makes this machine speak or play sound (``tests/quiet_host.py``).

Nothing here starts a program that speaks. The subjects are scripts this file
writes under ``tmp_path``; all one does, if it ever runs, is write a marker
file. The guard under test is told their names (``SPEAKS`` / ``PLAYS``) -- the
session's own guard would refuse a script named ``say`` before this one saw
it, which the last test shows in a session of its own.
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tests import quiet_host as qh
from tests.quiet_host import Quiet, RealSpeechError

REPO = Path(__file__).resolve().parents[1]

SPEAKS, PLAYS = "speaks-for-the-test", "plays-for-the-test"

_ON: list = [None]
sys.addaudithook(lambda event, args: _ON[0].audit(event, args) if _ON[0] is not None else None)


@pytest.fixture
def stand_in(tmp_path):
    """``stand_in("say")`` -> (a harmless program of that name, the marker it would write)."""
    def make(name: str):
        marker = tmp_path / f"{name}.ran"
        program = tmp_path / "bin" / name
        program.parent.mkdir(exist_ok=True)
        program.write_text(f"#!/bin/sh\necho ran > '{marker}'\n", encoding="utf-8")
        program.chmod(0o755)
        return program, marker
    return make


@pytest.fixture
def quiet():
    guard = Quiet({SPEAKS: "stands in for say", PLAYS: "stands in for afplay"})
    _ON[0] = guard
    yield guard
    _ON[0] = None


@pytest.mark.parametrize("argv, want", [
    (["say", "hello"], "say"), (["/usr/bin/say", "-v", "Daniel", "-o", "/tmp/x.aiff", "hi"], "say"),
    (["afplay", "/tmp/x.aiff"], "afplay"), ("afplay", "afplay"), (b"/usr/bin/afplay", "afplay"),
    (["espeak", "hi"], "espeak"), (["paplay", "x.wav"], "paplay"),
    (["/bin/sh", "-c", "say 'hello there'"], "say"), (["zsh", "-c", "cd /tmp && /usr/bin/afplay x.aiff"], "afplay"),
    (["bash", "-c", "say 'unbalanced"], "say"),
    (["say", "-v", "?"], ""),                               # which voices are installed: no sound
    (["say", "-v", "?", "and then speaks"], "say"),
    (["echo", "say", "hello"], ""), (["python3", "say.py"], ""), (["essay", "x"], ""), (["sayonara"], ""),
    (["sh", "-c", "echo hello"], ""), (["sh", "script-that-is-not-read.sh", "-c"], ""), ([], ""), (None, ""),
])
def test_a_command_that_speaks_or_plays_is_known_by_its_program(argv, want):
    assert qh.speaker_in(argv) == want


def test_every_speaker_says_what_it_does():
    assert {"say", "afplay"} <= set(qh.SPEAKERS) and all(why.strip() for why in qh.SPEAKERS.values())


@pytest.mark.parametrize("name", [SPEAKS, PLAYS])
def test_starting_a_speaker_is_refused_before_it_starts(name, stand_in, quiet):
    program, marker = stand_in(name)
    with pytest.raises(RealSpeechError) as refusal:
        subprocess.run([str(program), "the vision floor raises"], check=False)
    assert name in str(refusal.value) and "the vision" in str(refusal.value)
    with pytest.raises(RealSpeechError):
        subprocess.Popen(f"'{program}' hello", shell=True)
    with pytest.raises(RealSpeechError):
        os.system(f"'{program}' hello")
    with pytest.raises(RealSpeechError):
        os.posix_spawn(str(program), [str(program), "hello"], dict(os.environ))
    assert not marker.exists()
    assert [s.program for s in quiet.tried] == [name] * 4
    assert issubclass(RealSpeechError, OSError)              # to the code under test, it could not start


def test_any_other_program_starts_as_before(stand_in, quiet):
    program, marker = stand_in("harmless")
    assert subprocess.run([str(program)], check=False).returncode == 0
    assert subprocess.run(f"'{program}'", shell=True, check=False).returncode == 0
    assert marker.exists() and quiet.tried == []


def test_a_disarmed_guard_refuses_nothing(stand_in, quiet):
    program, marker = stand_in(SPEAKS)
    quiet.armed = False
    subprocess.run([str(program), "hello"], check=False)
    assert marker.exists() and quiet.tried == []


def test_the_test_that_tried_fails_by_name_even_when_the_code_swallowed_it(stand_in, quiet):
    program, marker = stand_in(SPEAKS)
    quiet.end(quiet.begin("t::quiet"))                        # a test that starts nothing ends quietly
    mark = quiet.begin("t::speaks")
    assert quiet.current == "t::speaks"
    for _ in range(2):                                        # as safe_say does: any failure is "not spoken"
        try:
            subprocess.run([str(program), "hello"], check=False)
        except Exception:  # noqa: BLE001
            pass
    with pytest.raises(RealSpeechError) as failure:
        quiet.end(mark)
    assert str(failure.value).count("by t::speaks") == 1 and f"{SPEAKS} (" in str(failure.value)
    assert quiet.current == "" and not marker.exists()
    quiet.end(quiet.begin("t::next"))                         # only the test that did it fails
    assert quiet.unowned() == []


def test_what_no_test_owns_is_the_sessions(stand_in, quiet):
    program, _ = stand_in(PLAYS)
    with pytest.raises(RealSpeechError):
        subprocess.run([str(program), "x.aiff"], check=False)
    [said] = quiet.unowned()
    assert said.startswith(f"{PLAYS} (") and said.endswith("by outside any test")


def test_installing_twice_adds_one_hook(monkeypatch):
    added = []
    monkeypatch.setattr(sys, "addaudithook", added.append)
    guard = Quiet()
    assert guard.install() is guard and guard.install() is guard and added == [guard.audit]


def test_this_session_is_quiet():
    from tests import conftest

    assert conftest._QUIET.armed and conftest._QUIET._installed
    assert set(conftest._QUIET.speakers) == set(qh.SPEAKERS)
    assert conftest._QUIET.current.endswith("test_this_session_is_quiet")


def test_a_real_session_fails_the_test_that_tried_to_speak_and_nothing_runs(stand_in):
    program, marker = stand_in("say")
    env = dict(os.environ, JARVIS_HERMETIC_PROBE="speech", JARVIS_HERMETIC_PROBE_TOKEN=uuid.uuid4().hex,
               JARVIS_HERMETIC_PROBE_SAY=str(program))
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rA", "--color=no",
         "tests/hermetic_probe/test_hermetic_probe.py"],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=900)
    out = ran.stdout
    assert not marker.exists(), out[-3000:]
    assert ran.returncode == 1 and "RealSpeechError" in out, out[-3000:]
    lines = out.splitlines()
    assert any(l.startswith("ERROR") and "test_speaks_and_swallows_the_refusal" in l for l in lines), out[-3000:]
    assert any(l.startswith("PASSED") and "test_starts_a_program_that_does_not_speak" in l for l in lines), out[-3000:]
    assert "test_speaks_and_swallows_the_refusal" in out.split("SPEECH REFUSED TO TESTS")[1]
