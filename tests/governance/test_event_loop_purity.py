"""The four event-loop blockers py-spy measured live (bt-2026-10-20-052919).

* ``extract_public_api`` via the prompt builder's signature anchor -- 660 ms;
* ``autonomy_metrics._run_git_log`` via ``trust_calibration.scope_trust`` -- 320 ms;
* ``semantic_index.embed`` via episodic write-through / recall -- 120-280 ms each;
* ``repo_state.ModuleIndex`` via ``test_exemplars._subject_of_op`` -- 240 ms.

Each now leaves the loop through the one off-loop primitive (or native async
I/O for git), and the AST work is delta-cached so an unchanged module in an
unchanged tree is never parsed twice.
"""
from __future__ import annotations

import asyncio
import dataclasses
import subprocess
import threading
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import (
    ast_signature_anchor as asa,
    autonomy_metrics as am,
    episodic_core as ec,
    prompt_prefetch as pp,
    repo_state,
    test_exemplars as tx,
    trust_calibration as tc,
)
from backend.core.ouroboros.governance.op_context import OperationContext

_SRC = '"""Mod."""\n\n\ndef add(a: int, b: int) -> int:\n    """Sum."""\n    return a + b\n'


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    with asa._api_cache_lock:
        asa._api_cache.clear()
    tc.reset_cache_for_tests()
    repo_state.reset_for_tests()
    yield
    with asa._api_cache_lock:
        asa._api_cache.clear()
    tc.reset_cache_for_tests()


def _count_parses(monkeypatch):
    calls = []
    real = asa.ast.parse

    def counting(src, *a, **k):
        calls.append(1)
        return real(src, *a, **k)

    monkeypatch.setattr(asa.ast, "parse", counting)
    return calls


# ---------------------------------------------------------------------------
# Delta-cached AST extraction
# ---------------------------------------------------------------------------


def test_an_unchanged_module_is_parsed_once(monkeypatch):
    calls = _count_parses(monkeypatch)
    first = asa.extract_public_api(_SRC, "mod")
    n = len(calls)
    assert first and n > 0
    assert asa.extract_public_api(_SRC, "mod") == first
    assert len(calls) == n                                   # no parse on the hit


def test_a_changed_module_or_knob_is_parsed_again(monkeypatch):
    calls = _count_parses(monkeypatch)
    asa.extract_public_api(_SRC, "mod")
    n = len(calls)
    asa.extract_public_api(_SRC.replace("a + b", "b + a"), "mod")
    assert len(calls) > n                                    # content changed
    m = len(calls)
    monkeypatch.setenv("JARVIS_AST_SIGNATURE_ANCHOR_DOC_CHARS", "17")
    asa.extract_public_api(_SRC, "mod")
    assert len(calls) > m                                    # a knob changed


def test_an_unknown_tree_state_is_never_cached(monkeypatch, tmp_path):
    calls = _count_parses(monkeypatch)
    monkeypatch.setattr(repo_state, "current_fingerprint", lambda root: "")
    asa.extract_public_api(_SRC, "mod", repo_root=tmp_path)
    n = len(calls)
    asa.extract_public_api(_SRC, "mod", repo_root=tmp_path)
    assert len(calls) > n


def test_the_tree_state_is_part_of_the_key(monkeypatch, tmp_path):
    calls = _count_parses(monkeypatch)
    state = {"fp": "tree-1"}
    monkeypatch.setattr(repo_state, "current_fingerprint", lambda root: state["fp"])
    asa.extract_public_api(_SRC, "mod", repo_root=tmp_path)
    n = len(calls)
    asa.extract_public_api(_SRC, "mod", repo_root=tmp_path)
    assert len(calls) == n
    state["fp"] = "tree-2"                                   # another module appeared
    asa.extract_public_api(_SRC, "mod", repo_root=tmp_path)
    assert len(calls) > n


def test_the_cache_is_bounded(monkeypatch):
    monkeypatch.setenv(asa._ENV_CACHE_ENTRIES, "2")
    for i in range(5):
        asa.extract_public_api(_SRC + f"\nX{i} = {i}\n", "mod")
    assert len(asa._api_cache) <= 2


