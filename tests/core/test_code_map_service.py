"""The code map's program and its client, against real processes over a small repository."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil
import pytest

from backend.core import helper_program as hp, policy_file, state_dirs
from backend.core.helper_link import Helper, Pace
from backend.core.code_map import client, plain, policy, refresh, service, store

posix = pytest.mark.skipif(sys.platform == "win32", reason="no helper programs there yet")


def _raw(**changed):
    return {**dict(policy_file.section("oracle")), "query_timeout_ms": 15000, "start_timeout_s": 15, **changed}


@pytest.fixture
def root(tmp_path):
    top = tmp_path / "repo"
    top.mkdir()
    subprocess.run(["git", "init", "-q", str(top)], check=True, timeout=60)
    (top / "a.py").write_text("def one():\n    return two()\n\n\ndef two():\n    return 2\n", encoding="utf-8")
    (top / "b.py").write_text("import a\n\n\ndef three():\n    a.one()\n", encoding="utf-8")
    return top


@pytest.fixture
def home():
    """A short path: a local socket's may not be long."""
    made = Path(tempfile.mkdtemp(prefix="cm", dir=None if sys.platform == "win32" else "/tmp")).resolve()
    yield made
    for proc in _programs(made):
        proc.kill()
    shutil.rmtree(made, ignore_errors=True)


async def _yes():
    return True, "fits"


def _programs(home, which=""):
    return [p for p in psutil.process_iter(["cmdline"])
            if f"backend.core.code_map.{which}" in " ".join(p.info["cmdline"] or []) and str(home) in " ".join(p.info["cmdline"])]


@pytest.fixture
def code(root, home):
    how = policy.parse(_raw())
    command = [sys.executable, "-m", "backend.core.code_map.service", "--dir", str(home), "--db", str(home / "map.db"),
               "--root", str(root)]
    made = client.CodeMap(root, how, Helper(Pace(how.link, how.restart, 15.0, how.terms), where=lambda: (home, command),
                                            admit=_yes))
    yield made
    made.close()


async def _by_map(ask, limit_s=20.0):
    """The first answer of the map's own (until then the files are searched)."""
    end = time.monotonic() + limit_s
    while True:
        found = await ask()
        if found.by == client.MAP and not found.behind:
            return found
        assert time.monotonic() < end, "the map never answered"
        await asyncio.sleep(0.02)


@posix
def test_every_question_has_the_maps_answer(code):
    async def go():
        first = await code.find_symbols(["one"])
        assert [r["name"] for r in first.rows] == ["a.one"], "answered while the map is made, too"
        found = await _by_map(lambda: code.find_symbols(["one"]))
        assert found.rows == [{"name": "a.one", "kind": "function", "path": "a.py", "line": 1, "end_line": 2, "doc": ""}]
        assert [(r["name"], r["sure"]) for r in (await code.callers_of("a.one")).rows] == [("b.three", True)]
        assert [r["name"] for r in (await code.callees_of("a.one")).rows] == ["a.two"]
        assert (await code.impact_radius(["a.py"], 3)).rows == [{"path": "b.py", "hops": 1}]
        assert [r["name"] for r in (await code.search("three")).rows] == ["b.three"]
        short = await code.find_symbols(["one", "two"], 1)
        assert short.cut and len(short.rows) == 1 and short.by == client.MAP
    asyncio.run(go())


@posix
def test_what_changed_is_read_again_and_it_all_ends_with_who_asked(code, root, home):
    async def go():
        await _by_map(lambda: code.find_symbols(["one"]))
        (root / "a.py").write_text("def renamed():\n    pass\n", encoding="utf-8")
        await code.changed()
        end = time.monotonic() + 15
        while not (found := await code.find_symbols(["renamed"])).rows or found.behind:
            assert time.monotonic() < end
            await asyncio.sleep(0.02)
        assert found.by == client.MAP and (await code.find_symbols(["one"])).rows == []
    asyncio.run(go())
    assert _programs(home, "service") and not _programs(home, "refresh"), "the reader is gone when it is done"
    code.close()
    assert not _programs(home) and not list(home.rglob("*.sock"))


