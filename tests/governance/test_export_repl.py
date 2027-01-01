"""``/export``: what the event spine still holds, as one redacted markdown file.

Checklist row 10 (2026-12-09): "redacted markdown generated from the event
spine". Held here against a real ring in a temporary folder, with harmless
events: the verb answers only to its own name; the file says who, what, when
and how each operation ended; every sentence and every line goes through the
project's one redactor first, and a redactor that cannot scrub means no file;
the file is private, never replaces an earlier export, and nothing else is
written anywhere.
"""
from __future__ import annotations

import calendar
import os
import stat
import threading

import pytest

from backend.core import event_spine as es, policy_file, state_dirs
from backend.core.ouroboros.governance import export_repl as ex
from backend.core.redaction import egress_redactor
from backend.core.redaction.egress_redactor import REDACTED, RedactionReport
from tests.support import fake_credentials as fake

NOW = float(calendar.timegm((2026, 12, 27, 10, 0, 0)))
NAME = "ov-export-20261227T100000Z"
COMMIT = "a1b2c3d4e5f6"
# A value a rule that reads from a line's start takes for a credential, built here from pieces.
AT_LINE_START = "".join(("DEPLOY_", "TOKEN", "=", "plain", "words"))


def _ev(n, kind, say, ref=None, who="O+V", refs=(), **data):
    event = {"at": NOW - 60 + n, "role": "ov", "kind": kind, "who": who, "say": say}
    if ref:
        event["id"] = ref
    if refs:
        event["refs"] = list(refs)
    if data:
        event["data"] = data
    return event


SESSION = [
    _ev(1, "op.started", "fix the stall", "o-1", who="Body", op_id="op-1"),
    _ev(2, "backlog.filed", "tidy the logs", who="Backlog"),
    _ev(3, "op.phase", "generate", "o-1", phase="GENERATE"),
    _ev(4, "op.completed", "landed", "o-1", outcome="landed", commit=COMMIT),
    _ev(5, "op.started", "look again", "o-2", who="Sight"),
    _ev(6, "turn.settled", "turn answered in 0.9s", "v-1", who="JARVIS"),
    _ev(7, "backlog.taken", "tidy the logs", refs=["o-2"]),
]

EXPECTED = """\
# O+V event export

- written 2026-12-27 10:00:00Z; times are UTC
- 7 events, numbered 1 to 7, oldest first in each section
- every line went through the redactor before it was written

## o-1

```text
o-1 · Body · fix the stall
outcome: landed a1b2c3d4e5
2026-12-27 09:59:01Z · op.started · Body · o-1 fix the stall
2026-12-27 09:59:03Z · op.phase · O+V · o-1 generate
2026-12-27 09:59:04Z · op.completed · O+V · o-1 landed
```

## o-2

```text
o-2 · Sight · look again
outcome: no ending among the kept events
2026-12-27 09:59:05Z · op.started · Sight · o-2 look again
2026-12-27 09:59:07Z · backlog.taken · O+V · tidy the logs · o-2
```

## Events about no operation

```text
2026-12-27 09:59:02Z · backlog.filed · Backlog · tidy the logs
2026-12-27 09:59:06Z · turn.settled · JARVIS · v-1 turn answered in 0.9s
```
"""


def _ring(folder, events, **changes):
    found = es.parse({**policy_file.section("event_spine"), **changes})
    assert found is not None
    ring = es.Ring(folder, found)
    for event in events:
        ring.append([event])
    return ring


def _exported(tmp_path, events, **ring):
    out = tmp_path / "out" / "exports"
    return ex.write_export(_ring(tmp_path / "spine", events, **ring), out, clock=lambda: NOW), out


def _text(out):
    (path,) = out.iterdir()
    return path.read_text(encoding="utf-8")


@pytest.fixture
def plain(monkeypatch):
    """The redactor's seam, passing text through: for the tests about the document itself."""
    monkeypatch.setattr(ex, "_load_redactor", lambda: lambda text: (text, RedactionReport()))


# -- the verb -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", ["/exporter", "/expand o-1", "exports", "/ export", "", "   "])
async def test_a_line_for_another_verb_is_not_matched(line, monkeypatch):
    monkeypatch.setattr(ex, "write_export", lambda: pytest.fail("another verb's line wrote an export"))
    result = await ex.dispatch_export_command(line)
    assert (result.matched, result.ok, result.text) == (False, False, "")


