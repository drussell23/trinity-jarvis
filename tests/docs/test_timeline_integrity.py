"""The industry timeline cannot drift back into unsourced or unprovable claims.

The hand-typed page dated Anthropic's computer use and OpenAI's Operator a
year late and said "Nobody has this" of features others had shipped. Its facts
now live in ``docs/data/industry_timeline.yaml``; these tests fail closed when
an entry loses its date or source, a shipped entry's evidence is gone, a banned
phrase comes back, or the page no longer matches its facts.

Shallow CI clones and the history-free public snapshot skip only the ancestry
check, which needs the commits; every other check runs everywhere.
"""
from __future__ import annotations

import copy
import importlib.util
from datetime import date
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parents[2] / "tools" / "docs" / "render_timeline.py"
_spec = importlib.util.spec_from_file_location("render_timeline", _TOOL)
assert _spec is not None and _spec.loader is not None
rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rt)


@pytest.fixture(scope="module")
def data():
    return rt.load_data()


@pytest.fixture(scope="module")
def facts():
    return rt.load_facts()


# ---------------------------------------------------------------- the real file

def test_the_facts_follow_every_rule(data):
    assert rt.errors(data) == []


def test_the_page_matches_its_facts(data, facts):
    assert rt.check(data, facts) == []


def test_counts_and_start_come_from_git(facts):
    jarvis = facts["repos"]["jarvis"]
    assert rt.iso(jarvis["first_date"]) and jarvis["commits"] > 0


def test_every_evidence_path_exists(data):
    missing, checked = [], 0
    for row in data["trinity_milestones"]:
        root = rt.repo_root(row["repo"])
        if root is None:
            continue
        checked += 1
        missing += [f"{row['title']}: {p}" for p in row["evidence_paths"] if not (root / p).exists()]
    assert checked and missing == []


def _commit_known(root, sha):
    return rt.git(root, "cat-file", "-e", f"{sha}^{{commit}}") is not None


def test_every_commit_is_on_this_history(data, facts):
    checked, strays = 0, []
    for row in data["trinity_milestones"]:
        root = rt.repo_root(row["repo"])
        first = facts.get("repos", {}).get(row["repo"], {}).get("first_commit")
        if not row.get("commit_sha") or root is None or not rt.full_history(root):
            continue
        if not first or not _commit_known(root, first):
            continue  # a snapshot without this repo's history
        checked += 1
        if rt.git(root, "merge-base", "--is-ancestor", row["commit_sha"], "HEAD") is None:
            strays.append(f"{row['title']}: {row['commit_sha']}")
    if not checked:
        pytest.skip("no repository with its full history here")
    assert strays == []


# ---------------------------------------------------------------- the rules

def _event(**over):
    row = {"date": "2025-01-23", "company": "OpenAI", "event": "Operator",
           "source_url": "https://openai.com/index/introducing-operator/",
           "source_quote": "A research preview", "verified_on": "2026-12-15"}
    return {**row, **over}


def _milestone(**over):
    row = {"date": "2026-11-15", "title": "Ghost Workspace", "repo": "jarvis",
           "commit_sha": "fcd281a08c", "maturity": "shipped_on_main",
           "evidence_paths": ["backend/core/ghost_mode.py"], "how_it_differs": "Its own display."}
    return {**row, **over}


def _doc(data, events=None, milestones=None):
    doc = copy.deepcopy(data)
    doc["industry_events"] = events if events is not None else [_event()]
    doc["trinity_milestones"] = milestones if milestones is not None else [_milestone()]
    return doc


def test_a_sound_minimal_file_passes(data):
    assert rt.errors(_doc(data)) == []


