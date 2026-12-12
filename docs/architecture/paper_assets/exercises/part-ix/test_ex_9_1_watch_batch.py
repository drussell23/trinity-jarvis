"""Tests for Exercise 9.1. Run: pytest docs/architecture/paper_assets/exercises/part-ix -k ex_9_1"""
from __future__ import annotations

import asyncio
import random
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_9_1_watch_batch")
C, M, D, MV = m.CREATED, m.MODIFIED, m.DELETED, m.MOVED
A = "/repo/backend/a.py"


def test_event_id_uses_checksum_else_timestamp():
    assert m.FileEvent(M, A, 12.5).event_id == f"modified:{A}:12.5"
    assert m.FileEvent(M, A, 12.5, "abc").event_id == f"modified:{A}:abc"
    assert m.FileEvent(M, A, 1.0).event_id != m.FileEvent(M, A, 1.5).event_id


@pytest.mark.parametrize("path, want", [
    ("/repo/backend/a.py", True),
    ("/repo/config/x.yaml", True),
    ("/repo/backend/a.txt", False),                     # not an included pattern
    ("/repo/venv/lib/site.py", False),                  # the deep glob */venv/*
    ("/repo/backend/__pycache__/a.py", False),
    ("/repo/backend/a.py.tmp", False),                  # basename *.tmp
    ("/repo/.jarvis/test_results.json", True),          # nothing here ignores .jarvis
    ("/repo/backend/x.egg-info/meta.json", False),
])
def test_should_process_bridge_config(path, want):
    assert m.should_process(path) is want


def test_legacy_slash_patterns_never_match_an_absolute_path():
    # JARVIS_FS_BRIDGE_IGNORE_GLOBS="" leaves only the legacy list: "venv/*" is matched against the
    # whole absolute path, which never starts with "venv/".
    assert m.should_process("/repo/venv/lib/site.py", ignore_patterns=m.LEGACY_IGNORES) is True
    assert m.should_process("/repo/__pycache__/a.py", ignore_patterns=m.LEGACY_IGNORES) is True
    assert m.should_process("/repo/a.pyc", ignore_patterns=m.LEGACY_IGNORES) is False


def test_id_cache_ttl_is_strict_and_eviction_is_fifo():
    c = m.IdCache(ttl_s=2.0, size=2)
    assert c.is_duplicate("a", 0.0) is False
    assert c.is_duplicate("a", 1.9) is True
    assert c.is_duplicate("b", 2.0) is False
    assert c.is_duplicate("a", 2.0) is False            # exactly the TTL: not a duplicate; refreshed in place
    assert c.keys() == ["a", "b"]                       # refresh did not move "a" to the back
    assert c.is_duplicate("c", 2.1) is False
    assert c.keys() == ["b", "c"]                       # "a" evicted though it was refreshed last
    assert c.is_duplicate("a", 2.2) is False            # forgotten


def test_merge_rules():
    ev = lambda k, p="x.py", t=0.0: m.FileEvent(k, p, t)
    c, mod = ev(C, t=1), ev(M, t=2)
    assert m.merge_batch([c, mod]) == [mod]                         # create then edit -> modified
    d = ev(D, t=3)
    assert m.merge_batch([mod, d, ev(M, t=4)]) == [d]               # a delete is never replaced by an edit
    c2 = ev(C, t=5)
    assert m.merge_batch([d, c2]) == [d]                            # atomic replace -> deleted
    out = m.merge_batch([ev(M, "b.py", 1), ev(M, "a.py", 2), ev(D, "b.py", 3)])
    assert [(e.kind, e.path) for e in out] == [(D, "b.py"), (M, "a.py")]   # first-appearance order
    assert m.merge_batch([mod, ev(C, t=9)]) == [mod]                 # a later create is ignored


def test_merge_fix_turns_a_replace_into_a_modify():
    d, c = m.FileEvent(D, "x.py", 3.0), m.FileEvent(C, "x.py", 3.1)
    out = m.merge_batch([d, c], fix=True)
    assert [(e.kind, e.path, e.timestamp) for e in out] == [(M, "x.py", 3.1)]
    assert m.merge_batch([c, d], fix=True) == [d]                    # created then deleted: gone
    assert m.merge_batch([m.FileEvent(C, "y.py", 1), m.FileEvent(M, "y.py", 2)], fix=True)[0].kind == M