@pytest.mark.parametrize("line", ["/export help", "export ?", "/EXPORT help"])
async def test_help_says_what_it_does_and_writes_nothing(line, monkeypatch):
    monkeypatch.setattr(ex, "write_export", lambda: pytest.fail("help wrote an export"))
    result = await ex.dispatch_export_command(line)
    assert result.matched and result.ok and "redactor" in result.text and "/export help" in result.text


async def test_an_argument_it_does_not_know_is_refused(monkeypatch):
    monkeypatch.setattr(ex, "write_export", lambda: pytest.fail("a refused line wrote an export"))
    result = await ex.dispatch_export_command("/export everything")
    assert result.matched and not result.ok and "usage" in result.text


async def test_the_bare_verb_runs_the_core_off_the_event_loop(monkeypatch):
    ran_on = []
    monkeypatch.setattr(ex, "write_export", lambda: ran_on.append(threading.current_thread())
                        or ex.ExportDispatchResult(True, "written"))
    result = await ex.dispatch_export_command("/export")
    assert result.text == "written" and ran_on[0] is not threading.current_thread()


def test_the_palette_has_its_description():
    assert set(ex.__verb_help__) == {"export"} and "redacted" in ex.__verb_help__["export"]


# -- the document ---------------------------------------------------------------------------------------

def test_a_ring_becomes_the_expected_markdown(tmp_path, plain):
    result, out = _exported(tmp_path, SESSION)
    (path,) = out.iterdir()
    assert path.read_text(encoding="utf-8") == EXPECTED
    assert result.ok and path.name == NAME + ".md" and f"wrote 7 events to {path}" in result.text


@pytest.mark.parametrize("kind, data, said", [
    ("op.failed", {"reason": "tests red"}, "outcome: failed, no code written · tests red"),
    ("op.cancelled", {}, "outcome: failed, no code written · no reason was recorded"),
    ("op.completed", {"outcome": "vetoed", "rung": "gate", "reason": "too large"},
     "outcome: not allowed in gate · too large"),
])
def test_an_ending_is_worded_as_the_cockpit_words_it(tmp_path, plain, kind, data, said):
    events = [_ev(1, "op.started", "fix it", "o-3", who="Body"), _ev(2, kind, "ended", "o-3", **data)]
    _, out = _exported(tmp_path, events)
    assert said in _text(out).splitlines()


def test_an_operation_only_referred_to_says_its_own_events_are_not_kept(tmp_path, plain):
    _, out = _exported(tmp_path, [_ev(1, "backlog.taken", "tidy the logs", refs=["o-9"])])
    lines = _text(out).splitlines()
    assert "## o-9" in lines and "o-9 · none of its own events is among those kept" in lines


def test_an_events_text_stays_one_line_inside_its_fence(tmp_path, plain):
    _, out = _exported(tmp_path, [_ev(1, "backlog.filed", "first\n```\n# second", who="```")])
    lines = _text(out).splitlines()
    assert lines.count("```") == 1 and lines[-1] == "```" and lines[-2].endswith("· ``` · first ``` # second")


def test_events_the_ring_let_go_are_counted_in_the_file(tmp_path, plain):
    events = [_ev(n, "op.phase", f"step {n}", "o-1") for n in range(1, 6)]
    result, out = _exported(tmp_path, events, max_events=2, segment_events=1)
    lines = _text(out).splitlines()
    assert "- 2 events, numbered 4 to 5, oldest first in each section" in lines
    assert any(line.startswith("- 3 events not shown") for line in lines) and "3 not shown" in result.text


def test_an_empty_ring_writes_nothing_and_says_so(tmp_path, plain):
    result, out = _exported(tmp_path, [])
    assert result.ok and "holds no events" in result.text and not out.exists()


class _Growing:
    """A ring written while it is read: every read finds one more event."""

    def __init__(self):
        self.reads = 0

    def last_seq(self):
        return 2

    def read(self, after=0, limit=None):
        self.reads += 1
        return es.Batch((dict(_ev(1, "op.phase", "step", "o-1"), seq=after + 1),), 0, after + 1)


def test_a_ring_still_being_written_is_read_to_where_it_stood(tmp_path, plain):
    ring = _Growing()
    result = ex.write_export(ring, tmp_path / "exports", clock=lambda: NOW)
    assert result.ok and ring.reads == 2 and "wrote 2 events" in result.text


