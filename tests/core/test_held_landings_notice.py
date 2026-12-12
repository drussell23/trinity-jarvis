"""JARVIS says, once and at a quiet moment, that improvements wait (backend/core/held_landings_notice.py).

Pinned: what is said is read from the held-landings ledger at the moment of
speaking; it waits for a moment nobody is audible, woken by the voice
surface's own changes; each landing is said at most once, across restarts,
in a private record bounded to what is still held; and the kernel starts it
when its boot settles. No sound is made: the speaker is stood in.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import stat
import subprocess
from pathlib import Path

import pytest

from backend.core import held_landings_notice as hn
from backend.core import policy_file

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
ON = hn.Policy(enabled=True, quiet_s=90.0)


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=ENV).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.py").write_text("a = 1\n")
    git(root, "add", "a.py")
    git(root, "commit", "-qm", "base")
    return root


def landing(repo, name, *, on_main=False):
    """A commit on its own branch (held), or on main (already applied)."""
    if not on_main:
        git(repo, "checkout", "-q", "-b", f"ouroboros/auto/s-{name}", "main")
    (repo / f"{name}.py").write_text(f"{name} = 1\n")
    git(repo, "add", f"{name}.py")
    git(repo, "commit", "-qm", name)
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    return sha


def keep(repo, sha, state="auto_promotable"):
    from backend.core.ouroboros.governance import ready_landings
    assert ready_landings.keep(repo, sha=sha, target="main", branch="b", why="held", state=state)


class Spoken:
    def __init__(self):
        self.said = []

    async def __call__(self, text):
        self.said.append(text)


class Quiet:
    """The quiet moment, stood in: arrives at once, after *during* has run."""

    def __init__(self, during=None):
        self.waited, self.during = [], during

    async def __call__(self, quiet_s):
        self.waited.append(quiet_s)
        if self.during:
            self.during()


def once(repo, record, *, say, quiet):
    return asyncio.run(hn.notice_once(repo, ON, record=record, say=say, quiet=quiet))


# ------------------------------------------------------------------ the policy and the words
def test_the_policy_holds_or_nothing_is_said(monkeypatch, caplog):
    assert hn.policy() == hn.Policy(True, 90.0)
    caplog.set_level(logging.WARNING, logger=hn.__name__)
    for bad, why in (({"enabled": "yes", "quiet_s": 5}, "enabled is true or false"),
                     ({"enabled": True, "quiet_s": 0}, "quiet_s is above zero"),
                     ({"enabled": True}, "KeyError")):
        monkeypatch.setattr(policy_file, "section", lambda n, *a, b=bad, **k: dict(b))
        assert hn.policy() is None and why in caplog.text


@pytest.mark.parametrize("ready, stamp, said", [
    (1, 0, "1 improvement from my own work is ready; it applies the next time I restart."),
    (3, 0, "3 improvements from my own work are ready; they apply the next time I restart."),
    (0, 1, "1 improvement from my own work is waiting for your approval, in landings."),
    (0, 2, "2 improvements from my own work are waiting for your approval, in landings."),
    (2, 1, "2 improvements from my own work are ready; they apply the next time I restart. "
           "1 more is waiting for your approval, in landings."),
    (1, 2, "1 improvement from my own work is ready; it applies the next time I restart. "
           "2 more are waiting for your approval, in landings."),
    (0, 0, ""),
])
def test_what_is_said_counts_each_kind_by_what_it_waits_for(ready, stamp, said):
    assert hn.words([{}] * ready, [{}] * stamp) == said


@pytest.mark.parametrize("content", [None, "{broken", "[1, 2]", '{"said": null}'])
def test_an_absent_or_unreadable_record_has_said_nothing(tmp_path, content):
    where = tmp_path / "r.json"
    if content is not None:
        where.write_text(content)
    assert hn.said_before(where) == []


# ------------------------------------------------------------------ what is held
def test_held_is_ready_or_awaiting_a_stamp_and_never_what_reached_its_target(repo):
    ready, stamped, applied = landing(repo, "r"), landing(repo, "s"), landing(repo, "m", on_main=True)
    stamped_applied = landing(repo, "n", on_main=True)
    keep(repo, ready)
    keep(repo, stamped, state="pending_operator_stamp")
    keep(repo, applied)
    keep(repo, stamped_applied, state="pending_operator_stamp")
    got_ready, got_stamp = hn.held(repo)
    assert [r["sha"] for r in got_ready] == [ready] and [r["sha"] for r in got_stamp] == [stamped]


# ------------------------------------------------------------------ said once, at a quiet moment
def test_a_new_held_landing_is_said_once_at_a_quiet_moment_and_written_down_privately(repo, tmp_path):
    record = tmp_path / "run" / hn.NAME
    say, quiet = Spoken(), Quiet()
    assert once(repo, record, say=say, quiet=quiet) == "" and quiet.waited == []    # nothing held: no wait
    first = landing(repo, "r")
    keep(repo, first)
    said = once(repo, record, say=say, quiet=quiet)
    assert said == "1 improvement from my own work is ready; it applies the next time I restart."
    assert say.said == [said] and quiet.waited == [90.0]
    assert hn.said_before(record) == [first] and stat.S_IMODE(record.stat().st_mode) == 0o600
    assert once(repo, record, say=say, quiet=quiet) == "" and len(quiet.waited) == 1  # said: no wait, no word
    second = landing(repo, "s")
    keep(repo, second, state="pending_operator_stamp")
    assert once(repo, record, say=say, quiet=quiet) == (
        "1 improvement from my own work is ready; it applies the next time I restart. "
        "1 more is waiting for your approval, in landings.")
    assert hn.said_before(record) == sorted([first, second])


def test_what_is_said_is_counted_when_it_is_said_and_the_record_keeps_only_what_is_held(repo, tmp_path):
    record = tmp_path / hn.NAME
    a, b = landing(repo, "a2"), landing(repo, "b2")
    keep(repo, a)
    once(repo, record, say=Spoken(), quiet=Quiet())
    keep(repo, b)                                                        # new: to be said
    say = Spoken()
    said = once(repo, record, say=say, quiet=Quiet(lambda: git(repo, "merge", "-q", "--ff-only", a)))
    assert said == "1 improvement from my own work is ready; it applies the next time I restart."  # a applied meanwhile
    assert hn.said_before(record) == [b]                                 # a is applied: no longer kept


def test_nothing_is_said_when_what_was_new_is_gone_by_the_quiet_moment(repo, tmp_path):
    record = tmp_path / hn.NAME
    a = landing(repo, "a3")
    keep(repo, a)
    say = Spoken()
    assert once(repo, record, say=say, quiet=Quiet(lambda: git(repo, "merge", "-q", "--ff-only", a))) == ""
    assert say.said == [] and not record.exists()


def test_a_restart_does_not_say_it_again(repo, tmp_path):
    record = tmp_path / hn.NAME
    keep(repo, landing(repo, "a4"))
    once(repo, record, say=Spoken(), quiet=Quiet())
    again = Spoken()
    assert once(repo, record, say=again, quiet=Quiet()) == "" and again.said == []


# ------------------------------------------------------------------ the quiet moment
class Voice:
    """The voice surface, stood in: since when nobody is audible, and its change listeners."""

    def __init__(self, since):
        self.since, self.listeners = since, []

    def quiet_since(self):
        return self.since


def stand_in_voice(monkeypatch, since):
    from backend.core import voice_activity
    voice = Voice(since)
    stops = []

    def on_change(listener):
        voice.listeners.append(listener)

        def stop():
            stops.append(1)
        return stop
    monkeypatch.setattr(voice_activity, "quiet_since", voice.quiet_since)
    monkeypatch.setattr(voice_activity, "on_change", on_change)
    return voice, stops


def test_a_moment_quiet_long_enough_arrives_at_once(monkeypatch):
    _unused, stops = stand_in_voice(monkeypatch, since=0.0)
    asyncio.run(asyncio.wait_for(hn.quiet_moment(90.0, clock=lambda: 100.0), timeout=1.0))
    assert stops == [1]


def test_it_waits_out_the_rest_of_the_quiet_and_through_anyone_speaking(monkeypatch):
    voice, stops = stand_in_voice(monkeypatch, since=None)                   # someone is audible
    now = {"t": 10.0}

    async def go():
        waiting = asyncio.ensure_future(hn.quiet_moment(5.0, clock=lambda: now["t"]))
        await asyncio.sleep(0.05)
        assert not waiting.done()                                            # audible: it waits for a change
        voice.since = 9.95                                                   # quiet from now on
        for listener in voice.listeners:
            listener("idle")
        await asyncio.sleep(0.05)
        assert not waiting.done()                                            # quiet, not yet for long enough
        now["t"] = 15.0
        await asyncio.wait_for(waiting, timeout=6.0)
    asyncio.run(go())
    assert stops == [1]


# ------------------------------------------------------------------ the running loop
def test_off_it_never_looks(monkeypatch, repo):
    monkeypatch.setattr(hn, "policy", lambda: hn.Policy(False, 90.0))
    looked = []
    monkeypatch.setattr(hn, "notice_once", lambda *a, **k: looked.append(1))
    asyncio.run(hn.run(repo))
    assert looked == []
    monkeypatch.setattr(hn, "policy", lambda: None)
    asyncio.run(hn.run(repo))
    assert looked == []


def test_it_looks_at_boot_and_at_each_change_and_survives_a_failed_look(monkeypatch, repo, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger=hn.__name__)
    looks, changes = [], iter([True, True, False])

    async def notice(root, found, *, record, say, quiet):
        looks.append(root)
        if len(looks) == 2:
            raise RuntimeError("git went away")
        return ""

    async def changed(path):
        assert path == repo / ".jarvis" / "ready_landings.jsonl"
        return next(changes)
    monkeypatch.setattr(hn, "notice_once", notice)
    asyncio.run(hn.run(repo, record=tmp_path / "r.json", changed=changed))
    assert looks == [repo, repo, repo]
    assert "the held landings could not be said" in caplog.text
    assert "the ledger cannot be watched here: held landings are said at boot only" in caplog.text


def test_a_broken_watch_stops_it_and_says_so_and_a_cancellation_is_never_swallowed(monkeypatch, repo, caplog):
    caplog.set_level(logging.WARNING, logger=hn.__name__)

    async def notice(*a, **k):
        return ""

    async def broken(path):
        raise OSError("kqueue")
    monkeypatch.setattr(hn, "notice_once", notice)
    asyncio.run(hn.run(repo, changed=broken))
    assert "the ledger watch failed: held landings are said at boot only" in caplog.text

    async def cancelled(*a, **k):
        raise asyncio.CancelledError()
    monkeypatch.setattr(hn, "notice_once", cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(hn.run(repo))


def test_the_ledger_change_is_told_by_the_file_watch(repo):
    async def go():
        ledger = repo / ".jarvis" / "ready_landings.jsonl"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        waiting = asyncio.ensure_future(hn._ledger_changed(ledger))
        await asyncio.sleep(0.2)
        ledger.write_text("{}\n")
        return await asyncio.wait_for(waiting, timeout=5.0)
    assert asyncio.run(go()) is True


def test_the_kernel_starts_it_when_its_boot_settles():
    root = Path(__file__).resolve().parents[2]
    text = (root / "unified_supervisor.py").read_text(encoding="utf-8")
    settled = text[text.index("def _boot_settled(event"):text.index("_event_bus.subscribe(_boot_settled)")]
    assert "_held_landings_notice.run()" in settled and 'source="held_landings_notice"' in settled
    assert inspect.signature(hn.run).parameters["root"].default is None


def test_nothing_is_said_when_only_what_was_said_before_is_left_by_the_quiet_moment(repo, tmp_path):
    record = tmp_path / hn.NAME
    old, new = landing(repo, "o5"), landing(repo, "n5")
    keep(repo, old)
    once(repo, record, say=Spoken(), quiet=Quiet())
    keep(repo, new)
    say = Spoken()
    assert once(repo, record, say=say, quiet=Quiet(lambda: git(repo, "merge", "-q", "--ff-only", new))) == ""
    assert say.said == []
