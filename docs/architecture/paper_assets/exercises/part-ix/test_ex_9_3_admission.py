"""Tests for Exercise 9.3. Run: pytest docs/architecture/paper_assets/exercises/part-ix -k ex_9_3"""
from __future__ import annotations

import asyncio
import random
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_9_3_admission")
E = m.Env


def env(src="backlog", key="k", op="op-1", files=("a.py",), **kw):
    return E(source=src, dedup_key=key, causal_id=op, target_files=tuple(files), **kw)


def fill(r, n, now=0.0):
    for i in range(n):
        assert r.ingest(env(key=f"fill{i}", op=f"fill{i}", files=(f"f{i}.py",)), now) == "enqueued"


def test_dedup_windows():
    d = m.DedupMap(window_s=600, voice_window_s=300)
    a, v = env(key="a"), env(src="voice_human", key="v")
    d.register(a, 0.0)
    d.register(v, 0.0)
    assert d.is_duplicate(a, 599.9) and not d.is_duplicate(a, 600.0)
    assert d.is_duplicate(v, 299.0) and not d.is_duplicate(v, 300.0)
    assert not m.DedupMap(window_s=0.0).is_duplicate(a, 0.0)          # window 0 disables dedup
    assert not d.is_duplicate(env(key="never"), 1.0)


def test_replay_dedup_is_by_owner_lease():
    d = m.DedupMap()
    d.register(env(key="k", lease_id="L1"), 0.0)
    assert d.is_replay_duplicate(env(key="k"), "L2", 1.0) is True
    assert d.is_replay_duplicate(env(key="k"), "L1", 1.0) is False    # its own registration
    assert d.is_replay_duplicate(env(key="k"), "L2", 700.0) is False  # expired


def test_prune_only_at_threshold_and_only_stale():
    d = m.DedupMap(window_s=60, voice_window_s=300, prune_threshold=4)
    for i in range(3):
        d.register(env(key=f"k{i}", lease_id=f"L{i}"), 0.0)
    d.register(env(key="k3", lease_id="L3"), 299.0)          # reaches 4 keys: sweep, nothing >= 300 old
    assert sorted(d.times) == ["k0", "k1", "k2", "k3"]
    d.register(env(key="k4", lease_id="L4"), 300.0)           # sweep: k0-k2 are exactly 300 old
    assert sorted(d.times) == ["k3", "k4"] and sorted(d.owner) == ["k3", "k4"]


def test_gate_order_ack_dedup_claim_backpressure():
    r = m.Router()
    assert r.ingest(env(key="h", op="op-H", requires_human_ack=True, idempotency_key="i1"), 0) == "pending_ack"
    assert r.files == {} and r.wal == {} and "i1" in r.pending_ack          # parked: no file, no row
    assert r.ingest(env(key="x", op="op-X"), 0) == "enqueued"
    assert r.files == {"a.py": "op-X"} and list(r.wal) == ["L1"]
    assert r.ingest(env(key="x", op="op-Q", files=("q.py",)), 1) == "deduplicated"
    assert r.ingest(env(key="h2", op="op-H", requires_human_ack=True, idempotency_key="i2",
                        files=("a.py",)), 1) == "pending_ack"            # ack is checked before the claim
    assert r.ingest(env(key="y", op="op-Y"), 1) == "queued_behind"
    assert [e.causal_id for e in r.waiting["op-X"]] == ["op-Y"] and list(r.wal) == ["L1"]


def test_backpressure_exemptions_and_claims_given_back():
    r = m.Router()
    fill(r, 10)
    assert r.ingest(env(key="b", op="op-B", files=("b.py",)), 0) == "backpressure"
    assert "b.py" not in r.files                                       # the claim it took is given back
    assert r.ingest(env(src="test_failure", key="t", op="op-T", files=("t.py",)), 0) == "enqueued"
    assert r.ingest(env(src="voice_human", key="v", op="op-V", files=("v.py",)), 0) == "enqueued"
    assert r.ingest(env(key="o", op="op-O", files=("o.py",), operator_authority=True), 0) == "enqueued"
    assert len(r.queue) == 13
    assert r.ingest(env(key="w", op="op-W", files=("w.py",)), 0, replayed_lease="Lx") == "enqueued"
    assert "Lx" not in r.wal                                           # a replay writes no second row


def test_refused_reclaim_drops_the_live_ops_claim():
    for fixed, want_holder, want_c in [(False, None, "enqueued"), (True, "op-X", "queued_behind")]:
        r = m.Router(fixed=fixed)
        assert r.ingest(env(key="x", op="op-X", files=("a.py",)), 0) == "enqueued"
        fill(r, 9)
        assert r.ingest(env(key="x2", op="op-X", files=("a.py",)), 1) == "backpressure"
        assert r.files.get("a.py") == want_holder
        for _ in range(6):
            r.pop()
        assert r.ingest(env(key="c", op="op-Y", files=("a.py",)), 2) == want_c