@pytest.mark.parametrize("over, expected", [
    ({"date": "Jan 23"}, "date is not an ISO date"),
    ({"date": "2025-13-01"}, "date is not an ISO date"),
    ({"verified_on": None}, "verified_on is not an ISO date"),
    ({"source_url": "http://openai.com/x"}, "source_url is not https"),
    ({"source_url": ""}, "no source_url"),
    ({"source_quote": " "}, "no source_quote"),
    ({"company": ""}, "no company"),
    ({"event": None}, "no event"),
    ({"verified_on": "2024-01-01"}, "verified before it happened"),
])
def test_a_broken_industry_entry_fails(data, over, expected):
    found = rt.errors(_doc(data, events=[_event(**over)]))
    assert any(expected in e for e in found), found


@pytest.mark.parametrize("over, expected", [
    ({"date": "2026-11"}, "date is not an ISO date"),
    ({"repo": "exosuit"}, "unknown repo"),
    ({"maturity": "shipped"}, "unknown maturity"),
    ({"evidence_paths": []}, "no evidence_paths"),
    ({"commit_sha": "main"}, "is not a hex sha"),
    ({"commit_sha": None}, "needs a commit_sha"),
    ({"maturity": "benchmarked", "commit_sha": None}, "needs a commit_sha"),
    ({"title": ""}, "no title"),
    ({"how_it_differs": ""}, "no how_it_differs"),
])
def test_a_broken_trinity_entry_fails(data, over, expected):
    row = _milestone(**over)
    if over.get("commit_sha", 1) is None:
        row.pop("commit_sha")
    found = rt.errors(_doc(data, milestones=[row]))
    assert any(expected in e for e in found), found


def test_design_only_needs_no_commit(data):
    row = _milestone(maturity="design_only")
    row.pop("commit_sha")
    assert rt.errors(_doc(data, milestones=[row])) == []


@pytest.mark.parametrize("phrase", [
    "Nobody has this", "nobody else has it", "the world's first agent", "a first ever",
    "the first to ship", "before anyone", "no one else", "billions of dollars",
    "1,000+ engineers", "500 developers",
])
def test_an_unprovable_phrase_fails(data, phrase):
    found = rt.errors(_doc(data, milestones=[_milestone(how_it_differs=phrase)]))
    assert any("banned phrase" in e for e in found), found


def test_an_unprovable_phrase_fails_in_the_intro(data):
    doc = _doc(data)
    doc["intro"] = "Nobody has this."
    assert any("banned phrase" in e for e in rt.errors(doc))


def test_entries_out_of_date_order_fail(data):
    events = [_event(date="2025-07-17"), _event()]
    assert "industry_events: not in date order" in rt.errors(_doc(data, events=events))


def test_an_empty_section_fails(data):
    assert any("no industry_events" in e for e in rt.errors(_doc(data, events=[])))


def test_a_policy_without_its_parts_fails(data):
    doc = _doc(data)
    del doc["policy"]["banned_patterns"]
    assert rt.errors(doc) == ["policy: needs repos, maturity and banned_patterns"]


def test_iso_reads_real_dates_only():
    assert rt.iso(date(2024, 10, 22)) == "2024-10-22"
    assert rt.iso("2024-10-22") == "2024-10-22"
    assert [rt.iso(v) for v in ("2024-02-30", "2024-1-2", "", None, "22 Oct 2024")] == [None] * 5


# ---------------------------------------------------------------- render and facts

_FACTS = {"as_of": "2026-12-15", "repos": {
    "jarvis": {"commits": 12144, "first_commit": "c7b9046935", "first_date": "2025-08-13"}}}


def test_the_page_names_what_shipped_before_the_first_commit(data):
    page = rt.render(_doc(data), _FACTS)
    assert "**Already shipped before the first commit:** OpenAI: Operator (2025-01-23)." in page
    assert "**Commits as of 2026-12-15:** JARVIS 12,144." in page


def test_nothing_is_listed_as_earlier_when_it_came_after(data):
    page = rt.render(_doc(data, events=[_event(date="2026-12-14", verified_on="2026-12-15")]), _FACTS)
    assert "Already shipped before" not in page


