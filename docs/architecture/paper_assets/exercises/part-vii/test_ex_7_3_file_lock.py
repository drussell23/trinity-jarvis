"""Tests for Exercise 7.3. Run: pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_3"""
from __future__ import annotations

import random
import threading
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_7_3_file_lock")


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(tmp_path, live=()):
    clock, alive = Clock(), set(live)
    reg = m.FileLockRegistry(ttl_s=300.0, is_live=lambda op: op in alive,
                             project_root=tmp_path, clock=clock)
    return reg, clock, alive


def test_constants():
    assert m.DEFAULT_TTL_S == 300.0
    assert m.SOVEREIGN_SOURCES == {"voice_human", "cli_emergency", "human_override", "operator_chat"}


def test_paper_scenario_1_queue_and_release(tmp_path):
    reg, clock, alive = make(tmp_path, live={"A"})
    assert reg.claim("A", ["foo.py"]) is None
    assert reg.claim("B", ["foo.py"]) == "A"
    reg.wait_behind("A", m.Signal("B"))
    assert reg.snapshot() == {"foo.py": ("A", 1000.0)}
    out = reg.release("A")
    assert [s.name for s in out] == ["B"] and reg.snapshot() == {}
    assert reg.release("A") == []                      # popped once
    assert reg.claim("B", ["foo.py"]) is None


def test_all_or_nothing_and_overtaking(tmp_path):
    # §46.4 probe scenario 2: C waits on foo, leaves bar free; D takes bar; C then waits behind D.
    reg, clock, alive = make(tmp_path, live={"A", "D"})
    assert reg.claim("A", ["foo.py"]) is None
    assert reg.claim("C", ["foo.py", "bar.py"]) == "A"
    assert reg.holder("bar.py") is None               # nothing written by the failed claim
    assert reg.claim("D", ["bar.py"]) is None
    reg.release("A")
    assert reg.claim("C", ["foo.py", "bar.py"]) == "D"
    assert reg.holder("foo.py") is None               # still all-or-nothing on the second try
    reg.release("D")
    assert reg.claim("C", ["bar.py", "foo.py"]) is None
    assert {k: v[0] for k, v in reg.snapshot().items()} == {"foo.py": "C", "bar.py": "C"}


def test_first_blocking_holder_in_key_order(tmp_path):
    reg, clock, alive = make(tmp_path, live={"X", "Y"})
    reg.claim("X", ["a.py"])
    reg.claim("Y", ["b.py"])
    assert reg.claim("Z", ["b.py", "a.py"]) == "Y"
    assert reg.claim("Z", ["a.py", "b.py"]) == "X"


def test_reclaim_is_idempotent_and_refreshes(tmp_path):
    reg, clock, alive = make(tmp_path)
    reg.claim("A", ["foo.py"])
    clock.t += 200
    assert reg.claim("A", ["foo.py", "baz.py"]) is None
    assert reg.snapshot() == {"foo.py": ("A", 1200.0), "baz.py": ("A", 1200.0)}
    clock.t += 250                                     # 250 s since the refresh: not expired
    assert reg.claim("B", ["foo.py"]) == "A"


def test_ttl_is_strict_and_needs_a_dead_holder(tmp_path):
    reg, clock, alive = make(tmp_path, live={"A"})
    reg.claim("A", ["foo.py"])
    clock.t += 10_000
    assert reg.claim("E", ["foo.py"]) == "A"           # live holder: never expires
    alive.discard("A")
    reg2, c2, _ = make(tmp_path)
    reg2.claim("A", ["foo.py"])
    c2.t += 300.0
    assert reg2.claim("G", ["foo.py"]) == "A"          # exactly the TTL still blocks
    c2.t += 0.001
    assert reg2.claim("F", ["foo.py"]) is None
    assert reg2.snapshot() == {"foo.py": ("F", 1300.001)}


def test_expiry_leaves_waiters_and_late_release_keeps_newer_claim(tmp_path):
    reg, clock, alive = make(tmp_path)
    reg.claim("A", ["foo.py", "bar.py"])
    reg.wait_behind("A", m.Signal("B"))
    reg.wait_behind("A", m.Signal("E"))
    clock.t += 301
    assert reg.claim("F", ["foo.py"]) is None          # A dead and past the TTL: foo expires
    assert [s.name for s in reg.waiters("A")] == ["B", "E"]   # expiry does not re-admit them
    assert reg.snapshot()["bar.py"][0] == "A"           # lazy: only the file asked for expires
    out = reg.release("A")                              # A's late terminal
    assert [s.name for s in out] == ["B", "E"]
    assert reg.snapshot() == {"foo.py": ("F", 1301.0)}  # F's claim survives A's release


