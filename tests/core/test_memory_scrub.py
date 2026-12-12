"""The memory file and the logs scrubbed again under rules 4, deliberately (memory_scrub).

A file as an older scrubber kept it -- secrets the old rules saw in every
table, plus secrets said in WORDS that only rules 4 sees -- is looked at
(counts and ids, nothing changed), then backed up owner-only, scrubbed,
compacted and checked; and a scrubber whose policy cannot be read touches
neither the store nor the logs (it would have emptied them).
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
import types

import pytest

from backend.core import log_scrub, memory_scrub, voice_memory as vm
from backend.core.ouroboros.governance import spoken_secrets as ss
from backend.core.ouroboros.governance.egress_redactor import REDACTED as R
from tests.core.test_memory_keeps_no_secrets import SECRETS, _an_old_file, bytes_of, sql

WORD_SECRETS = (b"Blue Harbor", b"Silver Moon", b"apple banana cherry")


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "logs"))
    (tmp_path / "logs").mkdir()
    p = tmp_path / "mem" / "memory.db"
    _an_old_file(p)
    db = sqlite3.connect(str(p))
    now = time.time()
    for n, (request, reply) in enumerate((("the door code is Blue Harbor", "Noted."),
                                          ("my PIN is Silver Moon", "Got it."),
                                          ("my seed phrase is apple banana cherry", "Kept safe."))):
        text = f"user: {request}\nJARVIS: {reply}"
        db.execute("INSERT INTO turns(at, request, reply, actions, text) VALUES (?, ?, ?, '[]', ?)",
                   (now - 100 + n, request, reply, text))
        db.execute("INSERT INTO memory_text(text, kind, ref) SELECT ?, 'turn', max(id) FROM turns", (text,))
    db.commit()
    db.close()
    return p


@pytest.fixture
def nobody_holds_it(monkeypatch):
    monkeypatch.setattr(memory_scrub, "holders", lambda _path: [])


@pytest.fixture
def hashing(monkeypatch):
    """The store's embedder for the apply: the stdlib one (no model is loaded)."""
    from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder
    embedder = _StdlibHashingEmbedder()
    real = vm.VoiceMemory

    def store(path, **kw):
        return real(path, embed=embedder.embed, model="hashing")
    monkeypatch.setattr(vm, "VoiceMemory", store)
    return store


def all_secrets():
    return SECRETS + WORD_SECRETS


# ------------------------------------------------------------------ the look
def test_the_look_says_what_would_change_and_changes_nothing(path, capsys):
    def data():                                                           # the file and its log (a reader
        wal = path.with_name(path.name + "-wal")                          # updates the -shm index, never these)
        return path.read_bytes(), wal.read_bytes() if wal.exists() else b""
    before = data()
    stats = memory_scrub.preview(path)
    assert data() == before                                               # read only
    assert stats["rules"] == ss.RULES_VERSION and stats["scrubbed_with"] is None
    assert stats["turns"] == 7 and stats["turns_changed"] == 5
    assert stats["turn_ids"] == [2, 4, 5, 6, 7]                           # the old secrets, and the three in words
    assert stats["activity_ids"] == [2] and stats["fact_ids"] == [2] and stats["plans_dropped"] == 1
    assert memory_scrub.main(["--path", str(path)]) == 0
    printed = capsys.readouterr().out
    assert "would change" in printed and "ids [2, 4, 5, 6, 7]" in printed
    assert printed.splitlines()[-1] == "logs: 0 file(s), 0 line(s) would change"
    assert not any(secret.decode() in printed for secret in all_secrets())   # never a word of what they hold
    assert sorted(p.name for p in path.parent.iterdir()) == ["memory.db", "memory.db-shm", "memory.db-wal"] or \
        sorted(p.name for p in path.parent.iterdir()) == ["memory.db"]      # no copy written


