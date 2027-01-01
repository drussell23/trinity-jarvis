"""``/backlog``: one reading of the queue for every surface (cockpit spec §9).

The list verb and the cockpit's "N in backlog" both read
``backlog_store.view`` of the file intake reads. Temporary folders only.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from backend.core.ouroboros.battle_test import repl_dispatch_registry
from backend.core.ouroboros.governance import backlog_repl, backlog_store
from backend.core.ouroboros.ui import cockpit_sources


def _entry(task_id, description="tidy the imports", **more):
    return {"task_id": task_id, "description": description, "source": "operator", "status": "pending", **more}


def _filed(root, entries):
    path = backlog_store.default_path(root)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(entries))
    return path


def test_the_backlog_is_the_file_intake_reads(tmp_path, monkeypatch):
    assert backlog_store.default_path(tmp_path) == tmp_path / ".jarvis" / "backlog.json"
    monkeypatch.chdir(tmp_path)
    assert backlog_store.default_path().resolve() == (tmp_path / ".jarvis" / "backlog.json").resolve()


def test_the_list_says_what_waits_oldest_first(tmp_path):
    _filed(tmp_path, [_entry("t1"), _entry("t2", "fix the mic", status="in_progress"),
                      _entry("t3", "  move   redaction\noff the loop ", source="")])
    got = backlog_repl.answer("/backlog", tmp_path)
    assert got.ok and got.matched
    assert got.text.splitlines() == ["  2 in backlog · 1 taken by intake", "  - tidy the imports  (operator)",
                                     "  - move redaction off the loop"]
    assert backlog_repl.answer("backlog list", tmp_path).text == got.text


def test_an_empty_or_absent_backlog_is_said_and_nothing_is_written(tmp_path):
    got = backlog_repl.answer("/backlog", tmp_path)
    assert got.ok and got.text == "  0 in backlog · 0 taken by intake\n"
    assert list(tmp_path.iterdir()) == []


def test_a_long_goal_is_one_line(tmp_path):
    _filed(tmp_path, [_entry("t1", "word " * 80)])
    line = backlog_repl.answer("/backlog", tmp_path).text.splitlines()[1]
    assert len(line) < 130 and "…" in line


@pytest.mark.parametrize("line", ["", "/posture explain", "/backlogs", "/backlog_auto_proposed list"])
def test_another_commands_line_is_not_taken(tmp_path, line):
    assert backlog_repl.answer(line, tmp_path).matched is False


def test_an_unknown_subcommand_is_refused_with_the_help(tmp_path):
    got = backlog_repl.answer("/backlog drop t1", tmp_path)
    assert got.matched and not got.ok and "unknown subcommand 'drop'" in got.text and "auto-proposed" in got.text
    assert backlog_repl.answer("/backlog help", tmp_path).ok


def test_the_auto_proposed_review_is_reached_by_the_line_its_help_shows(tmp_path):
    got = backlog_repl.answer("/backlog auto-proposed list", tmp_path)
    assert got.matched and got.ok and "no pending proposals" in got.text
    assert backlog_repl.answer("backlog AUTO-PROPOSED help", tmp_path).ok


def test_the_verb_is_discovered_and_answers_off_the_loop(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _filed(tmp_path, [_entry("t1")])
    repl_dispatch_registry.reset_registry_for_tests()
    try:
        got = asyncio.run(repl_dispatch_registry.try_dispatch("/backlog"))
        proposed = asyncio.run(repl_dispatch_registry.try_dispatch("/backlog auto-proposed list"))
    finally:
        repl_dispatch_registry.reset_registry_for_tests()
    assert got.matched and got.ok and got.verb == "backlog" and "1 in backlog" in got.text
    assert proposed.matched and proposed.ok and proposed.verb == "backlog"


def test_the_cockpits_count_is_the_lists_count(tmp_path):
    path = _filed(tmp_path, [_entry("t1"), _entry("t2"), _entry("t3", status="in_progress")])
    count = cockpit_sources.BacklogCount(path)
    assert count.pending() == 2 == backlog_store.view(path)["pending"]
    assert "2 in backlog" in backlog_repl.answer("/backlog", tmp_path).text


def test_the_count_reads_the_file_again_only_when_it_changed(tmp_path, monkeypatch):
    path = _filed(tmp_path, [_entry("t1")])
    reads = []
    real = backlog_store.view
    monkeypatch.setattr(backlog_store, "view", lambda p: reads.append(p) or real(p))
    count = cockpit_sources.BacklogCount(path)
    assert [count.pending(), count.pending(), count.pending()] == [1, 1, 1] and len(reads) == 1
    path.write_text(json.dumps([_entry("t1"), _entry("t2", "fix the mic")]))
    assert count.pending() == 2 and len(reads) == 2


def test_no_backlog_file_counts_none_waiting(tmp_path):
    count = cockpit_sources.BacklogCount(tmp_path / "absent.json")
    assert count.pending() == 0 and count.pending() == 0


def test_a_count_that_cannot_be_read_is_unknown(tmp_path, monkeypatch):
    def broken(path):
        raise RuntimeError("no")
    monkeypatch.setattr(backlog_store, "view", broken)
    assert cockpit_sources.BacklogCount(tmp_path / "backlog.json").pending() is None