def test_one_anchor_pass_reads_the_tree_once(monkeypatch, tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(_SRC, encoding="utf-8")
    readings = []
    monkeypatch.setattr(repo_state, "worktree_fingerprint_sync",
                        lambda root, **k: readings.append(root) or "tree-x")
    block = asa.build_signature_anchor(("pkg/mod.py",), "fix add", tmp_path)
    assert "def add" in block
    assert len(readings) == 1


# ---------------------------------------------------------------------------
# Prompt prefetch: the builders take the off-loop result
# ---------------------------------------------------------------------------


_ANCHOR_CALLS: list = []


def _fake_anchor(targets, description, root):
    """Module-level, so offload's process-pool pickling contract holds."""
    _ANCHOR_CALLS.append((tuple(targets), description, root))
    return "## ANCHOR"


def _ctx(targets=("pkg/mod.py",), description="fix add"):
    return OperationContext.create(target_files=targets, description=description)


@pytest.mark.asyncio
async def test_prefetch_moves_both_sections_off_the_loop(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_COOPERATIVE_FS_IO_ENABLED", "false")  # run inline, observably
    loop_thread = threading.get_ident()
    _ANCHOR_CALLS.clear()
    monkeypatch.setattr(asa, "build_signature_anchor", _fake_anchor)
    monkeypatch.setattr(ec, "render_relevant_context", lambda q: "## PAST")
    ctx = await pp.with_prompt_prefetch(_ctx(), tmp_path)
    assert _ANCHOR_CALLS == [(("pkg/mod.py",), "fix add", str(tmp_path))]
    assert pp.prefetched(ctx, pp.SIGNATURE_ANCHOR, tmp_path) == "## ANCHOR"
    assert pp.prefetched(ctx, pp.RELEVANT_EXPERIENCE, tmp_path) == "## PAST"
    assert ctx.previous_hash and ctx.context_hash != _ctx().context_hash
    assert threading.get_ident() == loop_thread


@pytest.mark.asyncio
async def test_prefetch_really_offloads_the_anchor(tmp_path):
    """The production path: build_signature_anchor on the process pool."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(_SRC, encoding="utf-8")
    ctx = await pp.with_prompt_prefetch(_ctx(), tmp_path)
    anchor = pp.prefetched(ctx, pp.SIGNATURE_ANCHOR, tmp_path)
    assert anchor is not None and "def add" in anchor


def test_builders_use_the_prefetch_and_never_recompute(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance import providers
    ctx = _ctx()
    key = pp.inputs_key(ctx.target_files, ctx.description, tmp_path)
    ctx = dataclasses.replace(ctx, prompt_prefetch=pp.PromptPrefetch(key, "## HELD", ""))
    monkeypatch.setattr(asa, "build_signature_anchor",
                        lambda *a, **k: pytest.fail("anchor recomputed on the loop"))
    assert providers._signature_anchor_section(ctx, tmp_path) == "## HELD"
    assert pp.prefetched(ctx, pp.RELEVANT_EXPERIENCE, tmp_path) == ""   # "" is an answer


def test_changed_inputs_fall_back_to_computing(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance import providers
    stale = pp.PromptPrefetch(pp.inputs_key(("other.py",), "fix add", tmp_path), "## OLD", None)
    ctx = _ctx()
    ctx = dataclasses.replace(ctx, prompt_prefetch=stale)
    monkeypatch.setattr(asa, "build_signature_anchor", lambda *a, **k: "## FRESH")
    assert providers._signature_anchor_section(ctx, tmp_path) == "## FRESH"
    assert pp.prefetched(ctx, pp.RELEVANT_EXPERIENCE, tmp_path) is None


# ---------------------------------------------------------------------------
# Episodic memory: embedding never runs on the loop thread
# ---------------------------------------------------------------------------


class _Embedder:
    def __init__(self):
        self.threads = []

    def embed(self, texts):
        self.threads.append(threading.get_ident())
        return [[1.0, 0.0] for _ in texts]


@pytest.mark.asyncio
async def test_eviction_write_through_and_recall_run_off_the_loop(tmp_path):
    emb = _Embedder()
    led = ec.EpisodicLedger(window=1, embedder=emb, store_path=tmp_path / "lt.jsonl",
                            blue_ledger=object())
    loop_thread = threading.get_ident()
    await led.record(kind="t", op_id="a", summary="first")
    await led.record(kind="t", op_id="b", summary="second")      # evicts "first"
    assert emb.threads and loop_thread not in emb.threads
    hits = await led.recall("first", 1)
    assert [e.op_id for e in hits] == ["a"]
    assert loop_thread not in emb.threads


# ---------------------------------------------------------------------------
# Trust: on the loop, git is never walked inline
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trust_report_on_the_loop_never_walks_git(monkeypatch, tmp_path):
    monkeypatch.setattr(am, "_run_git_log",
                        lambda *a, **k: pytest.fail("git walked on the event loop"))
    fetched = []

    async def fake_async(repo, branch, since, max_commits):
        fetched.append(repo)
        return ""

    monkeypatch.setattr(am, "run_git_log_async", fake_async)
    before = set(asyncio.all_tasks())
    assert tc.trust_report(repo_root=tmp_path) == {}            # nothing yet, nothing blocks
    assert set(asyncio.all_tasks()) == before                   # ...and a read spawns nothing
    assert fetched == []
    await tc.refresh_trust_report(repo_root=tmp_path)           # the owned path
    assert fetched == [tmp_path] and tc._REPORT is not None


@pytest.mark.asyncio
async def test_the_owned_refresher_refreshes_and_stops_cleanly(monkeypatch, tmp_path):
    fetched = []

    async def fake_async(repo, branch, since, max_commits):
        fetched.append(repo)
        return ""

    monkeypatch.setattr(am, "run_git_log_async", fake_async)
    task = asyncio.ensure_future(tc.run_trust_refresher(repo_root=tmp_path, interval_s=0))
    for _ in range(20):
        await asyncio.sleep(0)
    assert len(fetched) >= 2                                    # one refresh per interval
    task.cancel()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)
    assert task.done()


def test_trust_report_off_the_loop_still_reads_inline(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(am, "_run_git_log", lambda *a, **k: calls.append(a) or "")
    tc.trust_report(repo_root=tmp_path)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_cancelled_git_call_kills_its_child_promptly(tmp_path):
    """A background refresh cancelled at loop shutdown must not wait on git:
    the parity suite's teardown hung 120 s on exactly that."""
    import time

    from backend.core.ouroboros.governance.worktree_manager import WorktreeManager

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "alias.stall", "!sleep 30"],
                   check=True)
    mgr = WorktreeManager(repo_root=tmp_path)
    task = asyncio.ensure_future(mgr._run_git_rc_ex(tmp_path, ["stall"]))
    await asyncio.sleep(0.3)
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started < 5.0