@posix
def test_killed_in_the_middle_it_comes_back_with_what_it_had(code, home):
    async def go():
        await _by_map(lambda: code.find_symbols(["one"]))
        for proc in _programs(home, "service"):
            os.kill(proc.pid, signal.SIGKILL)
        return await _by_map(lambda: code.find_symbols(["one"]))
    assert [r["name"] for r in asyncio.run(go()).rows] == ["a.one"]


def test_without_a_map_every_question_is_answered_from_the_text(root):
    async def go():
        code = client.CodeMap(root, None)
        code.prewarm(), code.close()
        await code.changed()
        return [await code.find_symbols(["one"]), await code.callers_of("a.one"), await code.callees_of("a.one"),
                await code.search("three", 1), await code.impact_radius(["a.py"], 2)]
    found = asyncio.run(go())
    assert {f.by for f in found} == {client.TEXT} and [len(f.rows) for f in found] == [1, 1, 0, 1, 1]
    assert [f.cut for f in found] == [False, False, True, False, True]


def test_asking_for_nothing_is_an_answer_and_starts_nothing(root):
    class Never:
        async def ask_async(self, *_args):
            raise AssertionError("asked")
    code = client.CodeMap(root, policy.parse(_raw()), Never())
    assert asyncio.run(code.find_symbols([])) == client.Found([], False, client.MAP)
    assert asyncio.run(code.search("")).rows == [] == asyncio.run(code.impact_radius([], 2)).rows


@pytest.mark.parametrize("asked, most", [(None, 7), (3, 3), (99, 7)])
def test_the_text_search_keeps_to_the_same_cap(root, monkeypatch, asked, most):
    seen = []
    monkeypatch.setattr(plain, "find_symbols", lambda top, names, limit: seen.append((top, names, limit)) or store.Answer([], False))

    class Away:
        async def ask_async(self, *_args):
            raise client.Unavailable("no room")
    asyncio.run(client.CodeMap(root, policy.parse(_raw(max_nodes_per_query=7)), Away()).find_symbols(["x"], asked))
    assert seen == [(root, ["x"], most)]


def test_who_asks_reaches_the_program_with_the_policys_patience(root):
    said = []

    class Away:
        def prewarm(self): said.append("prewarm")
        def close(self): said.append("close")
        async def ask_async(self, wanted, limit_s): said.append((wanted, limit_s)); raise client.Unavailable("away")
    code = client.CodeMap(root, policy.parse(_raw(query_timeout_ms=1500)), Away())
    code.prewarm(), asyncio.run(code.changed()), code.close()
    assert said == ["prewarm", ({"question": "refresh"}, 1.5), "close"]
    how = policy.parse(_raw())
    made = client.CodeMap(root, how)._helper
    assert made._pace == Pace(how.link, how.restart, how.numbers["start_timeout_s"], how.terms)
    assert made._where() == client.place(root)


def test_each_repository_has_a_place_of_its_own(root, tmp_path):
    (folder, command), (other, _) = client.place(root), client.place(tmp_path)
    dirs = state_dirs.get()
    assert folder != other and folder.parent == dirs.runtime_dir / "code_map" and not folder.exists()
    asked = service._asked(command[3:])
    assert (asked.dir, asked.root) == (folder, root) and dirs.cache_dir in asked.db.parents and asked.db.parent.is_dir()
    assert command[:3] == [sys.executable, "-m", "backend.core.code_map.service"]


def test_one_map_for_one_repository(root, tmp_path):
    assert client.code_map(root) is client.code_map(root / ".." / "repo") is not client.code_map(tmp_path)


class _Reading:
    busy, trouble = False, ""
    def __init__(self): self.asked = self.closed = 0
    def wanted(self): self.asked += 1
    async def close(self): self.closed += 1


def _asked(db, wanted, reading=None, **changed):
    async def go():
        made = service.CodeMap(db, policy.parse(_raw(**changed)), reading or _Reading())
        try:
            return await made.answer(wanted)
        finally:
            await made.close()
    return asyncio.run(go())


