"""Readiness tiers move only on what really settled.

The kernel called ``ProgressiveReadiness.advance(...)`` twice -- a method the
class does not have (its tiers advance only when the boot DAG's nodes
settle). Both calls raised AttributeError into ``except Exception: pass``:

* after intelligence, which also skipped the registration of a second,
  fixed-text narrator behind it (the truthful one is wired at Phase -1);
* when Trinity outlived its quick window -- where the phase had ALREADY
  marked the trinity node resolved at the window, while the VM was still
  booting, so ACTIVE_FULL ("Trinity connected") came early and the node
  never reflected the real outcome.

Now a phase that continues in the background keeps its node running and is
settled from its task's real outcome (``settle_from``), and a guard checks
that every method called on the readiness object exists.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
from pathlib import Path
from typing import Dict, List, Set

import pytest

from backend.core.progressive_readiness import ProgressiveReadiness, ReadinessTier

REPO = Path(__file__).resolve().parents[2]


async def _local(pr: ProgressiveReadiness) -> None:
    for n in ("clean_slate", "backend", "intelligence"):
        await pr.mark_resolved(n)


def test_a_phase_in_the_background_holds_its_tier_until_it_really_ends() -> None:
    async def go() -> None:
        pr = ProgressiveReadiness()
        await _local(pr)
        assert pr.tier == ReadinessTier.ACTIVE_LOCAL
        pr.mark_running("trinity")
        gate = asyncio.Event()

        async def phase() -> bool:
            await gate.wait()
            return True

        task = asyncio.ensure_future(phase())
        settle = asyncio.ensure_future(pr.settle_from("trinity", task))
        await asyncio.sleep(0.05)
        assert pr.tier == ReadinessTier.ACTIVE_LOCAL                     # still booting: not ACTIVE_FULL
        assert pr.snapshot()["nodes"]["trinity"]["status"] == "running"
        gate.set()
        assert await settle == (True, "")
        assert pr.tier == ReadinessTier.ACTIVE_FULL
        assert pr.snapshot()["nodes"]["trinity"]["status"] == "resolved"

    asyncio.run(go())


@pytest.mark.parametrize("outcome,reason", [("falsy", "the phase reported failure"),
                                            ("raises", "RuntimeError: vm quota"),
                                            ("cancelled", "cancelled")])
def test_a_phase_that_fails_in_the_background_is_marked_failed_with_why(outcome: str, reason: str) -> None:
    async def go() -> None:
        pr = ProgressiveReadiness()
        await _local(pr)

        async def phase() -> bool:
            if outcome == "raises":
                raise RuntimeError("vm quota")
            if outcome == "cancelled":
                await asyncio.sleep(30)
            return False

        task = asyncio.ensure_future(phase())
        if outcome == "cancelled":
            await asyncio.sleep(0)
            task.cancel()
        ok, why = await pr.settle_from("trinity", task)
        assert not ok and why == reason
        node = pr.snapshot()["nodes"]["trinity"]
        assert node["status"] == "failed" and node["error"] == reason
        # A tier advances on a failed node too (degraded, not stuck); the
        # tier's outcomes say which.
        assert pr.tier == ReadinessTier.ACTIVE_FULL and pr.tier_outcomes(ReadinessTier.ACTIVE_FULL)["trinity"] == "failed"

    asyncio.run(go())


def test_cancelling_the_wait_never_cancels_the_phase_and_claims_nothing() -> None:
    async def go() -> None:
        pr = ProgressiveReadiness()
        pr.mark_running("trinity")
        gate = asyncio.Event()

        async def phase() -> bool:
            await gate.wait()
            return True

        task = asyncio.ensure_future(phase())
        settle = asyncio.ensure_future(pr.settle_from("trinity", task))
        await asyncio.sleep(0.01)
        settle.cancel()
        with pytest.raises(asyncio.CancelledError):
            await settle
        assert not task.done()                                          # the phase goes on
        assert pr.snapshot()["nodes"]["trinity"]["status"] == "running"  # unknown, not a guess
        gate.set()
        assert await task is True

    asyncio.run(go())


# -- the guard: no call to a method the readiness object does not have ----------------

def _readiness_calls(tree: ast.AST) -> Set[str]:
    """Attributes used on ``get_readiness()`` directly, or on a name bound to it
    within the same function."""
    used: Set[str] = set()

    def is_get(node: ast.AST) -> bool:
        return (isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "get_readiness")

    for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module))]:
        bound = {t.id for n in ast.walk(fn) if isinstance(n, ast.Assign) and is_get(n.value)
                 for t in n.targets if isinstance(t, ast.Name)}
        for n in ast.walk(fn):
            if isinstance(n, ast.Attribute):
                if is_get(n.value) or (isinstance(n.value, ast.Name) and n.value.id in bound):
                    used.add(n.attr)
    return used


def test_every_method_called_on_the_readiness_object_exists() -> None:
    files = subprocess.run(["git", "grep", "-l", "get_readiness", "--", "unified_supervisor.py", "backend"], cwd=REPO,
                           capture_output=True, text=True, check=True).stdout.split()
    missing: Dict[str, List[str]] = {}
    for rel in files:
        if not rel.endswith(".py") or rel.endswith("progressive_readiness.py"):
            continue
        src = (REPO / rel).read_text(encoding="utf-8")
        # Only files that use THIS readiness authority (another module's
        # get_readiness is another object).
        if "progressive_readiness" not in src:
            continue
        absent = sorted(a for a in _readiness_calls(ast.parse(src)) if not hasattr(ProgressiveReadiness, a)
                        and a not in ProgressiveReadiness().__dict__)
        if absent:
            missing[rel] = absent
    assert not missing, f"methods called on ProgressiveReadiness that it does not have: {missing}"


def test_the_guard_sees_a_missing_method() -> None:
    tree = ast.parse("async def f():\n    pr = get_readiness()\n    await pr.advance(1)\n    get_readiness().tier\n")
    assert _readiness_calls(tree) == {"advance", "tier"}