def _replay_scenario(fixed):
    r = m.Router(fixed=fixed)
    h, b = env(key="h", op="op-H", lease_id="LH"), env(key="b", op="op-B", lease_id="LB")
    r.wal = {"LH": (h, "pending"), "LB": (b, "pending")}             # rows from a crashed session
    assert r.replay(0) == ["enqueued", "queued_behind"]
    assert r.pop().causal_id == "op-H"
    r.ack("LH")                                                         # handed to the pool
    for _ in range(2):                                                  # two capacity drains
        assert r.replay(1) == ["queued_behind"]
    n_waiting = len(r.waiting["op-H"])
    assert r.release("op-H", 2) == ["enqueued"] * n_waiting
    return n_waiting, [e.lease_id for e in r.queue]


def test_replayed_waiter_is_copied_on_every_drain():
    assert _replay_scenario(False) == (3, ["LB", "LB", "LB"])
    assert _replay_scenario(True) == (1, ["LB"])


def test_readmit_acks_an_identity_refusal():
    r = m.Router()
    r.ingest(env(key="k", op="op-1", files=("a.py",)), 0)                # registers k for L1
    r.wal["L9"] = (env(key="k", op="op-9", files=("z.py",), lease_id="L9"), "pending")
    assert r.readmit(r.wal["L9"][0], "L9", 1) == "deduplicated"
    assert r.wal["L9"][1] == "acked" and r.wal["L1"][1] == "pending"


def _random_session(fixed, seed):
    rng = random.Random(seed)
    r = m.Router(fixed=fixed)
    parked, worst = [], 0
    for step in range(400):
        x = rng.random()
        if x < 0.45:
            r.ingest(env(key=f"k{rng.randint(0, 30)}", op=f"op{rng.randint(0, 6)}",
                         files=tuple(rng.sample(["a.py", "b.py", "c.py", "d.py"], rng.randint(1, 2)))), step)
        elif x < 0.6 and r.queue:
            e = r.pop()
            if rng.random() < 0.5:
                r.ack(e.lease_id)                                       # handed to the pool
            else:
                parked.append(e)                                        # QueueFullError: row stays pending
        elif x < 0.75 and not r.queue:
            parked.clear()
            r.replay(step)                                              # the drain runs only on an empty queue
        elif x < 0.9:
            r.release(f"op{rng.randint(0, 6)}", step)
        leases = [e.lease_id for e in r.queue] + [e.lease_id for e in parked] + \
                 [e.lease_id for lst in r.waiting.values() for e in lst]
        leases = [lz for lz in leases if lz]
        worst = max(worst, max((leases.count(lz) for lz in leases), default=0))
    return worst


def test_random_sessions_copies_only_without_the_fix():
    assert max(_random_session(False, s) for s in range(30)) >= 2
    assert all(_random_session(True, s) <= 1 for s in range(30))


# ---- oracle: the real router ---------------------------------------------------------------------

def _router_module():
    return pytest.importorskip("backend.core.ouroboros.governance.intake.unified_intake_router")


@pytest.mark.oracle
def test_oracle_dedup_map(monkeypatch):
    u = _router_module()
    clock = SimpleNamespace(t=0.0)
    monkeypatch.setattr(u, "time", SimpleNamespace(monotonic=lambda: clock.t))
    monkeypatch.setattr(u, "_DEDUP_PRUNE_THRESHOLD", 6)
    real = object.__new__(u.UnifiedIntakeRouter)
    real._config = SimpleNamespace(dedup_window_s=60.0, voice_dedup_window_s=300.0)
    real._dedup, real._dedup_owner = {}, {}
    mine = m.DedupMap(window_s=60.0, voice_window_s=300.0, prune_threshold=6)
    rng = random.Random(31)
    for _ in range(1500):
        clock.t += rng.choice([0.0, 5.0, 30.0, 60.0, 299.0])
        e = SimpleNamespace(source=rng.choice(["backlog", "voice_human"]), dedup_key=f"k{rng.randint(0, 12)}",
                            lease_id=f"L{rng.randint(0, 4)}")
        mine_e = env(src=e.source, key=e.dedup_key, lease_id=e.lease_id)
        lease = rng.choice(["L0", "L1", ""])
        assert mine.is_duplicate(mine_e, clock.t) == real._is_duplicate(e)
        assert mine.is_replay_duplicate(mine_e, lease, clock.t) == real._is_replay_duplicate(e, lease)
        if rng.random() < 0.5:
            mine.register(mine_e, clock.t)
            real._register_dedup(e)
        assert mine.times == real._dedup and mine.owner == real._dedup_owner