# ------------------------------------------------------------------ the apply
def test_the_apply_backs_up_scrubs_compacts_checks_and_drops_the_backup(path, nobody_holds_it, hashing, capsys):
    assert memory_scrub.main(["--apply", "--path", str(path)]) == 0
    printed = capsys.readouterr().out
    assert "integrity ok" in printed and "backup removed" in printed
    raw = bytes_of(path)
    assert [s for s in all_secrets() if s in raw] == []                   # rows, word index, log, free pages
    assert sql(path, "SELECT request FROM turns WHERE id IN (5, 6, 7) ORDER BY id") == [
        (f"the door code is {R}",), (f"my PIN is {R}",), (f"my seed phrase is {R}",)]
    assert sql(path, "PRAGMA integrity_check") == [("ok",)]
    assert memory_scrub.verify(path)["ok"]
    assert not path.with_name("memory.db.pre-scrub.bak").exists()
    assert all(s.decode() not in c0 for (c0,) in sql(path, "SELECT c0 FROM memory_text_content")
               for s in all_secrets())


def test_a_kept_backup_is_owner_only_and_holds_the_file_as_it_was(path, nobody_holds_it, hashing):
    stats = memory_scrub.apply(path, keep_backup=True)
    saved = path.with_name("memory.db.pre-scrub.bak")
    assert stats["backup"] == str(saved) and (saved.stat().st_mode & 0o777) == 0o600
    assert sql(saved, "SELECT request FROM turns WHERE id = 5") == [("the door code is Blue Harbor",)]
    assert stats["turns_changed"] == 5 and stats["integrity"] == "ok"


def test_a_file_already_scrubbed_under_these_rules_has_nothing_to_do(path, nobody_holds_it, hashing):
    memory_scrub.apply(path)
    again = memory_scrub.apply(path)
    assert again["turns_changed"] == 0 and again["ok"]


def test_the_apply_refuses_while_the_file_is_open_or_that_cannot_be_asked(path, monkeypatch):
    monkeypatch.setattr(memory_scrub, "holders", lambda _p: [4242])
    with pytest.raises(RuntimeError, match="4242"):
        memory_scrub.apply(path)
    monkeypatch.setattr(memory_scrub, "holders", lambda _p: None)
    with pytest.raises(RuntimeError, match="cannot be asked"):
        memory_scrub.apply(path)
    assert not path.with_name("memory.db.pre-scrub.bak").exists()           # refused before any copy
    assert sql(path, "SELECT request FROM turns WHERE id = 5") == [("the door code is Blue Harbor",)]


def test_a_scrub_that_fails_keeps_the_backup_and_says_where(path, nobody_holds_it, monkeypatch):
    async def broken(_path):
        raise sqlite3.DatabaseError("disk I/O error")
    monkeypatch.setattr(memory_scrub, "_open_and_close", broken)
    with pytest.raises(RuntimeError, match="backup is kept at .*pre-scrub.bak"):
        memory_scrub.apply(path)
    assert path.with_name("memory.db.pre-scrub.bak").exists()


def test_a_scrub_that_does_not_check_out_keeps_the_backup(path, nobody_holds_it, hashing, monkeypatch):
    monkeypatch.setattr(memory_scrub, "verify", lambda _p: {"ok": False, "integrity": "row 3 missing"})
    with pytest.raises(RuntimeError, match="did not check out"):
        memory_scrub.apply(path)
    assert path.with_name("memory.db.pre-scrub.bak").exists()


def test_a_backup_is_never_written_over(path, nobody_holds_it):
    path.with_name("memory.db.pre-scrub.bak").write_text("an earlier one")
    with pytest.raises(FileExistsError):
        memory_scrub.backup(path)


def test_verify_reads_the_files_own_marks(path, nobody_holds_it, hashing):
    assert not memory_scrub.verify(path)["ok"]                            # never scrubbed under these rules
    memory_scrub.apply(path)
    checked = memory_scrub.verify(path)
    assert checked == {"ok": True, "scrubbed_with": ss.RULES_VERSION, "compacted_after": ss.RULES_VERSION,
                       "integrity": "ok"}