@pytest.fixture
def db(root, tmp_path):
    how = policy.parse(_raw())
    with store.Writer(tmp_path / "map.db", how.limits) as writer:
        refresh.refresh(root, writer, how.bounds, lambda: None)
    return tmp_path / "map.db"


@pytest.mark.parametrize("wanted, why", [
    ({"question": "drop"}, "no such question"), ({}, "no such question"), ({"question": "whole"}, "no such question"),
    ({"question": "callers_of"}, "a name must be a text"), ({"question": "callers_of", "name": ""}, "a name must be a text"),
    ({"question": "find_symbols", "names": "one"}, "a list of texts"), ({"question": "find_symbols", "names": []}, "a list of texts"),
    ({"question": "find_symbols", "names": ["a", 1]}, "a list of texts"), ({"question": "find_symbols", "names": [""]}, "a list of texts"),
    ({"question": "search", "words": "a", "limit": 0}, "above zero"), ({"question": "search", "words": "a", "limit": True}, "above zero"),
    ({"question": "impact_radius", "paths": ["a.py"], "max_hops": "2"}, "above zero")])
def test_a_question_that_cannot_be_answered_says_why(db, wanted, why):
    with pytest.raises(hp.Unfit, match=why):
        _asked(db, wanted)


def test_an_answer_keeps_to_the_policys_caps(db):
    find = {"question": "find_symbols", "names": ["one", "two", "three"]}
    whole = _asked(db, find)
    assert len(whole["rows"]) == 3 and whole["cut"] is False and whole["behind"] is False
    assert _asked(db, {**find, "limit": 99}, max_nodes_per_query=2)["cut"] is True
    row = len(json.dumps(whole["rows"][0])) + 2
    for room, rows in ((row, 1), (row - 1, 0)):
        short = _asked(db, find, max_response_bytes=room)
        assert len(short["rows"]) == rows and short["cut"] is True
    hops = {"question": "impact_radius", "paths": ["a.py"]}
    assert _asked(db, hops, max_hops=1)["rows"] == [{"path": "b.py", "hops": 1}]


def test_questions_at_once_share_one_way_to_the_store_which_is_closed_with_it(db, monkeypatch):
    opened, closed = [], []

    class Asker(store.Asker):
        def __init__(self, *args):
            super().__init__(*args)
            opened.append(self)

        def close(self):
            super().close()             # raises on any other thread than its own
            closed.append(self)
    monkeypatch.setattr(store, "Asker", Asker)

    async def go():
        reading = _Reading()
        made = service.CodeMap(db, policy.parse(_raw()), reading)
        ask = {"question": "find_symbols", "names": ["one"]}
        answers = await asyncio.gather(*(made.answer(ask) for _ in range(20)))
        assert all(len(a["rows"]) == 1 for a in answers)
        await made.close()
        return reading.closed
    assert asyncio.run(go()) == 1 and len(opened) == 1 and closed == opened


def test_it_serves_bound_to_its_owner(tmp_path, monkeypatch):
    from brainstem import parent_watch
    armed, served = [], []

    async def serve(folder, terms, make, ready_fd):
        made = make(hp.Stay(60))
        served.append((folder, terms, ready_fd, made._db))
        made._reading._command[:] = [sys.executable, "-c", ""]
        await made.close()
        return "idle"
    monkeypatch.setattr(parent_watch, "install", lambda: armed.append(1))
    monkeypatch.setattr(hp, "serve", serve)
    if sys.platform == "win32":
        monkeypatch.setattr(hp, "hold", lambda _f: 1)
    db = tmp_path / "m.db"
    assert service.main(["--dir", str(tmp_path), "--db", str(db), "--root", "y", "--ready-fd", "9"]) == 0
    assert armed == [1] and served == [(tmp_path, policy.current().terms, 9, db)]


def test_it_reads_at_its_start_and_when_told(db):
    reading = _Reading()
    assert _asked(db, {"question": "refresh"}, reading) == {"rows": [], "cut": False, "behind": True}
    assert reading.asked == 2
    reading.busy = True
    assert _asked(db, {"question": "search", "words": "one"}, reading)["behind"] is True