def _live_router(monkeypatch, tmp_path, files):
    u = _router_module()
    si = pytest.importorskip("backend.core.ouroboros.governance.semantic_index")
    ie = pytest.importorskip("backend.core.ouroboros.governance.intake.intent_envelope")
    for k, v in {"JARVIS_TRINITY_ROOT": str(tmp_path / "state"), "JARVIS_PROVENANCE_LEDGER_ENABLED": "false",
                 "JARVIS_INTAKE_GOVERNOR_MODE": "off", "JARVIS_INTAKE_COGNITIVE_SHED_MODE": "off",
                 "JARVIS_INGEST_STRATIFICATION_ENABLED": "false",
                 "JARVIS_INTAKE_PRIORITY_SCHEDULER_ENABLED": "false"}.items():
        monkeypatch.setenv(k, v)

    def _no_index(*a, **k):
        raise RuntimeError("no semantic index in exercises")
    monkeypatch.setattr(si, "get_default_index", _no_index)
    proj = tmp_path / "proj"
    proj.mkdir()
    for f in files:
        (proj / f).write_text("x = 1\n")
    gls = SimpleNamespace(op_is_live=lambda op: True, has_background_capacity=lambda: True)
    r = u.UnifiedIntakeRouter(gls, u.IntakeRouterConfig(project_root=proj, dedup_window_s=600.0))

    def mk(src="backlog", f="a.py", sig="s", cid="", ack=False):
        return ie.make_envelope(source=src, description=f"d {sig}", target_files=(f,), repo="jarvis",
                                confidence=0.5, urgency="normal", evidence={"signature": sig},
                                requires_human_ack=ack, causal_id=cid)
    return u, ie, r, mk


def _as_env(e, lease=""):
    return E(source=e.source, dedup_key=e.dedup_key, causal_id=e.causal_id, target_files=tuple(e.target_files),
             requires_human_ack=e.requires_human_ack, idempotency_key=e.idempotency_key,
             lease_id=lease or e.lease_id)


@pytest.mark.oracle
def test_oracle_scripted_admission_matches_the_real_router(monkeypatch, tmp_path):
    files = ["a.py", "t.py", "v.py"] + [f"f{i}.py" for i in range(10)]
    u, ie, real, mk = _live_router(monkeypatch, tmp_path, files)
    mine = m.Router()
    script = [mk(f="a.py", sig="x", cid="op-X")]
    script += [mk(f=f"f{i}.py", sig=f"s{i}", cid=f"op-F{i}") for i in range(1, 10)]
    script += [mk(f="f1.py", sig="s1", cid="op-dup"),                 # deduplicated
               mk(src="test_failure", f="t.py", sig="t", cid="op-T"),  # exempt at depth 10
               mk(f="a.py", sig="ack", cid="op-A", ack=True),          # parked
               mk(f="a.py", sig="x2", cid="op-X")]                     # backpressure; drops op-X's claim

    async def run():
        got = []
        for e in script:
            got.append((await real.ingest(e), mine.ingest(_as_env(e), 0.0)))
        for _ in range(6):
            real._queue.get_nowait()
            mine.pop()
        for e in [mk(f="a.py", sig="y", cid="op-Y"), mk(f="a.py", sig="z", cid="op-Z"),
                  mk(src="voice_human", f="v.py", sig="v", cid="op-V")]:
            got.append((await real.ingest(e), mine.ingest(_as_env(e), 0.0)))
        return got
    got = asyncio.run(run())
    assert [a for a, _ in got] == [b for _, b in got]
    assert [a for a, _ in got][-3:] == ["enqueued", "queued_behind", "enqueued"]
    assert {f: v[0] for f, v in real._active_file_ops.items()} == mine.files
    assert {h: [e.causal_id for e in lst] for h, lst in real._queued_behind.items()} == \
        {h: [e.causal_id for e in lst] for h, lst in mine.waiting.items()}
    assert real.intake_queue_depth() == len(mine.queue)


@pytest.mark.oracle
def test_oracle_replayed_waiter_copies(monkeypatch, tmp_path):
    u, ie, real, mk = _live_router(monkeypatch, tmp_path, ["a.py"])
    wal_mod = pytest.importorskip("backend.core.ouroboros.governance.intake.wal")
    h = mk(f="a.py", sig="h", cid="op-H").with_lease("lse-H")
    b = mk(f="a.py", sig="b", cid="op-B").with_lease("lse-B")
    for e in (h, b):
        assert real._wal.append(wal_mod.WALEntry(lease_id=e.lease_id, envelope_dict=e.to_dict(), status="pending",
                                                 ts_monotonic=0.0, ts_utc="2026-11-06T00:00:00+00:00"))
    mine = m.Router()
    mine.wal = {"lse-H": (_as_env(h), "pending"), "lse-B": (_as_env(b), "pending")}

    async def run():
        await real._replay_wal()
        mine.replay(0.0)
        real._queue.get_nowait()
        mine.pop()
        real._wal.update_status("lse-H", "acked")
        mine.ack("lse-H")
        for _ in range(2):
            await real._replay_wal()
            mine.replay(0.0)
        n = (len(real._queued_behind["op-H"]), len(mine.waiting["op-H"]))
        await real.release_op("op-H")
        mine.release("op-H", 0.0)
        return n, real.intake_queue_depth()
    (n_real, n_mine), depth = asyncio.run(run())
    assert n_real == n_mine == 3 and depth == len(mine.queue) == 3