@pytest.mark.asyncio
async def test_a_cancel_during_process_start_never_hangs(tmp_path):
    """3.11 strands a task cancelled inside create_subprocess_exec (the start
    waits on pipes that never connected). The runner shields the start, so a
    cancel landing at ANY point of it completes."""
    from backend.core.ouroboros.governance.worktree_manager import WorktreeManager

    mgr = WorktreeManager(repo_root=tmp_path)
    for ticks in range(12):
        task = asyncio.ensure_future(mgr._run_git_rc_ex(tmp_path, ["--version"]))
        for _ in range(ticks):
            await asyncio.sleep(0)
        task.cancel()
        done = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 10)
        assert isinstance(done[0], (asyncio.CancelledError, tuple))


@pytest.mark.asyncio
async def test_async_git_log_matches_the_sync_one(tmp_path):
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    for k, v in (("user.name", "T"), ("user.email", "t@example.invalid"),
                 ("commit.gpgsign", "false")):
        subprocess.run(["git", "-C", str(tmp_path), "config", k, v], check=True)
    (tmp_path / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "a.py"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "one"], check=True)
    sync = am._run_git_log(tmp_path, "main", 0, 10)
    assert sync and await am.run_git_log_async(tmp_path, "main", 0, 10) == sync
    assert await am.run_git_log_async(tmp_path, "no-such-branch", 0, 10) == ""