def test_a_map_that_is_not_whole_yet_is_not_asked(db, tmp_path):
    ask, reading = {"question": "search", "words": "one"}, _Reading()
    with pytest.raises(hp.Unfit, match="read for the first time"):
        _asked(tmp_path / "none.db", ask, reading)
    with store.Writer(db, policy.parse(_raw()).limits) as writer:
        writer._db.execute("DELETE FROM whole")
        writer._db.commit()
    with pytest.raises(hp.Unfit, match="read for the first time"):
        _asked(db, ask, reading)
    reading.trouble = "the files could not be read (exit 4)"
    with pytest.raises(hp.Unfit, match="exit 4"):
        _asked(db, ask, reading)


def _reads(tmp_path, codes, during=None, after=None):
    """Reading over a program that ends with each of *codes* in turn; (how often it ran, its Reading)."""
    notes = tmp_path / "runs"
    command = [sys.executable, "-c", "import sys; p, codes = sys.argv[1], sys.argv[2].split(','); n = len(open(p).read()) "
               "if __import__('os').path.exists(p) else 0; open(p, 'a').write('x'); sys.exit(int(codes[min(n, len(codes) - 1)]))",
               str(notes), ",".join(map(str, codes))]

    async def go():
        stay = hp.Stay(60)
        reading = service.Reading(command, stay, 2.0)
        reading.wanted()
        assert reading.busy and stay._busy == 1
        if during is not None:
            during(reading)
        while reading.busy:
            await asyncio.sleep(0.01)
        assert stay._busy == 0
        if after is not None:
            await after(reading)
        await reading.close()
        return reading
    reading = asyncio.run(go())
    return len(notes.read_text()), reading


def test_the_reader_is_started_again_for_what_is_left(tmp_path, caplog):
    ran, reading = _reads(tmp_path, [refresh.LEFT, refresh.LEFT, 0])
    assert ran == 3 and reading.trouble == "" == caplog.text


def test_what_changes_while_it_reads_is_read_once_after(tmp_path):
    ran, _ = _reads(tmp_path, [0], during=lambda r: (r.wanted(), r.wanted()))
    assert ran == 1, "asked before it began: one run has it"

    async def again(reading):
        reading.wanted()
        while reading._proc is None or reading._proc.poll() is not None:
            await asyncio.sleep(0)
        reading.wanted(), reading.wanted()
        while reading.busy:
            await asyncio.sleep(0.01)
    (tmp_path / "runs").unlink()
    assert _reads(tmp_path, [0], after=again)[0] == 3


def test_a_wish_that_comes_as_it_ends_is_not_lost(tmp_path):
    async def go():
        stay, ran = hp.Stay(60), []
        reading = service.Reading(["unused"], stay, 1.0)

        async def one():
            ran.append(1)
            return 0
        reading._one = one
        reading.wanted()
        reading._task.add_done_callback(lambda _t: None)
        while not reading._task.done():
            await asyncio.sleep(0)
        reading._again = True
        reading._ended(reading._task)
        while reading.busy:
            await asyncio.sleep(0)
        return len(ran)
    assert asyncio.run(go()) >= 2


def test_a_reader_that_fails_is_said_and_tried_again_when_asked(tmp_path, caplog):
    async def again(reading):
        assert reading.trouble == "the files could not be read (exit 4)" and "exit 4" in caplog.text
        reading.wanted()
        while reading.busy:
            await asyncio.sleep(0.01)
    ran, reading = _reads(tmp_path, [4, 0], after=again)
    assert ran == 2 and reading.trouble == ""


def test_a_reader_that_cannot_be_started_is_said():
    async def go():
        reading = service.Reading(["/nowhere/at/all"], hp.Stay(60), 1.0)
        reading.wanted()
        while reading.busy:
            await asyncio.sleep(0.01)
        await reading.close()
        return reading.trouble
    assert asyncio.run(go()) == "the files could not be read (FileNotFoundError)"


def test_closing_ends_the_reader():
    async def go():
        stay = hp.Stay(60)
        reading = service.Reading([sys.executable, "-c", "import time; time.sleep(60)"], stay, 2.0)
        reading.wanted()
        while reading._proc is None:
            await asyncio.sleep(0.01)
        began = time.monotonic()
        await reading.close()
        return reading._proc.pid, reading._proc.returncode, time.monotonic() - began
    pid, code, took = asyncio.run(go())
    assert not psutil.pid_exists(pid) and took < 1.5
    assert sys.platform == "win32" or code == -signal.SIGTERM, "asked, not killed"


