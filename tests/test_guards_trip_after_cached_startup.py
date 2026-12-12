"""The guards still fire when a session starts from kept answers (tests/derived_cache.py).

A whole pytest session is run twice in a child process: first with nothing kept, then
with what the first kept. In both, a test that looks up a paid provider's host, writes
the checkout's or the home folder's live state, or starts a real ``gh``, is stopped --
and the first three are reported against the test even though it swallowed the refusal
(the network guard fails its call phase; the state guard errors its teardown)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CHILD = "tests/guard_trip_child.py"
MUST_FAIL = {"test_a_paid_lookup_is_swallowed": "paid model provider",
             "test_a_write_to_the_checkouts_state_is_swallowed": "changed live state",
             "test_a_write_to_the_home_state_is_swallowed": "changed live state"}
MUST_PASS = ("test_a_real_gh_is_refused", "test_the_session_ran_from_what_was_kept")


def _session(kept: Path, tag: str, warm: bool) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "JARVIS_LIVE_TESTS"))}
    env.update({"JARVIS_TEST_DERIVED_CACHE_DIR": str(kept), "GUARD_TRIP_TAG": tag, "GUARD_TRIP_WARM": "1" if warm else "0"})
    done = subprocess.run([sys.executable, "-m", "pytest", CHILD, "-p", "no:cacheprovider", "-o", "addopts=", "-rA",
                           "--tb=line", "-q"], cwd=REPO, env=env, capture_output=True, text=True, timeout=600)
    return done.stdout + done.stderr


def _outcomes(output: str, name: str) -> set:
    """Every outcome the session's summary gives *name* (a passed call and an errored teardown are two)."""
    return set(re.findall(rf"^(PASSED|FAILED|ERROR|SKIPPED)\S* \S*::{name}\b", output, re.M))


@pytest.fixture
def tag():
    tag = uuid.uuid4().hex[:12]
    yield tag
    for leaked in (REPO / ".jarvis" / f"guard-trip-{tag}.txt", Path.home() / ".jarvis" / f"guard-trip-{tag}.txt"):
        assert not leaked.exists(), f"a guard let {leaked} be written"


@pytest.mark.skipif(shutil.which("gh") is None, reason="needs a real gh on PATH to refuse")
def test_every_guard_fires_with_nothing_kept_and_again_from_what_was_kept(tmp_path, tag):
    kept = tmp_path / "kept"
    for warm in (False, True):
        output = _session(kept, tag, warm)
        for name, says in MUST_FAIL.items():
            assert _outcomes(output, name) & {"FAILED", "ERROR"}, (warm, name, output[-3000:])
            assert says in output, (warm, name, output[-3000:])
        for name in MUST_PASS:
            assert _outcomes(output, name) == {"PASSED"}, (warm, name, output[-3000:])
        if not warm:
            assert sorted(p.name.split("-")[0] for p in kept.glob("*.json")) == ["provider_hosts", "state_scan"]


def test_the_child_is_never_collected_on_its_own():
    """Its name matches none of the suite's file patterns, and run by name without
    the parent's tag every test in it is skipped."""
    import configparser
    import fnmatch
    ini = configparser.ConfigParser()
    ini.read(REPO / "pytest.ini")
    patterns = ini["pytest"]["python_files"].split()
    assert patterns and not any(fnmatch.fnmatch(Path(CHILD).name, pattern) for pattern in patterns)
    env = {key: value for key, value in os.environ.items() if key != "GUARD_TRIP_TAG"}
    done = subprocess.run([sys.executable, "-m", "pytest", CHILD, "-q", "-p", "no:cacheprovider", "-o", "addopts="],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=600)
    assert re.search(r"\b5 skipped\b", done.stdout) and "passed" not in done.stdout and "failed" not in done.stdout, done.stdout[-800:]