# -- the redactor ---------------------------------------------------------------------------------------

def test_the_redactor_is_the_projects_one_reading_text_as_said(monkeypatch):
    asked = []
    monkeypatch.setattr(egress_redactor, "redact_text",
                        lambda text, **how: asked.append((text, how)) or (text, RedactionReport()))
    assert ex._load_redactor()("hello")[0] == "hello" and asked == [("hello", {"spoken": True})]


@pytest.mark.parametrize("say, secret", [("push with " + fake.GITHUB_TOKEN, fake.GITHUB_TOKEN),
                                         (AT_LINE_START, "plainwords")])
def test_a_secret_in_an_event_is_not_in_the_file(tmp_path, say, secret):
    result, out = _exported(tmp_path, [_ev(1, "backlog.filed", say)])
    text = _text(out)
    assert result.ok and secret not in text and REDACTED in text and "redaction" in result.text


def _raises(text):
    raise RuntimeError("the redactor broke")


def _drops(text):
    return "", RedactionReport(dropped=True, reason="spoken tier")


def _gives_no_text(text):
    return None, RedactionReport()


@pytest.mark.parametrize("loaded", [None, _raises, _drops, _gives_no_text])
def test_a_redactor_that_cannot_scrub_means_nothing_is_written(tmp_path, monkeypatch, loaded):
    monkeypatch.setattr(ex, "_load_redactor", lambda: loaded)
    result, out = _exported(tmp_path, SESSION)
    assert not result.ok and "redactor" in result.text and "nothing was written" in result.text
    assert not out.exists()


def test_a_line_the_redactor_drops_late_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "_load_redactor", lambda: lambda text: _drops(text) if text.startswith("#") else
                        (text, RedactionReport()))
    result, out = _exported(tmp_path, SESSION)
    assert not result.ok and "nothing was written" in result.text and not out.exists()


# -- the file -------------------------------------------------------------------------------------------

def test_the_file_and_its_folder_are_the_owners_alone(tmp_path, plain):
    _, out = _exported(tmp_path, SESSION)
    (path,) = out.iterdir()
    assert state_dirs.owned_privately(path.stat())
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(out.stat().st_mode) == 0o700


def test_a_second_export_in_the_same_second_keeps_the_first(tmp_path, plain):
    ring, out = _ring(tmp_path / "spine", SESSION), tmp_path / "exports"
    first = ex.write_export(ring, out, clock=lambda: NOW)
    kept = (out / (NAME + ".md")).read_bytes()
    ring.append([_ev(8, "op.phase", "verify", "o-2")])
    second = ex.write_export(ring, out, clock=lambda: NOW)
    assert first.ok and second.ok and sorted(p.name for p in out.iterdir()) == [NAME + ".md", NAME + "_2.md"]
    assert (out / (NAME + ".md")).read_bytes() == kept and b"verify" in (out / (NAME + "_2.md")).read_bytes()


def _tree(root):
    return {str(p.relative_to(root)): p.stat().st_size if p.is_file() else None for p in root.rglob("*")}


def test_nothing_is_written_outside_the_given_folder(tmp_path, plain, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    ring = _ring(tmp_path / "spine", SESSION)
    before = _tree(tmp_path)
    result = ex.write_export(ring, tmp_path / "exports", clock=lambda: NOW)
    after = _tree(tmp_path)
    assert result.ok and set(after) - set(before) == {"exports", os.path.join("exports", NAME + ".md")}
    assert {name: after[name] for name in before} == before


def test_a_write_that_fails_leaves_no_file(tmp_path, plain, monkeypatch):
    from backend.core.ouroboros.governance import durable_io

    def full(path, text, **how):
        raise OSError("no space left")
    monkeypatch.setattr(durable_io, "atomic_write_text", full)
    result, out = _exported(tmp_path, SESSION)
    assert not result.ok and "OSError" in result.text and list(out.iterdir()) == []


async def test_the_verb_exports_this_machines_ring_into_the_state_folder(plain):
    es.Ring(es.directory(), es.settings()).append(SESSION)
    result = await ex.dispatch_export_command("/export")
    written = sorted((state_dirs.get().data_dir / ex.FOLDER).glob(ex.PREFIX + "*" + ex.SUFFIX))
    assert result.ok and written and str(written[-1]) in result.text
    assert "o-1 · Body · fix the stall" in written[-1].read_text(encoding="utf-8").splitlines()