# ---------------------------------------------------------------------------
# Test exemplars: the subject is resolved once, off the loop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exemplar_resolves_the_subject_once(monkeypatch, tmp_path):
    calls = []

    async def fake_resolve(targets, description, root):
        calls.append(tuple(targets))
        return None

    monkeypatch.setattr(tx, "resolve_subject", fake_resolve)
    monkeypatch.setattr(tx, "injection_enabled", lambda: True)
    assert await tx.exemplar_instruction(("tests/test_mod.py",), "d", tmp_path) == ""
    assert calls == [("tests/test_mod.py",)]


@pytest.mark.asyncio
async def test_resolve_subject_runs_through_offload(monkeypatch, tmp_path):
    seen = []

    async def fake_offload(fn, *args, cpu_bound=False, **kw):
        seen.append((fn.__name__, cpu_bound))
        return tmp_path / "mod.py"

    from backend.core.ouroboros.governance import cooperative_fs_io
    monkeypatch.setattr(cooperative_fs_io, "offload", fake_offload)
    assert await tx.resolve_subject(("tests/test_mod.py",), "d", tmp_path) == tmp_path / "mod.py"
    assert seen == [("_subject_of_op", True)]


# ===========================================================================
# Tier 2 (py-spy of the switched-over daemon, 2026-10-20: 137 loop blocks
# >= 50 ms in 10 min, 25 s blocked). One pin per site.
# ===========================================================================

import ast as _ast
import inspect as _inspect
import os as _os
import time as _time
import types as _types

from backend.core.ouroboros.governance import (
    accumulation_promotion_gate as apg,
    bounded_walker as bw,
    cooperative_fs_io as cfio,
    event_loop_governance as elg,
    invariant_drift_observer as ido,
    merkle_cartographer as mc,
    operation_advisor as oa,
    predictive_engine as pe,
    resource_monitor as rm,
)


def _direct_calls(fn) -> set:
    """Names a function CALLS directly (not names it only passes along)."""
    import textwrap
    tree = _ast.parse(textwrap.dedent(_inspect.getsource(fn)))
    out = set()
    for node in _ast.walk(tree):
        if isinstance(node, _ast.Call):
            f = node.func
            out.add(f.id if isinstance(f, _ast.Name) else getattr(f, "attr", ""))
    return out


def _thread_spy(monkeypatch, owner, name):
    """Wrap ``owner.name`` to record the thread every call ran on."""
    seen = []
    real = getattr(owner, name)

    def spy(*a, **k):
        seen.append(threading.current_thread())
        return real(*a, **k)

    monkeypatch.setattr(owner, name, spy)
    return seen


# -- merkle: one off-loop walk, delta-hashed --------------------------------


def _tree(tmp_path, n=3):
    for i in range(n):
        p = tmp_path / "pkg" / f"m{i}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"x = {i}\n")
    old = _time.time() - 100
    for p in (tmp_path / "pkg").iterdir():
        _os.utime(p, (old, old))


def _cart(tmp_path):
    store = mc.MerkleStateStore(directory=tmp_path / ".state")
    return mc.MerkleCartographer(repo_root=tmp_path, store=store,
                                 included_dirs=("pkg",), excluded=())


@pytest.mark.asyncio
async def test_merkle_walk_runs_off_the_loop(monkeypatch, tmp_path):
    _tree(tmp_path)
    seen = _thread_spy(monkeypatch, mc, "_walk_tree")
    await _cart(tmp_path).update_full()
    assert seen and all(t is not threading.current_thread() for t in seen)