def _spec(events, fix):
    """Closed form of the merge: the last DELETED if any, else the last MODIFIED/MOVED, else the first CREATED."""
    order, out = [], {}
    for e in events:
        if e.path not in order:
            order.append(e.path)
    for p in order:
        evs = [e for e in events if e.path == p]
        dels = [e for e in evs if e.kind == D]
        others = [e for e in evs if e.kind in (M, MV)]
        pick = dels[-1] if dels else (others[-1] if others else evs[0])
        if fix and dels and evs[-1].kind != D:
            out[p] = (M, p, evs[-1].timestamp)
        else:
            out[p] = (pick.kind, pick.path, pick.timestamp)
    return [out[p] for p in order]


@pytest.mark.parametrize("fix", [False, True])
def test_merge_matches_closed_form_on_random_batches(fix):
    rng = random.Random(91)
    for _ in range(400):
        evs = [m.FileEvent(rng.choice([C, M, D, MV]), rng.choice("abc") + ".py", float(i))
               for i in range(rng.randint(1, 9))]
        assert [(e.kind, e.path, e.timestamp) for e in m.merge_batch(evs, fix=fix)] == _spec(evs, fix)


def test_content_gate():
    g = m.ContentGate()
    assert g.changed("a", b"one") is True               # no baseline yet
    assert g.changed("a", b"one") is False              # same bytes
    assert g.changed("a", b"two") is True
    assert g.changed("a", None) is True                 # missing file
    assert g.changed("a", b"two") is False              # the baseline survived the missing read


def test_watcher_probe_two_writes_and_same_bytes():
    w = m.Watcher()
    w.arrive(0.00, M, A, b"v1")
    w.arrive(0.05, M, A, b"v2")                          # 50 ms later: same batch
    w.advance(1.0)
    assert w.published == [(0.3, M, A)]                  # one publication, at the first event + 0.3 s
    w.arrive(2.0, M, A, b"v2")                           # rewrite with the same bytes
    w.advance(3.0)
    assert w.published == [(0.3, M, A)]


def test_watcher_deadline_is_fixed_by_the_first_event():
    w = m.Watcher()
    for t in (0.0, 0.2, 0.4):
        w.arrive(t, M, A, f"v{t}".encode())
    w.advance(5.0)
    assert w.published == [(0.3, M, A), (0.7, M, A)]


def test_watcher_max_batch_and_filter_and_sentinel():
    w = m.Watcher()
    for i in range(12):
        w.arrive(0.01 * i, C, f"/repo/backend/f{i}.py", b"x")
    w.arrive(0.12, C, "/repo/backend/notes.txt", b"x")             # filtered
    w.arrive(0.13, M, "/repo/" + m.SENTINEL_BASENAME, b"n1")      # dropped by the bridge
    w.advance(1.0)
    times = [t for t, _, _ in w.published]
    assert times[:10] == [pytest.approx(0.09)] * 10                               # flushed when the 10th arrived
    assert [p for _, _, p in w.published[10:]] == ["/repo/backend/f10.py", "/repo/backend/f11.py"]
    assert times[10:] == [pytest.approx(0.40)] * 2                  # new batch opened at 0.10
    assert len(w.published) == 12


def test_atomic_replace_and_the_stale_baseline():
    def run(fix):
        w = m.Watcher(fix=fix)
        w.arrive(0.0, M, A, b"B")                                    # in-place edit: baseline B
        w.arrive(5.0, D, A, None)                                    # os.replace with C, as the
        w.arrive(5.0, C, A, b"C")                                    # polling observer reports it
        w.arrive(10.0, M, A, b"B")                                   # in-place edit back to B
        w.advance(20.0)
        return [(k, p) for _, k, p in w.published]
    assert run(False) == [(M, A), (D, A)]           # the real change C -> B is never published
    assert run(True) == [(M, A), (M, A), (M, A)]


# ---- oracle: the real guard and bridge -----------------------------------------------------------

def _guard_module():
    return pytest.importorskip("backend.core.resilience.file_watch_guard")


def _bridge_config(monkeypatch, tmp_path):
    fwg = _guard_module()
    br = pytest.importorskip("backend.core.ouroboros.governance.intake.fs_event_bridge")
    monkeypatch.delenv("JARVIS_FS_BRIDGE_IGNORE_GLOBS", raising=False)

    class FakeGuard:                       # captures the config; never watches anything
        def __init__(self, watch_dir, on_event, config):
            self.config = config

        async def start(self):
            return False

    monkeypatch.setattr(fwg, "FileWatchGuard", FakeGuard)
    bridge = br.FileSystemEventBridge(tmp_path, event_bus=None)
    asyncio.run(bridge.start())
    return bridge._watch_config_active