def test_path_spellings_are_one_key(tmp_path):
    reg, clock, alive = make(tmp_path, live={"A"})
    reg.claim("A", ["pkg/a.py"])
    assert reg.claim("B", ["./pkg/a.py"]) == "A"
    assert reg.claim("B", [str(tmp_path / "pkg" / "a.py")]) == "A"
    assert reg.claim("B", ["pkg//x/../a.py"]) == "A"
    assert m.file_key("", tmp_path) == "" and m.file_key(None, tmp_path) == ""
    assert m.file_key("  ./b.py ", tmp_path) == "b.py"
    outside = tmp_path.parent / "elsewhere.py"
    assert m.file_key(str(outside), tmp_path) == str(outside.resolve())


def test_empty_op_or_files_claims_nothing(tmp_path):
    reg, clock, alive = make(tmp_path)
    assert reg.claim("", ["foo.py"]) is None
    assert reg.claim("A", []) is None
    assert reg.claim("A", None) is None
    assert reg.claim("A", ["", "  "]) is None
    assert reg.snapshot() == {}
    assert reg.release("nobody") == []


def test_liveness_probe_that_raises_reads_as_dead(tmp_path):
    clock = Clock()

    def boom(op):
        raise RuntimeError("gls gone")

    reg = m.FileLockRegistry(ttl_s=300.0, is_live=boom, project_root=tmp_path, clock=clock)
    reg.claim("A", ["foo.py"])
    clock.t += 301
    assert reg.holder("foo.py") is None
    reg2 = m.FileLockRegistry(ttl_s=300.0, is_live=None, project_root=tmp_path, clock=clock)
    reg2.claim("A", ["foo.py"])
    clock.t += 301
    assert reg2.claim("B", ["foo.py"]) is None


def test_release_order_is_rearbitrated(tmp_path):
    reg, clock, alive = make(tmp_path, live={"A"})
    reg.claim("A", ["foo.py"])
    sigs = [
        m.Signal("old_backlog", "backlog", "normal", 1.0),
        m.Signal("new_backlog", "backlog", "normal", 5.0),
        m.Signal("crit_explore", "exploration", "critical", 2.0),   # 4 - 3 = 1
        m.Signal("test_fail", "test_failure", "normal", 9.0),       # 1
        m.Signal("voice_last", "voice_human", "low", 99.0),         # human first, whatever else
        m.Signal("operator_goal", "roadmap", "low", 50.0, {"operator_origin": True}),
        m.Signal("truthy_not_true", "roadmap", "normal", 0.5, {"operator_origin": "yes"}),
        m.Signal("unknown", "mystery", "critical", 0.0),             # 99 - 3 = 96
    ]
    for s in sigs:
        reg.wait_behind("A", s)
    out = [s.name for s in reg.release("A")]
    assert out == ["operator_goal", "voice_last", "truthy_not_true", "crit_explore", "test_fail",
                   "old_backlog", "new_backlog", "unknown"]
    assert m.rearbitration_key(m.Signal("x", "voice_human", "critical", 3)) == (0, -3, 3.0)
    assert m.rearbitration_key(m.Signal("x", "mystery", "weird", None)) == (1, 99, 0.0)


def test_ties_keep_arrival_order_without_comparing_signals(tmp_path):
    reg, clock, alive = make(tmp_path)
    for i in range(5):
        reg.wait_behind("A", m.Signal(f"s{i}", "backlog", "normal", 7.0, {"k": i}))
    assert [s.name for s in reg.release("A")] == [f"s{i}" for i in range(5)]


def test_threaded_claims_never_split(tmp_path):
    for _ in range(200):
        reg = m.FileLockRegistry(ttl_s=300.0, is_live=lambda op: True, project_root=tmp_path)
        barrier, results = threading.Barrier(2), {}

        def go(op, files):
            barrier.wait()
            results[op] = reg.claim(op, files)

        t1 = threading.Thread(target=go, args=("X", ["foo.py", "bar.py"]))
        t2 = threading.Thread(target=go, args=("Y", ["bar.py", "foo.py"]))
        t1.start(); t2.start(); t1.join(); t2.join()
        winners = [op for op, h in results.items() if h is None]
        assert len(winners) == 1
        owners = {v[0] for v in reg.snapshot().values()}
        assert owners == set(winners) and len(reg.snapshot()) == 2