@pytest.mark.asyncio
async def test_merkle_warm_walk_reads_no_unchanged_file(monkeypatch, tmp_path):
    _tree(tmp_path)
    cart = _cart(tmp_path)
    cold = await cart.update_full()
    root_hash = cart.current_root_hash()
    hashed = []
    real = mc.hash_file_content
    monkeypatch.setattr(mc, "hash_file_content", lambda b: hashed.append(1) or real(b))
    assert await cart.update_full() == set()
    assert hashed == []                                   # nothing re-read
    assert cart.current_root_hash() == root_hash and len(cold) == 3
    (tmp_path / "pkg" / "m1.py").write_text("x = 'changed'\n")
    assert await cart.update_full() == {"pkg/m1.py"}
    assert hashed == [1]                                  # only the changed one


@pytest.mark.asyncio
async def test_merkle_delta_equals_a_cold_walk(tmp_path):
    _tree(tmp_path)
    cart = _cart(tmp_path)
    await cart.update_full()
    (tmp_path / "pkg" / "m0.py").write_text("y = 1\n")
    await cart.update_full()
    cold = mc._walk_tree(str(tmp_path), ("pkg",), frozenset(), None, 0.0)
    assert cart.current_root_hash() == cold.hash


def test_merkle_never_reuses_a_racily_clean_file(tmp_path):
    (tmp_path / "pkg").mkdir()
    f = tmp_path / "pkg" / "a.py"
    f.write_text("a\n")
    prior = mc._walk_tree(str(tmp_path), ("pkg",), frozenset(), None, 0.0)
    leaf = prior.children["pkg"].children["a.py"]
    # Same size and mtime, different content: only the reuse bound decides.
    f.write_text("b\n")
    _os.utime(f, (leaf.mtime, leaf.mtime))
    racy = mc._walk_tree(str(tmp_path), ("pkg",), frozenset(), prior, leaf.mtime)
    assert racy.children["pkg"].children["a.py"].hash != leaf.hash


@pytest.mark.asyncio
async def test_merkle_persistence_runs_off_the_loop(monkeypatch, tmp_path):
    _tree(tmp_path)
    cart = _cart(tmp_path)
    seen = _thread_spy(monkeypatch, cart._store, "write_current")
    await cart.update_full()
    assert seen and all(t is not threading.current_thread() for t in seen)


# -- predictive engine ------------------------------------------------------