def test_the_page_carries_each_source_and_status(data):
    page = rt.render(_doc(data), _FACTS)
    assert '"A research preview" https://openai.com/index/introducing-operator/ (read 2026-12-15)' in page
    assert "| 2026-11-15 | JARVIS | Ghost Workspace | `shipped_on_main` · `fcd281a08c` |" in page
    assert "Evidence: `backend/core/ghost_mode.py`." in page


def test_a_stale_page_is_reported(data, tmp_path):
    page = tmp_path / "page.md"
    page.write_text("old\n", encoding="utf-8")
    assert any("stale" in p for p in rt.check(_doc(data), _FACTS, page))
    page.write_text(rt.render(_doc(data), _FACTS), encoding="utf-8")
    assert rt.check(_doc(data), _FACTS, page) == []


def test_an_unreadable_repo_keeps_its_last_facts(data, monkeypatch):
    monkeypatch.setattr(rt, "read_repo", lambda name: None)
    facts = rt.refresh_facts(data, _FACTS)
    assert facts["repos"] == _FACTS["repos"] and facts["kept"] == ["jarvis"]


def test_a_readable_repo_is_refreshed(data, monkeypatch):
    new = {"commits": 1, "first_commit": "abc1234", "first_date": "2025-08-13"}
    monkeypatch.setattr(rt, "read_repo", lambda name: new if name == "jarvis" else None)
    facts = rt.refresh_facts(data, _FACTS)
    assert facts["repos"]["jarvis"] == new and facts["kept"] == []


def test_the_command_line_check_passes_on_the_real_files():
    assert rt.main(["--check"]) == 0


def test_the_command_line_check_fails_on_a_stale_page(monkeypatch, tmp_path):
    page = tmp_path / "page.md"
    page.write_text("old\n", encoding="utf-8")
    monkeypatch.setattr(rt, "PAGE", page)
    assert rt.main(["--check"]) == 1 and page.read_text(encoding="utf-8") == "old\n"


@pytest.mark.parametrize("answer, full", [("false", True), ("true", False), (None, False)])
def test_only_an_unshallow_clone_counts_as_full_history(monkeypatch, answer, full):
    monkeypatch.setattr(rt, "git", lambda repo, *args: answer)
    assert rt.full_history(Path(".")) is full


def test_ancestry_is_skipped_without_the_history(data, monkeypatch):
    monkeypatch.setattr(rt, "full_history", lambda repo: False)
    with pytest.raises(pytest.skip.Exception):
        test_every_commit_is_on_this_history(data, {"repos": {}})


def test_compact_and_partial_dates_are_not_iso():
    assert [rt.iso(v) for v in ("20241022", "2024-10")] == [None, None]


def test_a_quote_read_on_the_day_it_happened_is_fine(data):
    row = _event(date="2026-12-14", verified_on="2026-12-14")
    assert rt.errors(_doc(data, events=[row])) == []


def test_a_sha_with_trailing_text_fails(data):
    found = rt.errors(_doc(data, milestones=[_milestone(commit_sha="fcd281a08c-dirty")]))
    assert any("is not a hex sha" in e for e in found), found


def test_an_event_on_the_start_day_is_not_earlier(data):
    page = rt.render(_doc(data, events=[_event(date="2025-08-13")]), _FACTS)
    assert "Already shipped before" not in page


def test_git_says_nothing_where_there_is_no_repo(tmp_path):
    assert rt.git(tmp_path, "rev-parse", "HEAD") is None


def test_the_oldest_root_is_the_first_commit(monkeypatch):
    answers = {"--is-shallow-repository": "false", "--count": "5",
               "--max-parents=0": "2025-11-08 bbb2222\n2025-08-13 aaa1111"}
    fake = lambda repo, *args: next(v for k, v in answers.items() if k in args)
    monkeypatch.setattr(rt, "git", fake)
    first = rt.read_repo("jarvis")
    assert first == {"commits": 5, "first_commit": "aaa1111", "first_date": "2025-08-13"}