def test_random_against_model(tmp_path):
    rng = random.Random(46)
    files = ["a.py", "b.py", "c.py", "d.py"]
    ops = ["A", "B", "C", "D", "E"]
    for _ in range(30):
        clock, alive = Clock(0.0), set()
        reg = m.FileLockRegistry(ttl_s=50.0, is_live=lambda op: op in alive,
                                 project_root=tmp_path, clock=clock)
        model = {}                                     # file -> (op, t)

        def mholder(f):
            e = model.get(f)
            if e and clock.t - e[1] > 50.0 and e[0] not in alive:
                del model[f]
                return None
            return e[0] if e else None

        for _ in range(120):
            r = rng.random()
            if r < 0.5:
                op, fs = rng.choice(ops), rng.sample(files, rng.randint(1, 3))
                want = None
                for f in fs:
                    h = mholder(f)
                    if h is not None and h != op:
                        want = h
                        break
                if want is None:
                    for f in fs:
                        model[f] = (op, clock.t)
                assert reg.claim(op, fs) == want
            elif r < 0.65:
                op = rng.choice(ops)
                for f in [f for f, v in model.items() if v[0] == op]:
                    del model[f]
                reg.release(op)
            elif r < 0.8:
                clock.t += rng.choice([1.0, 10.0, 49.0, 50.0, 51.0])
            else:
                op = rng.choice(ops)
                (alive.add if rng.random() < 0.5 else alive.discard)(op)
            f = rng.choice(files)
            assert reg.holder(f) == mholder(f)
        assert reg.snapshot() == model


# ---- oracle: the real router's lock methods on the same inputs ------------------------------

def _real_router(monkeypatch, tmp_path, clock, alive):
    u = pytest.importorskip("backend.core.ouroboros.governance.intake.unified_intake_router")
    monkeypatch.setattr(u, "time", SimpleNamespace(monotonic=clock))
    r = object.__new__(u.UnifiedIntakeRouter)       # no __init__: no WAL, no sensors, no I/O
    r._active_file_ops = {}
    r._active_file_ops_lock = threading.Lock()
    r._file_lock_ttl_s = 50.0
    r._gls = SimpleNamespace(op_is_live=lambda op: op in alive)
    r._config = SimpleNamespace(project_root=tmp_path)
    return u, r


@pytest.mark.oracle
def test_oracle_claims_match_the_real_router(monkeypatch, tmp_path):
    clock, alive = Clock(0.0), set()
    u, real = _real_router(monkeypatch, tmp_path, clock, alive)
    mine = m.FileLockRegistry(ttl_s=50.0, is_live=lambda op: op in alive,
                              project_root=tmp_path, clock=clock)
    rng = random.Random(7)
    files = ["a.py", "./b.py", "c.py", str(tmp_path / "a.py"), "", "pkg/../c.py"]
    for _ in range(600):
        r = rng.random()
        if r < 0.55:
            op, fs = rng.choice("ABCDE"), rng.sample(files, rng.randint(1, 3))
            assert mine.claim(op, fs) == real.claim_files(op, fs)
        elif r < 0.7:
            op = rng.choice("ABCDE")
            mine.release(op)
            real._drop_file_claims(op)
        elif r < 0.85:
            clock.t += rng.choice([1.0, 25.0, 50.0, 51.0])
        else:
            op = rng.choice("ABCDE")
            (alive.add if rng.random() < 0.5 else alive.discard)(op)
        assert mine.snapshot() == real._active_file_ops
    for f in files:
        assert m.file_key(f, tmp_path) == real._file_key(f)


@pytest.mark.oracle
def test_oracle_rearbitration_key_matches(monkeypatch):
    u = pytest.importorskip("backend.core.ouroboros.governance.intake.unified_intake_router")
    rng = random.Random(3)
    sources = list(m.PRIORITY_MAP) + sorted(m.SOVEREIGN_SOURCES) + ["mystery", ""]
    for _ in range(300):
        s = m.Signal("x", rng.choice(sources), rng.choice(list(m.URGENCY_BOOST) + ["odd", ""]),
                     rng.choice([0.0, 1.5, 99.0, None]),
                     rng.choice([None, {}, {"operator_origin": True}, {"operator_origin": 1}]))
        assert m.rearbitration_key(s) == u._rearbitration_key(s)