def test_branch_complexities_reuse_unchanged_files(monkeypatch, tmp_path):
    (tmp_path / "a.py").write_text("if x:\n    pass\n")
    first = pe._branch_complexities(str(tmp_path), ("a.py",), {})
    assert first["a.py"][2] == 1
    monkeypatch.setattr(pe.ast, "parse", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    assert pe._branch_complexities(str(tmp_path), ("a.py",), first) == first


def test_velocity_parses_nothing_on_the_loop():
    calls = _direct_calls(pe.PredictiveRegressionEngine._velocity)
    assert "parse" not in calls and "create_subprocess_exec" not in calls
    assert {"offload", "_run_git_rc_ex"} <= calls


# -- walkers: the generator steps off the loop -------------------------------


@pytest.mark.asyncio
async def test_iter_offloaded_pulls_batches_off_the_loop(monkeypatch):
    seen = _thread_spy(monkeypatch, cfio, "_take_batch")
    checkpoints = []

    async def cp(label):
        checkpoints.append(label)

    monkeypatch.setattr(elg, "cooperative_checkpoint", cp)
    got = [x async for x in cfio.iter_offloaded(iter(range(7)), every_n=3)]
    assert got == list(range(7))
    assert len(seen) == 3 and all(t is not threading.current_thread() for t in seen)
    assert len(checkpoints) == 2                         # between full batches


@pytest.mark.asyncio
async def test_iter_offloaded_ends_on_a_fault():
    def broken():
        yield 1
        raise OSError("gone")

    assert [x async for x in cfio.iter_offloaded(broken(), every_n=1)] == [1]


@pytest.mark.asyncio
async def test_cooperative_file_walk_steps_off_the_loop(monkeypatch, tmp_path):
    _tree(tmp_path)
    seen = _thread_spy(monkeypatch, cfio, "_take_batch")
    got = [p async for p in cfio.iter_files_cooperative(tmp_path, pattern="*.py")]
    assert len(got) == 3
    assert seen and all(t is not threading.current_thread() for t in seen)


def test_the_advisor_walks_go_through_iter_offloaded():
    for fn in (oa.OperationAdvisor._compute_blast_radius_async_ex,
               oa.OperationAdvisor._localized_blast_lower_bound_async):
        calls = _direct_calls(fn)
        assert "iter_offloaded" in calls and "cooperative_yield_every_n_async" not in calls


def test_git_work_tree_top_is_asked_once_per_ttl(monkeypatch, tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    bw._TOP_CACHE.clear()
    bw._IGNORED_CACHE.clear()
    runs = []
    real = subprocess.run

    def counting(argv, *a, **k):
        runs.append(argv[argv.index("-C") + 2] if "-C" in argv else argv)
        return real(argv, *a, **k)

    monkeypatch.setattr(subprocess, "run", counting)
    bw.vcs_ignored_dirs(tmp_path)
    first = list(runs)
    bw.vcs_ignored_dirs(tmp_path)
    assert "rev-parse" in first and runs == first        # nothing re-asked


# -- prompt prefetch at every async builder seam -----------------------------


@pytest.mark.asyncio
async def test_ensure_prefetch_recomputes_off_loop_when_inputs_move(monkeypatch, tmp_path):
    computed = []

    async def section(fn, *args, cpu_bound):
        computed.append(fn.__name__)
        return f"<{fn.__name__}>"

    monkeypatch.setattr(pp, "_section", section)
    ctx = _types.SimpleNamespace(target_files=("a.py",), description="one",
                                 prompt_prefetch=None, op_id="op")
    await pp.ensure_prompt_prefetch(ctx, tmp_path)
    assert pp.prefetched(ctx, pp.RELEVANT_EXPERIENCE, tmp_path) == "<render_relevant_context>"
    n = len(computed)
    await pp.ensure_prompt_prefetch(ctx, tmp_path)
    assert len(computed) == n                            # matching: nothing computed
    ctx.description = "two"
    assert pp.prefetched(ctx, pp.SIGNATURE_ANCHOR, tmp_path) is None
    await pp.ensure_prompt_prefetch(ctx, tmp_path)
    assert len(computed) == 2 * n
    assert pp.prefetched(ctx, pp.SIGNATURE_ANCHOR, tmp_path) == "<build_signature_anchor>"


def test_every_async_builder_seam_ensures_the_prefetch():
    from backend.core.ouroboros.governance import doubleword_provider as dw
    from backend.core.ouroboros.governance import providers as pv
    builders = {"_build_codegen_prompt", "_build_lean_codegen_prompt"}
    for mod in (pv, dw):
        for node in _ast.walk(_ast.parse(_inspect.getsource(mod))):
            if not isinstance(node, _ast.AsyncFunctionDef):
                continue
            calls = {getattr(c.func, "id", getattr(c.func, "attr", ""))
                     for c in _ast.walk(node) if isinstance(c, _ast.Call)}
            if calls & builders:
                assert "ensure_prompt_prefetch" in calls, f"{mod.__name__}.{node.name}"


# -- promotion gate: no git and no AST on the loop ---------------------------


def test_promotion_gate_async_paths_call_no_sync_reader():
    sync_readers = {"_git", "_touched_files", "_file_at", "_test_paths_for",
                    "_check_provenance", "_check_structure", "_check_semantic_delta",
                    "gc_stale_worktrees", "_commit_message", "_static_checks"}
    for node in _ast.walk(_ast.parse(_inspect.getsource(apg))):
        if isinstance(node, _ast.AsyncFunctionDef) and node.name != "_off":
            for c in _ast.walk(node):
                if isinstance(c, _ast.Call) and isinstance(c.func, _ast.Name):
                    assert c.func.id not in sync_readers, f"{node.name} calls {c.func.id}"


@pytest.mark.asyncio
async def test_promotion_static_checks_run_on_the_process_pool(monkeypatch, tmp_path):
    seen = []

    async def fake_offload(fn, *args, cpu_bound=False, **kw):
        seen.append((fn.__name__, cpu_bound))
        if fn.__name__ == "_static_checks":
            return (apg.Finding("exists", False, "no"),)
        return fn(*args, **kw)

    monkeypatch.setattr(cfio, "offload", fake_offload)
    out = await apg.verify_commit("deadbeef", repo_root=tmp_path, branch="b")
    assert out[0].check == "exists" and ("_static_checks", True) in seen


# -- the rest: each site's sync work leaves the loop -------------------------


def test_validate_detects_the_type_checker_off_the_loop():
    from backend.core.ouroboros.governance.phase_runners import validate_runner as vr
    src = _inspect.getsource(vr)
    assert "offload(_lsp.detect_checker_sync)" in src
    assert "_lsp.detect_checker_sync()" not in src


def test_web_intel_discovers_and_parses_off_the_loop():
    # #70742 (d7ad560c9f) replaced _check_pypi_advisories with per-release
    # reads through _get_json; the PyPI document is fetched there, so that is
    # where the parse must stay off the loop (no resp.json on the loop).
    from backend.core.ouroboros.governance.intake.sensors import web_intelligence_sensor as wis
    scan = _direct_calls(wis.WebIntelligenceSensor.scan_once)
    fetch = _direct_calls(wis.WebIntelligenceSensor._get_json)
    assert "offload" in scan and "_installed_packages" not in scan
    assert "installed_distributions" not in scan and "read_manifests" not in scan
    assert "offload" in fetch and "json" not in fetch and "loads" not in fetch


@pytest.mark.asyncio
async def test_work_orders_read_the_roadmap_off_the_loop(monkeypatch):
    from backend.core.ouroboros.governance import delegated_provenance as dp
    seen = _thread_spy(monkeypatch, dp, "_verified_roadmap")
    await dp.prime_verified_roadmap()
    assert seen and all(t is not threading.current_thread() for t in seen)
    from backend.core.ouroboros.governance.intake.sensors import work_order_sensor as wos
    assert "prime_verified_roadmap" in _direct_calls(wos.WorkOrderSensor.scan_once)


def test_drift_cycle_reaches_the_store_only_off_the_loop():
    calls = _direct_calls(ido.InvariantDriftObserver.run_one_cycle)
    assert not {"append_history", "load_baseline", "_compute_gradient_drift"} & calls
    assert "offload" in calls


@pytest.mark.asyncio
async def test_resource_snapshot_reads_the_host_off_the_loop(monkeypatch):
    mon = rm.ResourceMonitor()
    seen = _thread_spy(monkeypatch, mon, "_host_readings")
    snap = await mon.snapshot()
    assert snap.collector_status in ("ok", "partial")
    assert seen and all(t is not threading.current_thread() for t in seen)


@pytest.mark.asyncio
async def test_cooperative_advice_scores_off_the_loop(monkeypatch, tmp_path):
    adv = oa.OperationAdvisor(project_root=tmp_path)
    seen = []

    def spy(*a, **k):
        seen.append(threading.current_thread())
        return "advice"

    monkeypatch.setattr(adv, "advise", spy)

    async def blast(*a, **k):
        return 0, "measured"

    monkeypatch.setattr(adv, "_compute_blast_radius_async_ex", blast)
    assert await adv._advise_async_cooperative(("a.py",), "d", "op") == "advice"
    assert seen and seen[0] is not threading.current_thread()


@pytest.mark.asyncio
async def test_exemplar_safety_check_runs_off_the_loop(monkeypatch, tmp_path):
    seen = []

    def safe(cand, root):
        seen.append(threading.current_thread())
        return True

    monkeypatch.setattr(tx, "_safe_to_run", safe)
    assert await tx._safe_to_run_off_loop(object(), tmp_path) is True
    assert seen and seen[0] is not threading.current_thread()


def test_boot_route_discovery_and_croniter_import_leave_the_loop():
    from backend.core.ouroboros.governance import event_channel as ech
    from backend.core.ouroboros.governance.intake.sensors import scheduled_sensor as ss
    assert "discover_and_mount_observability_routes" not in _direct_calls(ech.EventChannelServer.start)
    assert "offload" in _direct_calls(ss.ScheduledTriggerSensor.start)
