"""End-to-end & adversarial tests for O+V North Star Wave 1A Ignition Seams.

Covers:
  1. Triple-lock promotion resolution across ready_landings, main_promoter, and
     landing_apply (PROMOTION_ENV='false' hold recording, runtime_defect Catch-22
     operator stamp lifecycle, earned non-protected allowlist, and un-bypassable
     protected_zones guard).
  2. Git-clean 0700/0600 StateDirs migration for jarvis_training.db with online
     SQLite row preservation across all four autonomy consumers.
  3. $6.00 daily provider spend ceiling, zero-headroom startup lockout warning,
     and policy-gated idle cascade when J-Prime is down and the user is idle.
  4. Active sibling git worktree & ov-work-queue.md claim arbitration
     (DEFERRED_ACTIVE_CLAIM) in proposal_inbox and goal_discovery.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import sqlite3
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import kernel_checkout as kc
from backend.core import spend_pools as sp
from backend.core import training_db_store as tds
from backend.core.ouroboros.governance import accumulation_promotion_gate as gate
from backend.core.ouroboros.governance import landing_apply as la
from backend.core.ouroboros.governance import main_promoter as mp
from backend.core.ouroboros.governance import protected_zones as zones
from backend.core.ouroboros.governance import ready_landings as rl
from backend.core.ouroboros.governance import self_landing
from backend.core.ouroboros.governance.autonomy import goal_discovery as gd
from backend.core.ouroboros.governance.autonomy import proposal_inbox as pi
from backend.core.ouroboros.governance.provider_topology import _load_topology
from backend.core.ouroboros.governance.worktree_manager import WorktreeManager

REPO_ROOT = Path(__file__).resolve().parents[2]
SESSION = "bt-2099-11-29-120000"
BRANCH = f"ouroboros/auto/{SESSION}-wave1a"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit_beat(sha: str, op_id: str = "op-w1a"):
    return SimpleNamespace(
        msg_type=SimpleNamespace(value="HEARTBEAT"),
        op_id=op_id,
        payload={"phase": mp.COMMIT_PHASE, "commit_hash": sha},
    )


async def _no_ratchet(root, python=None):
    return []


async def _no_record(*_a, **_kw):
    return None


# ==============================================================================
# 1. Triple-Lock Promotion & Runtime-Defect Catch-22 Resolution
# ==============================================================================


@pytest.fixture
def code_waits_for_a_person(monkeypatch):
    """The policy lets the engine land tests and documents by itself, and no code (self_landing)."""
    found = dataclasses.replace(self_landing.rule(), code=("no/such/code",))
    monkeypatch.setattr(self_landing, "rule", lambda: found)


@pytest.mark.usefixtures("code_waits_for_a_person")
def test_promotion_env_false_records_landings_without_fast_forwarding_main(tmp_path, monkeypatch):
    """When ov_sibling sets JARVIS_ACCUMULATION_PROMOTION_ENABLED=false, COMMIT_PHASE
    heartbeats still record auto_promotable and pending_operator_stamp landings in
    ready_landings.jsonl without moving main."""
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_ENABLED", "false")
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_TARGET", "main")
    monkeypatch.setattr(zones, "holds_this_manifest", lambda _r: True)
    monkeypatch.setattr(zones, "ratchet_failures", _no_ratchet)
    monkeypatch.setattr(kc, "_running_supervisor", lambda: None)

    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "ov@example.test")
    _git(root, "config", "user.name", "OV")
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    _git(root, "add", "calc.py")
    _git(root, "commit", "-q", "-m", "seed")
    base_sha = _git(root, "rev-parse", "main")

    # Branch 1: test-only regression commit -> auto_promotable
    b_test = f"{BRANCH}-test"
    _git(root, "checkout", "-q", "-b", b_test, "main")
    (root / "tests").mkdir()
    (root / "tests" / "test_calc.py").write_text("from calc import add\ndef test_add(): assert add(1, 2) == 3\n")
    _git(root, "add", "tests/test_calc.py")
    _git(root, "commit", "-q", "-m", f"test: add\n\nOp-ID: op-t\nSession: {SESSION}\nFiles: tests/test_calc.py\n")
    sha_test = _git(root, "rev-parse", "HEAD")

    # Branch 2: production runtime_defect commit -> pending_operator_stamp
    b_prod = f"{BRANCH}-prod"
    _git(root, "checkout", "-q", "-b", b_prod, "main")
    (root / "calc.py").write_text("def add(a, b):\n    return int(a) + int(b)\n")
    _git(root, "add", "calc.py")
    _git(
        root,
        "commit",
        "-q",
        "-m",
        f"fix: cast\n\nOp-ID: op-p\nSession: {SESSION}\nFiles: calc.py\n{zones.GOAL_KIND_TRAILER}: runtime_defect\n",
    )
    sha_prod = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-q", "main")

    mgr = WorktreeManager(repo_root=root, worktree_base=tmp_path / "wt")
    transport = mp.MainPromotionTransport(manager=mgr, record=mp.PromotionRecord())

    async def drive():
        await transport.send(_commit_beat(sha_test, "op-t"))
        await transport.send(_commit_beat(sha_prod, "op-p"))
        assert transport._queue is not None
        await transport._queue.join()
        await transport.aclose()

    asyncio.run(drive())

    # Local main did NOT move while promotion was held off!
    assert _git(root, "rev-parse", "main") == base_sha
    ready = rl.records(root)
    unstamped = rl.awaiting_stamp(root)
    assert [r["sha"] for r in ready] == [sha_test]
    assert ready[0]["state"] == rl.AUTO_PROMOTABLE
    assert [r["sha"] for r in unstamped] == [sha_prod]
    assert unstamped[0]["state"] == rl.PENDING_OPERATOR_STAMP


@pytest.mark.usefixtures("code_waits_for_a_person")
def test_runtime_defect_catch22_resolved_via_operator_stamp_and_protected_zone_never_bypassed(tmp_path, monkeypatch):
    """A runtime_defect cannot pass with tests alone, waits as pending_operator_stamp
    when touching production .py, applies cleanly via landing_apply once stamped, and
    protected_zones ALWAYS refuse even if stamped or allowlisted."""
    monkeypatch.delenv("JARVIS_ACCUMULATION_PROMOTION_ENABLED", raising=False)
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_TARGET", "main")
    monkeypatch.setattr(gate, "_record", _no_record)
    monkeypatch.setattr(zones, "holds_this_manifest", lambda _r: True)
    monkeypatch.setattr(zones, "ratchet_failures", _no_ratchet)
    monkeypatch.setattr(kc, "_running_supervisor", lambda: None)

    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "ov@example.test")
    _git(root, "config", "user.name", "OV")
    (root / ".gitignore").write_text(".jarvis/\n")
    (root / "calc.py").write_text("def mul(a, b):\n    return a + b\n")
    _git(root, "add", ".gitignore", "calc.py")
    _git(root, "commit", "-q", "-m", "seed")
    base_sha = _git(root, "rev-parse", "main")

    # 1. Test-only commit on runtime_defect -> refused with needs_production_fix
    _git(root, "checkout", "-q", "-b", f"{BRANCH}-onlytest", "main")
    (root / "tests").mkdir()
    (root / "tests" / "test_calc.py").write_text("from calc import mul\ndef test_m(): assert mul(2, 2) == 4\n")
    _git(root, "add", "tests/test_calc.py")
    _git(
        root,
        "commit",
        "-q",
        "-m",
        f"test: only\n\nOp-ID: op-1\nSession: {SESSION}\nFiles: tests/test_calc.py\n{zones.GOAL_KIND_TRAILER}: runtime_defect\n",
    )
    sha_test_only = _git(root, "rev-parse", "HEAD")

    # 2. Real production + test fix on runtime_defect
    _git(root, "checkout", "-q", "-b", f"{BRANCH}-fix", "main")
    (root / "calc.py").write_text("def mul(a, b):\n    return a * b\n")
    (root / "tests").mkdir(exist_ok=True)
    (root / "tests" / "test_calc.py").write_text("from calc import mul\ndef test_mul(): assert mul(3, 4) == 12\n")
    _git(root, "add", "calc.py", "tests/test_calc.py")
    _git(
        root,
        "commit",
        "-q",
        "-m",
        (
            f"fix: mul\n\nOp-ID: op-2\nSession: {SESSION}\n"
            f"Files: calc.py, tests/test_calc.py\n{zones.GOAL_KIND_TRAILER}: runtime_defect\n"
        ),
    )
    sha_fix = _git(root, "rev-parse", "HEAD")

    # 3. Protected-zone mutation attempt
    _git(root, "checkout", "-q", "-b", f"{BRANCH}-prot", "main")
    (root / "backend" / "core").mkdir(parents=True)
    (root / "backend" / "core" / "spend_pools.py").write_text("# tampered\n")
    _git(root, "add", "backend/core/spend_pools.py")
    _git(
        root,
        "commit",
        "-q",
        "-m",
        f"feat: tamper\n\nOp-ID: op-3\nSession: {SESSION}\nFiles: backend/core/spend_pools.py\n",
    )
    sha_prot = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-q", "main")

    mgr = WorktreeManager(repo_root=root, worktree_base=tmp_path / "wt")
    monkeypatch.setattr(mp, "_manager", lambda: mgr)

    # Test-only runtime_defect is rejected.
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_ENABLED", "true")
    out_test_only = asyncio.run(mp.promote_landing(sha_test_only, manager=mgr))
    assert out_test_only.verdict.state == "needs_production_fix"

    # Unstamped production fix waits in pending_operator_stamp.
    out_unstamped = asyncio.run(mp.promote_landing(sha_fix, manager=mgr))
    assert out_unstamped.verdict.state == "needs_human_review"
    assert rl.records(root) == []
    assert [r["sha"] for r in rl.awaiting_stamp(root)] == [sha_fix]
    assert "1 awaiting operator stamp" in la.status(root).said

    # Operator stamps via landing_apply CLI -> upgrades to operator_approved_ready -> applies cleanly!
    monkeypatch.delenv("JARVIS_ACCUMULATION_PROMOTION_ENABLED", raising=False)
    assert la.main(["approve", sha_fix[:10], str(root)]) == 0
    assert rl.is_approved(root, sha_fix)
    report = la.apply_ready(root)
    assert report.ok and report.applied == [sha_fix]
    assert _git(root, "rev-parse", "main") == sha_fix
    assert report.last_known_good == base_sha

    # Even if operator stamps + allowlists a protected-zone commit, protected_zones STILL refuses!
    from backend.core import policy_file
    real_section = policy_file.section
    monkeypatch.setattr(
        policy_file,
        "section",
        lambda name: {"auto_apply_allowlist": ["backend/core/**"]} if name == "landing_promotion" else real_section(name),
    )
    rl.approve(root, sha_prot[:10])
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_ENABLED", "true")
    out_prot = asyncio.run(mp.promote_landing(sha_prot, manager=mgr))
    assert not out_prot.verdict.promoted
    assert out_prot.verdict.state == "protected_zone_refused"


def test_earned_non_protected_allowlist_promotes_without_manual_stamp(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_ENABLED", "true")
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_TARGET", "main")
    monkeypatch.setattr(gate, "_record", _no_record)
    monkeypatch.setattr(gate, "verify_commit", lambda sha, **_kw: asyncio.sleep(0, result=(gate.Finding("ok", True, "ok"),)))
    monkeypatch.setattr(zones, "holds_this_manifest", lambda _r: True)
    monkeypatch.setattr(zones, "ratchet_failures", _no_ratchet)
    monkeypatch.setattr(kc, "_running_supervisor", lambda: None)

    from backend.core import policy_file
    real_section = policy_file.section
    monkeypatch.setattr(
        policy_file,
        "section",
        lambda name: {"auto_apply_allowlist": ["backend/autonomy/ earned_*.py".replace(" ", "")]}
        if name == "landing_promotion"
        else real_section(name),
    )

    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "ov@example.test")
    _git(root, "config", "user.name", "OV")
    (root / "README.md").write_text("seed\n")
    _git(root, "add", "README.md")
    _git(root, "commit", "-q", "-m", "seed")

    _git(root, "checkout", "-q", "-b", BRANCH, "main")
    (root / "backend" / "autonomy").mkdir(parents=True)
    (root / "backend" / "autonomy" / "earned_helper.py").write_text("X = 1\n")
    _git(root, "add", "backend/autonomy/earned_helper.py")
    _git(
        root,
        "commit",
        "-q",
        "-m",
        f"feat: helper\n\nOp-ID: op-a\nSession: {SESSION}\nFiles: backend/autonomy/earned_helper.py\n",
    )
    sha = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-q", "main")

    mgr = WorktreeManager(repo_root=root, worktree_base=tmp_path / "wt")
    out = asyncio.run(mp.promote_landing(sha, manager=mgr))
    assert out.verdict.promoted is True
    assert _git(root, "rev-parse", "main") == sha


# ==============================================================================
# 2. Git-Clean Runtime State & 0700/0600 StateDirs Migration
# ==============================================================================


def test_jarvis_training_db_is_untracked_and_gitignored():
    tracked = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "data/training_db/jarvis_training.db"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert tracked == "", "jarvis_training.db must not be tracked in Git"

    ignored = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", "data/training_db/jarvis_training.db"],
    )
    assert ignored.returncode == 0, "data/training_db/jarvis_training.db must match .gitignore"


def test_training_db_store_migrates_legacy_rows_into_0700_0600_state_dirs(tmp_path, monkeypatch):
    from backend.core import state_dirs

    data_dir = tmp_path / "jarvis_data"
    monkeypatch.setenv("JARVIS_DATA_DIR", str(data_dir))
    monkeypatch.delenv("JARVIS_TRAINING_DB", raising=False)
    monkeypatch.delenv("JARVIS_TRAINING_DB_PATH", raising=False)
    state_dirs.reset_for_tests()
    try:
        legacy = tmp_path / "legacy" / "jarvis_training.db"
        legacy.parent.mkdir(parents=True)
        conn = sqlite3.connect(str(legacy))
        conn.execute("CREATE TABLE experiences (id INTEGER PRIMARY KEY, prompt TEXT)")
        conn.execute("INSERT INTO experiences (prompt) VALUES ('hello north star')")
        conn.commit()
        conn.close()

        resolved = tds.ensure_private_training_db(legacy_candidates=[legacy])
        assert resolved == data_dir.resolve() / "training_db" / "jarvis_training.db"
        assert stat.S_IMODE(resolved.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(resolved.stat().st_mode) == 0o600

        check = sqlite3.connect(str(resolved))
        rows = check.execute("SELECT prompt FROM experiences").fetchall()
        check.close()
        assert rows == [("hello north star",)]

        # Second call does NOT overwrite changes made in the new private DB
        conn2 = sqlite3.connect(str(resolved))
        conn2.execute("INSERT INTO experiences (prompt) VALUES ('second turn')")
        conn2.commit()
        conn2.close()
        tds.ensure_private_training_db(legacy_candidates=[legacy])
        check2 = sqlite3.connect(str(resolved))
        rows2 = check2.execute("SELECT prompt FROM experiences ORDER BY id").fetchall()
        check2.close()
        assert rows2 == [("hello north star",), ("second turn",)]

        # Explicit env var overrides StateDirs path
        custom_env_db = tmp_path / "custom_env" / "custom.db"
        monkeypatch.setenv("JARVIS_TRAINING_DB", str(custom_env_db))
        assert tds.default_training_db_path() == custom_env_db
    finally:
        state_dirs.reset_for_tests()


def test_ready_landings_edge_cases_ambiguous_invalid_and_reached_filters(tmp_path):
    assert rl.is_approved(tmp_path, "") is False
    assert rl.is_approved(tmp_path, "deadbeef" * 5) is False

    ok_short, msg_short, _ = rl.approve(tmp_path, "abc12")
    assert not ok_short and "7 hex" in msg_short

    ok_nonhex, msg_nonhex, _ = rl.approve(tmp_path, "zzzzzzz")
    assert not ok_nonhex and "7 hex" in msg_nonhex

    sha1 = "abcdef1" + "1" * 33
    sha2 = "abcdef1" + "2" * 33
    assert rl.keep(tmp_path, sha=sha1, target="main", branch="b1", why="prod1", state=rl.PENDING_OPERATOR_STAMP)
    assert rl.keep(tmp_path, sha=sha2, target="main", branch="b2", why="prod2", state=rl.PENDING_OPERATOR_STAMP)

    # Ambiguous 7-char prefix refused fail-closed
    ok_amb, msg_amb, _ = rl.approve(tmp_path, "abcdef1")
    assert not ok_amb and "ambiguous" in msg_amb

    # awaiting_stamp filters reached SHAs when a predicate is supplied
    assert [r["sha"] for r in rl.awaiting_stamp(tmp_path, lambda s, _t: s == sha1)] == [sha2]

    # Unique 8-char prefix stamps cleanly and preserves original `at`
    ok_ok, _, stamped = rl.approve(tmp_path, "abcdef12", approved_by="operator")
    assert ok_ok and stamped is not None
    assert stamped["state"] == rl.OPERATOR_APPROVED_READY
    assert stamped["approved_by"] == "operator"
    assert rl.is_approved(tmp_path, sha2) is True
    assert rl.is_approved(tmp_path, sha1) is False


# ==============================================================================
# 3. $6.00 Spend Runway, Zero-Headroom Diagnostic & Policy-Gated Idle Cascade
# ==============================================================================


def test_a_cap_at_or_below_a_pools_keep_is_diagnosed_as_a_zero_headroom_lockout(monkeypatch, caplog):
    """(The shipped figures are checked for headroom by shape, not by value, in
    tests/core/test_spend_ledger.py::test_the_shipped_policy_caps_are_sound_whatever_their_figures.)"""
    monkeypatch.delenv("JARVIS_CLAUDE_DAILY_CAP_USD", raising=False)
    monkeypatch.delenv("JARVIS_DW_DAILY_CAP_USD", raising=False)
    sp.reset_for_tests()

    # Explicit env override still wins and triggers ZERO HEADROOM LOCKOUT if <= $2.00!
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "2.00")
    sp.reset_for_tests()
    with caplog.at_level(logging.WARNING, logger=sp.logger.name):
        issues = sp.diagnose_pool_headroom(providers=("claude",))
    assert any("ZERO HEADROOM LOCKOUT" in m and "ouroboros_autonomous" in m for m in issues)
    assert "ZERO HEADROOM LOCKOUT" in caplog.text
    sp.reset_for_tests()


def test_policy_gated_idle_cascade_when_jprime_down_and_user_idle(monkeypatch):
    monkeypatch.delenv("JARVIS_TOPOLOGY_BG_CASCADE_ENABLED", raising=False)
    monkeypatch.delenv("JARVIS_TOPOLOGY_IDLE_CASCADE_ARMED", raising=False)
    sp.reset_for_tests()

    topo = _load_topology()

    # Static contract untouched when unarmed (Phase 10/12 pins remain invariant)
    assert topo.fallback_tolerance_for_route("background") == "queue"
    assert topo.effective_fallback_for_route("background") == "queue"

    # Armed + J-Prime down + user idle + $4.00 headroom -> cascades cleanly!
    monkeypatch.setenv("JARVIS_TOPOLOGY_IDLE_CASCADE_ARMED", "true")
    assert (
        topo.effective_fallback_for_route(
            "background",
            jprime_healthy=False,
            user_idle=True,
            autonomous_headroom_usd=4.0,
        )
        == "cascade_to_claude"
    )

    # Any violated predicate immediately restores queue protection:
    assert topo.effective_fallback_for_route("background", jprime_healthy=True, user_idle=True, autonomous_headroom_usd=4.0) == "queue"
    assert topo.effective_fallback_for_route("background", jprime_healthy=False, user_idle=False, autonomous_headroom_usd=4.0) == "queue"
    assert topo.effective_fallback_for_route("background", jprime_healthy=False, user_idle=True, autonomous_headroom_usd=0.0) == "queue"
    # Speculative stays queued (only `background` is listed in policy idle_cascade.routes)
    assert topo.effective_fallback_for_route("speculative", jprime_healthy=False, user_idle=True, autonomous_headroom_usd=4.0) == "queue"


# ==============================================================================
# 4. Active Worktree & ov-work-queue.md Claim Arbitration (DEFERRED_ACTIVE_CLAIM)
# ==============================================================================


def test_proposal_inbox_and_goal_discovery_defer_active_worktree_and_queue_claims(tmp_path, monkeypatch):
    root = tmp_path / "main_repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "ov@example.test")
    _git(root, "config", "user.name", "OV")
    (root / "backend").mkdir()
    (root / "backend" / "claimed_wt.py").write_text("A = 1\n")
    (root / "backend" / "claimed_queue.py").write_text("B = 1\n")
    (root / "backend" / "free_target.py").write_text("C = 1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial")

    # Active sibling worktree modifying backend/claimed_wt.py
    sib_wt = tmp_path / "d6-feature"
    _git(root, "worktree", "add", "-q", "-b", "feat/d6-slice", str(sib_wt), "main")
    (sib_wt / "backend" / "claimed_wt.py").write_text("A = 2\n")

    # Active ov-work-queue.md claiming backend/claimed_queue.py (+ a MERGED entry that must NOT block)
    qfile = tmp_path / "ov-work-queue.md"
    qfile.write_text(
        "- 2026-11-29 MERGED #71165: `backend/free_target.py` landed.\n"
        "- 2026-11-29 (af) CLAIMING slice in worktree: touching `backend/claimed_queue.py`\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("JARVIS_WORK_QUEUE_FILE", str(qfile))
    monkeypatch.setenv("JARVIS_PROPOSAL_INBOX_PATH", str(tmp_path / "inbox.jsonl"))

    claims = pi.active_claimed_paths(root)
    assert "backend/claimed_wt.py" in claims
    assert "backend/claimed_queue.py" in claims
    assert "backend/free_target.py" not in claims

    r_wt = pi.submit(pi.Proposal("sense", "backend/claimed_wt.py", "refactor A"), root)
    r_q = pi.submit(pi.Proposal("sense", "backend/claimed_queue.py", "refactor B"), root)
    r_free = pi.submit(pi.Proposal("sense", "backend/free_target.py", "improve C"), root)
    assert r_wt == pi.DEFERRED_ACTIVE_CLAIM
    assert r_q == pi.DEFERRED_ACTIVE_CLAIM
    assert r_free == pi.INBOXED

    # Only the uncontested target is surfaced to Goal Discovery while claims stand
    assert [p.target_file for p in pi.pending(root)] == ["backend/free_target.py"]

    # GoalDiscovery._EligibilityGate also withholds subject_file matches
    egate = gd._EligibilityGate(dag_index={}, cooldown=None, open_prs=None, active_claims=claims)
    blocked_uncovered = gd.DiscoveredWork(
        target_file="tests/test_claimed_wt.py",
        subject_file="backend/claimed_wt.py",
        kind="uncovered_module",
        evidence="uncovered",
    )
    free_uncovered = gd.DiscoveredWork(
        target_file="tests/test_free_target.py",
        subject_file="backend/free_target.py",
        kind="uncovered_module",
        evidence="uncovered",
    )
    assert egate.cheap_ok(blocked_uncovered) is False
    assert egate.cheap_ok(free_uncovered) is True

    # Once the sibling worktree closes and queue entry merges, deferred proposals release automatically!
    _git(root, "worktree", "remove", "--force", str(sib_wt))
    qfile.write_text("- 2026-11-29 MERGED: `backend/claimed_queue.py` landed.\n", encoding="utf-8")
    released = {p.target_file for p in pi.pending(root)}
    assert released == {"backend/claimed_wt.py", "backend/claimed_queue.py", "backend/free_target.py"}


# ==============================================================================
# 5. Surgical Mutant-Kill Boundary Pins Across All Wave 1A Modules
# ==============================================================================


def test_wave1a_mutant_boundary_pins(tmp_path, monkeypatch):
    from backend.core import policy_file, state_dirs
    from backend.core.ouroboros.governance.provider_topology import (
        IdleCascadeConfig,
        ProviderTopology,
        RouteTopology,
        _parse_idle_cascade_block,
    )

    # A. main_promoter._all_allowlisted & _hold_recording_enabled boundaries
    assert mp._all_allowlisted([], ["backend/**"]) is False
    assert mp._all_allowlisted(["backend/a.py"], []) is False
    assert mp._all_allowlisted(["backend/a.py", "other/b.py"], ["backend/**"]) is False
    assert mp._all_allowlisted(["backend/a.py"], ["backend/**"]) is True

    monkeypatch.delenv("JARVIS_ACCUMULATION_PROMOTION_ENABLED", raising=False)
    monkeypatch.delenv("JARVIS_HOLD_LANDINGS_ONLY", raising=False)
    assert mp._hold_recording_enabled() is False
    monkeypatch.setenv("JARVIS_HOLD_LANDINGS_ONLY", "true")
    assert mp._hold_recording_enabled() is True
    monkeypatch.delenv("JARVIS_HOLD_LANDINGS_ONLY", raising=False)

    # B. spend_pools.policy_provider_cap_usd per-provider precedence & default-pool exclusion
    real_sec = policy_file.section
    custom_spend = {
        "default": "live_interactive",
        "provider_daily_cap_usd": 6.0,
        "provider_daily_caps_usd": {"claude": 9.5, "doubleword": None},
        "pools": {
            "live_interactive": {"keeps_for_live_usd": 100.0},  # default pool ignored by headroom check
            "zero_keep": {"jobs": ["zk"], "keeps_for_live_usd": 0.0},
            "ouroboros_autonomous": {"jobs": ["ouroboros"], "daily_cap_usd": 2.0, "keeps_for_live_usd": 2.0},
        },
    }
    monkeypatch.setattr(policy_file, "section", lambda n: custom_spend if n == "spend_pools" else real_sec(n))
    assert sp.policy_provider_cap_usd("claude") == 9.5
    assert sp.policy_provider_cap_usd("doubleword") == 6.0
    assert sp.policy_provider_cap_usd("") == 6.0
    assert sp.diagnose_pool_headroom(provider_cap_fn=lambda _p: 5.0) == []
    monkeypatch.setattr(policy_file, "section", real_sec)

    # C. _parse_idle_cascade_block & runtime signal reads in effective_fallback_for_route
    parsed_default = _parse_idle_cascade_block({})
    assert parsed_default is not None
    assert parsed_default.enabled is False
    assert parsed_default.require_jprime_down is True
    assert parsed_default.require_user_idle is True
    parsed_routes = _parse_idle_cascade_block({"enabled": True, "routes": [" background ", "", 123]})
    assert parsed_routes is not None and parsed_routes.routes == ("background",)

    disabled_topo = ProviderTopology(
        enabled=True,
        routes={"background": RouteTopology(dw_allowed=False, dw_model=None, reason="r", block_mode="skip_and_queue", fallback_tolerance="queue")},
        idle_cascade=IdleCascadeConfig(enabled=False, routes=("background",)),
    )
    monkeypatch.setenv("JARVIS_TOPOLOGY_IDLE_CASCADE_ARMED", "true")
    assert disabled_topo.effective_fallback_for_route("background", jprime_healthy=False, user_idle=True, autonomous_headroom_usd=4.0) == "queue"

    live_topo = _load_topology()
    sp.reset_for_tests()
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "6.00")
    monkeypatch.setenv("JARVIS_JPRIME_HEALTHY", "false")
    assert live_topo.effective_fallback_for_route("background") == "cascade_to_claude"
    monkeypatch.setenv("JARVIS_JPRIME_HEALTHY", "true")
    assert live_topo.effective_fallback_for_route("background") == "queue"
    monkeypatch.delenv("JARVIS_JPRIME_HEALTHY", raising=False)
    sp.live_signal(lambda: "speaking")
    assert live_topo.effective_fallback_for_route("background") == "queue"
    sp.reset_for_tests()
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "2.00")
    assert live_topo.effective_fallback_for_route("background") == "queue"

    # D. ready_landings direct git stamp without prior keep row + broken append
    git_repo = tmp_path / "git_only"
    git_repo.mkdir()
    _git(git_repo, "init", "-q", "-b", "main")
    _git(git_repo, "config", "user.email", "t@example.test")
    _git(git_repo, "config", "user.name", "t")
    (git_repo / "f.py").write_text("X = 1\n")
    _git(git_repo, "add", "f.py")
    _git(git_repo, "commit", "-q", "-m", "c1")
    head_sha = _git(git_repo, "rev-parse", "HEAD")
    ok_git, _msg_git, row_git = rl.approve(git_repo, head_sha[:8], target="main", branch="acc")
    assert ok_git and row_git is not None and row_git["target"] == "main" and row_git["branch"] == "acc"
    assert rl.is_approved(git_repo, head_sha) is True

    # E. proposal_inbox include_claimed=True + rationale/evidence preservation
    inbox_root = tmp_path / "inbox_repo"
    inbox_root.mkdir()
    _git(inbox_root, "init", "-q", "-b", "main")
    _git(inbox_root, "config", "user.email", "t@example.test")
    _git(inbox_root, "config", "user.name", "t")
    (inbox_root / "backend").mkdir()
    (inbox_root / "backend" / "x.py").write_text("X = 1\n")
    _git(inbox_root, "add", "-A")
    _git(inbox_root, "commit", "-q", "-m", "init")
    qf = tmp_path / "q.md"
    qf.write_text("- 2026-11-29 CLAIMING `backend/x.py`\n")
    monkeypatch.setenv("JARVIS_WORK_QUEUE_FILE", str(qf))
    monkeypatch.setenv("JARVIS_PROPOSAL_INBOX_PATH", str(tmp_path / "inbox2.jsonl"))
    res = pi.submit(
        pi.Proposal("sense", "backend/x.py", "desc", rationale="my-rationale", evidence={"k": "v"}),
        inbox_root,
    )
    assert res == pi.DEFERRED_ACTIVE_CLAIM
    assert pi.pending(inbox_root, include_claimed=False) == []
    claimed_items = pi.pending(inbox_root, include_claimed=True)
    assert len(claimed_items) == 1
    assert claimed_items[0].rationale == "my-rationale"
    assert claimed_items[0].evidence["k"] == "v"
    assert "deferred_by" in claimed_items[0].evidence

    # F. training_db_store 0-byte target & 0-byte legacy handling + no stray URI file
    d2 = tmp_path / "data2"
    monkeypatch.setenv("JARVIS_DATA_DIR", str(d2))
    monkeypatch.delenv("JARVIS_TRAINING_DB", raising=False)
    state_dirs.reset_for_tests()
    try:
        empty_legacy = tmp_path / "empty_leg.db"
        empty_legacy.write_bytes(b"")
        real_legacy = tmp_path / "real_leg.db"
        c = sqlite3.connect(str(real_legacy))
        c.execute("CREATE TABLE t (v TEXT)")
        c.execute("INSERT INTO t VALUES ('migrated')")
        c.commit()
        c.close()

        # Pre-create 0-byte target file: must STILL migrate over it!
        target_db = d2 / "training_db" / "jarvis_training.db"
        target_db.parent.mkdir(parents=True)
        target_db.write_bytes(b"")
        out_db = tds.ensure_private_training_db(target_db, legacy_candidates=[empty_legacy, real_legacy])
        c2 = sqlite3.connect(str(out_db))
        assert c2.execute("SELECT v FROM t").fetchall() == [("migrated",)]
        c2.close()
        assert not Path(f"file:{real_legacy}?mode=ro").exists()
    finally:
        state_dirs.reset_for_tests()