def test_holders_asks_lsof_and_leaves_out_this_process(path, monkeypatch):
    import os
    import subprocess
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return types.SimpleNamespace(returncode=0, stdout=f"{os.getpid()}\n777\n")
    monkeypatch.setattr(subprocess, "run", run)
    assert memory_scrub.holders(path) == [777]
    assert calls[0][:3] == ["lsof", "-t", "--"] and str(path) in calls[0]
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: types.SimpleNamespace(returncode=1, stdout=""))
    assert memory_scrub.holders(path) == []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: types.SimpleNamespace(returncode=2, stdout=""))
    assert memory_scrub.holders(path) is None

    def missing(argv, **kw):
        raise FileNotFoundError("lsof")
    monkeypatch.setattr(subprocess, "run", missing)
    assert memory_scrub.holders(path) is None


def test_the_command_says_when_there_is_no_file_or_it_may_not_be_done(tmp_path, path, monkeypatch, capsys):
    assert memory_scrub.main(["--path", str(tmp_path / "nothing.db")]) == 1
    monkeypatch.setattr(memory_scrub, "holders", lambda _p: [99])
    assert memory_scrub.main(["--apply", "--path", str(path)]) == 2
    assert "not done" in capsys.readouterr().out


def test_the_logs_are_rewritten_with_the_store_keeping_their_mode(path, nobody_holds_it, hashing, tmp_path):
    log = tmp_path / "logs" / "supervisor-20261125-101010.log"
    log.write_text("you: the door code is Blue Harbor\nfine\n", encoding="utf-8")
    log.chmod(0o600)
    assert memory_scrub.main(["--path", str(path)]) == 0
    assert "Blue Harbor" in log.read_text()                               # a look changes nothing
    assert memory_scrub.main(["--apply", "--path", str(path)]) == 0
    assert log.read_text() == f"you: the door code is {R}\nfine\n" and (log.stat().st_mode & 0o777) == 0o600


# ------------------------------------------------------------------ a broken policy empties nothing
def broken_policy(monkeypatch):
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: {} if name == "egress" else real(name))


def test_a_store_is_not_rescrubbed_under_a_policy_that_cannot_be_read(path, monkeypatch):
    broken_policy(monkeypatch)
    from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder
    embedder = _StdlibHashingEmbedder()

    async def open_once():
        memory = vm.VoiceMemory(path, embed=embedder.embed, model="hashing")
        await memory._run(memory._conn)
        marks = (memory.last_scrub, await memory.meta(vm.SCRUBBED_WITH))
        await memory.close()
        return marks
    assert asyncio.run(open_once()) == (None, None)
    # Every row as it was -- not emptied by a scrubber that would drop every text.
    assert sql(path, "SELECT request FROM turns WHERE id = 5") == [("the door code is Blue Harbor",)]
    assert sql(path, "SELECT count(*) FROM turns WHERE request = ''") == [(0,)]
    with pytest.raises(ss.SpokenPolicyError):
        memory_scrub.preview(path)
    with pytest.raises(ss.SpokenPolicyError):
        memory_scrub.apply(path)


def test_the_logs_are_not_read_under_a_policy_that_cannot_be_read(tmp_path, monkeypatch, capsys):
    log = tmp_path / "logs" / "supervisor-20261125-101010.log"
    log.parent.mkdir(exist_ok=True)
    log.write_text("you: my pin is 4391\nfine\n", encoding="utf-8")
    broken_policy(monkeypatch)
    with pytest.raises(ss.SpokenPolicyError):
        log_scrub.scrub([log], apply=True)
    assert log_scrub.main(["--apply", str(log)]) == 2
    assert "nothing read" in capsys.readouterr().out
    assert log.read_text() == "you: my pin is 4391\nfine\n"                # untouched, not emptied


# ------------------------------------------------------------------ edges (pinned by mutation testing)
def test_the_look_writes_nothing_anywhere(path, tmp_path, monkeypatch):
    """Its copy is in memory: no file appears beside the store, or where it runs."""
    here = tmp_path / "cwd"
    here.mkdir()
    monkeypatch.chdir(here)
    beside = sorted(p.name for p in path.parent.iterdir())
    stats = memory_scrub.preview(path)
    assert list(here.iterdir()) == [] and sorted(p.name for p in path.parent.iterdir()) == beside
    assert stats["secrets"] == 10                                         # as the store counts them (pinned)