def test_the_programs_say_when_the_policy_has_no_map(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "current", lambda: None)
    monkeypatch.setattr(policy, "current", lambda: None)
    where = ["--db", str(tmp_path / "m.db"), "--root", str(tmp_path)]
    assert service.main(["--dir", str(tmp_path), *where]) == hp.SWITCHED_OFF == refresh.main(where)


@pytest.mark.parametrize("max_mb, used, code", [(300, 1.0, 0), (1, 2.0, refresh.LEFT)])
def test_one_run_of_the_reader_says_if_it_is_to_be_started_again(root, tmp_path, monkeypatch, max_mb, used, code):
    from backend.core import import_ledger
    from brainstem import parent_watch
    how = policy.parse(_raw(max_worker_rss_mb=max_mb, batch_files=1))
    monkeypatch.setattr(policy, "current", lambda: how)
    monkeypatch.setattr(import_ledger, "footprint_reader", lambda: lambda: used)
    armed = []
    monkeypatch.setattr(parent_watch, "install", lambda: armed.append(1))
    db = tmp_path / "m.db"
    assert refresh.main(["--db", str(db), "--root", str(root)]) == code and armed == [1]
    with store.Asker(db, how.limits) as asks:
        assert asks.whole() is (code == 0)
    assert refresh.main(["--db", str(db), "--root", str(tmp_path / "none")]) == refresh.NO_LISTING


@posix
def test_a_second_program_for_the_same_folder_leaves(tmp_path, monkeypatch):
    held = hp.hold(tmp_path)
    try:
        assert service.main(["--dir", str(tmp_path), "--db", "x", "--root", "y"]) == hp.TAKEN
    finally:
        os.close(held)
    again = hp.hold(tmp_path)
    assert again is not None
    os.close(again)


def test_the_shipped_policy_is_sound_and_within_its_locks():
    how = policy.current()
    assert how is not None and how.terms.judge == "oracle" and how.bounds.max_mb == how.numbers["max_worker_rss_mb"]
    assert how.limits == store.Limits(how.counts["sqlite_mmap_bytes"], how.counts["sqlite_cache_kib"])
    from backend.core import sovereign_state as st
    assert st.act_at(st.settings(), policy.JUDGE, "shed_at_tier") > 0


@pytest.mark.parametrize("changed, why", [
    ({"idle_unload_s": 0}, "idle_unload_s"), ({"max_hops": 1.5}, "whole number"), ({"batch_files": True}, "batch_files"),
    ({"stop_grace_s": float("inf")}, "stop_grace_s"), ({"list_timeout_s": "60"}, "list_timeout_s"), ({"link": None}, "link"),
    ({"restart": {"base_s": 1}}, "cap_s"), ({"max_response_bytes": 9, "max_frame_bytes": 9}, "leave room")])
def test_a_policy_that_is_unsound_names_what_is(changed, why):
    with pytest.raises(ValueError, match=why):
        policy.parse(_raw(**changed))


def test_switched_off_or_unsound_is_no_map_said_once(monkeypatch, caplog):
    monkeypatch.setattr(policy, "_said", False)
    off, unsound = _raw(enabled=False), _raw(max_hops=-1)
    monkeypatch.setattr(policy.policy_file, "section", lambda _n: off)
    assert policy.current() is None and caplog.text == ""
    monkeypatch.setattr(policy.policy_file, "section", lambda _n: unsound)
    assert policy.current() is None is policy.current()
    assert caplog.text.count("unsound") == 1


@pytest.mark.parametrize("module", ["client", "service", "refresh"])
def test_no_part_of_it_loads_a_model(module):
    code = (f"import sys, backend.core.code_map.{module}; "
            "print([m for m in ('torch', 'transformers', 'sentence_transformers', 'fastembed', 'numpy', 'onnxruntime') if m in sys.modules])")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60).stdout.strip() == "[]"