@pytest.mark.oracle
def test_oracle_bridge_config_and_filter(monkeypatch, tmp_path):
    fwg = _guard_module()
    real_guard = fwg.FileWatchGuard                    # _bridge_config patches the module attribute
    cfg = _bridge_config(monkeypatch, tmp_path)
    assert cfg.patterns == m.BRIDGE_PATTERNS and cfg.ignore_patterns == m.BRIDGE_IGNORES
    assert (cfg.debounce_seconds, cfg.dedup_ttl_seconds, cfg.dedup_cache_size) == (
        m.DEBOUNCE_S, m.DEDUP_TTL_S, m.DEDUP_CACHE_SIZE)
    g = object.__new__(real_guard)
    g.config = cfg
    rng = random.Random(5)
    parts = ["repo", "backend", "venv", "__pycache__", ".git", "x.egg-info", ".jarvis", "node_modules"]
    names = ["a.py", "b.json", "c.yaml", "d.yml", "e.txt", "f.pyc", "g.py.tmp", "h.swp", "i~", "j.py"]
    for _ in range(500):
        p = "/" + "/".join(rng.choice(parts) for _ in range(rng.randint(0, 4))) + "/" + rng.choice(names)
        p = p.replace("//", "/")
        ev = fwg.FileEvent(event_type=fwg.FileEventType.MODIFIED, path=Path(p))
        assert m.should_process(p) == g._should_process(ev), p


@pytest.mark.oracle
def test_oracle_event_id_and_merge(monkeypatch):
    fwg = _guard_module()
    kinds = {C: fwg.FileEventType.CREATED, M: fwg.FileEventType.MODIFIED,
             D: fwg.FileEventType.DELETED, MV: fwg.FileEventType.MOVED}
    g = object.__new__(fwg.FileWatchGuard)
    seen = []

    async def record(ev):
        seen.append(ev)
    g._process_single_event = record
    rng = random.Random(17)
    for _ in range(300):
        mine, real = [], []
        for i in range(rng.randint(1, 9)):
            k, p, cs = rng.choice([C, M, D, MV]), f"/r/{rng.choice('abc')}.py", rng.choice([None, "ff"])
            mine.append(m.FileEvent(k, p, float(i), cs))
            real.append(fwg.FileEvent(event_type=kinds[k], path=Path(p), timestamp=float(i), checksum=cs))
            assert mine[-1].event_id == real[-1].event_id
        seen.clear()
        asyncio.run(g._process_batch(real))
        assert [(e.kind, e.path, e.timestamp) for e in m.merge_batch(mine)] == \
            [(e.event_type.value, str(e.path), e.timestamp) for e in seen]


@pytest.mark.oracle
def test_oracle_id_cache(monkeypatch):
    fwg = _guard_module()
    clock = SimpleNamespace(t=0.0)
    monkeypatch.setattr(fwg, "time", SimpleNamespace(time=lambda: clock.t))
    g = object.__new__(fwg.FileWatchGuard)
    g.config = fwg.FileWatchConfig(dedup_ttl_seconds=2.0, dedup_cache_size=5)
    g._seen_events = OrderedDict()
    mine = m.IdCache(ttl_s=2.0, size=5)
    rng = random.Random(23)
    for _ in range(800):
        clock.t += rng.choice([0.0, 0.5, 1.0, 2.0])
        p = rng.choice("abcdefgh")
        ev = fwg.FileEvent(event_type=fwg.FileEventType.MODIFIED, path=Path("/r/" + p), checksum=p)
        assert mine.is_duplicate(ev.event_id, clock.t) == g._is_duplicate(ev)
        assert mine.keys() == list(g._seen_events)


@pytest.mark.oracle
def test_oracle_content_gate(tmp_path):
    fwg = _guard_module()
    g = object.__new__(fwg.FileWatchGuard)
    g._checksums = {}
    mine = m.ContentGate()
    f = tmp_path / "a.py"
    rng = random.Random(29)
    for _ in range(60):
        r = rng.random()
        if r < 0.2:
            f.unlink(missing_ok=True)
        else:
            f.write_bytes(rng.choice([b"one", b"two", b"three"]))
        content = f.read_bytes() if f.exists() else None
        ev = fwg.FileEvent(event_type=fwg.FileEventType.MODIFIED, path=f)
        assert mine.changed(str(f), content) == asyncio.run(g._verify_content_changed(ev))
        assert mine.baseline == g._checksums