def test_the_look_says_the_rules_a_scrubbed_file_was_kept_under(path, nobody_holds_it, hashing):
    memory_scrub.apply(path)
    looked = memory_scrub.preview(path)
    assert looked["scrubbed_with"] == ss.RULES_VERSION and looked["turns_changed"] == 0


def test_a_scrub_with_nothing_to_do_reports_every_count_as_none(path, nobody_holds_it, hashing):
    first = memory_scrub.apply(path)
    again = memory_scrub.apply(path)
    counted = {k for k in first if k.endswith(("_ids", "_changed", "_forgotten", "_dropped")) or k in (
        "turns", "activities", "facts", "plans", "secrets")} - {"turns_marked"}
    assert counted <= set(again)
    assert all(again[k] in (0, []) for k in counted)
    assert memory_scrub._NOTHING == {k: [] if k.endswith("_ids") else 0 for k in memory_scrub._NOTHING}


def test_the_backup_is_owner_only_before_a_byte_is_in_it(path, monkeypatch):
    import os
    import sqlite3 as real
    seen = []
    connect = real.connect

    def watching(target, *a, **kw):
        if str(target).endswith(".pre-scrub.bak"):
            seen.append(os.stat(target).st_mode & 0o777)
        return connect(target, *a, **kw)
    monkeypatch.setattr(vm.sqlite3, "connect", watching)
    before = len(os.listdir("/dev/fd"))
    memory_scrub.backup(path)
    assert seen == [0o600] and len(os.listdir("/dev/fd")) == before       # and no descriptor left open


def test_holders_asks_about_the_file_and_its_log_by_their_names(path, monkeypatch):
    import subprocess
    seen = []

    def run(argv, **kw):
        seen.append((argv, kw))
        return types.SimpleNamespace(returncode=1, stdout="")
    monkeypatch.setattr(subprocess, "run", run)
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).touch()
    memory_scrub.holders(path)
    argv, kw = seen[0]
    assert argv[3:] == [str(path), f"{path}-wal", f"{path}-shm"]
    assert kw["capture_output"] is True and kw["text"] is True and kw["check"] is False
    assert kw["timeout"] == memory_scrub._LSOF_TIMEOUT_S


def test_the_command_says_what_it_did_line_by_line(path, nobody_holds_it, hashing, tmp_path, capsys):
    log = tmp_path / "logs" / "supervisor-20261125-101010.log"
    log.write_text("you: my pin is 4391\n", encoding="utf-8")
    assert memory_scrub.main(["--apply", "--keep-backup", "--path", str(path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"{path}: scrubbed"
    assert out[1].startswith("  turns ") and out[5].startswith("  secrets ")
    assert "backup kept at" in out[6] and out[7] == "logs: 1 file(s), 1 line(s) rewritten"


def test_the_command_says_no_file_and_fails_on_a_log_it_could_not_scrub(tmp_path, path, monkeypatch, capsys):
    assert memory_scrub.main(["--path", str(tmp_path / "nothing.db")]) == 1
    assert capsys.readouterr().out == f"no memory file at {tmp_path / 'nothing.db'}\n"
    bad = log_scrub.Scrubbed(tmp_path / "x.log", error="PermissionError: denied")
    monkeypatch.setattr(log_scrub, "scrub", lambda apply=False: [bad])
    assert memory_scrub.main(["--path", str(path)]) == 1
    assert "x.log: PermissionError: denied" in capsys.readouterr().out


def test_it_runs_as_a_module(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    done = subprocess.run([sys.executable, "-m", "backend.core.memory_scrub", "--path", str(tmp_path / "none.db")],
                          cwd=root, capture_output=True, text=True, timeout=120)
    assert done.returncode == 1 and "no memory file" in done.stdout
