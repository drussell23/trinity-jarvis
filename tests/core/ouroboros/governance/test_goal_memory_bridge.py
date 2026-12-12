"""GoalMemoryBridge against the real LongTermMemoryManager (§106.5 defect 4).

The reader took each hit's text from a ``document`` key, but
``LongTermMemoryManager.query`` returns it under ``content``, so every hit
was dropped. The writer called ``self._memory.store()``, which the manager
does not have (it is ``store_episode``).

These tests drive the real manager over a real ChromaDB ``PersistentClient``
in a temp dir, opened through the manager's own ``_init_chromadb``. The
embedding model is replaced by a deterministic bag-of-words encoder (the
repo has no test double for this manager's embedder), so there is no model
load and no network: the manager is handed explicit embeddings and ChromaDB
never falls back to its own embedding function.
"""
from __future__ import annotations

import hashlib
import math
import re
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("chromadb")

from backend.core.ouroboros.governance import goal_memory_bridge as gmb_mod
from backend.core.ouroboros.governance.goal_memory_bridge import GoalMemoryBridge
from backend.intelligence.long_term_memory import LongTermMemoryManager

_DIM = 64


class _BagOfWordsEncoder:
    """Deterministic stand-in for the SentenceTransformer: hashed
    bag-of-words, L2-normalised, so shared words give high similarity."""

    def encode(self, text: str):
        vec = [0.0] * _DIM
        for tok in re.findall(r"[a-z0-9_]+", text.lower()):
            vec[int(hashlib.md5(tok.encode()).hexdigest(), 16) % _DIM] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


@pytest.fixture
def thought_log(tmp_path, monkeypatch):
    path = tmp_path / "thoughts.jsonl"
    monkeypatch.setattr(gmb_mod, "_THOUGHT_LOG_PATH", path)
    return path


@pytest.fixture
async def ltm(tmp_path):
    manager = LongTermMemoryManager()
    manager.CHROMADB_PATH = str(tmp_path / "chromadb")
    await manager._init_chromadb()
    assert manager._chromadb is not None
    manager._embedder = _BagOfWordsEncoder()
    return manager


# --------------------------------------------------------------------------
# Reader
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reader_returns_stored_episode(ltm, thought_log):
    await ltm.store_episode(
        "fix flaky retry in backend/net/client.py by adding jitter",
    )
    bridge = GoalMemoryBridge(memory_manager=ltm)
    ctx = await bridge.get_relevant_context(
        description="fix flaky retry",
        target_files=("backend/net/client.py",),
    )
    assert ctx.startswith("## Goal Memory (cross-session context)")
    assert "adding jitter" in ctx
    assert "[episodes, sim=" in ctx
    assert thought_log.exists()  # MEMORY_RECALL thought is written


@pytest.mark.asyncio
async def test_reader_empty_store_returns_empty(ltm, thought_log):
    bridge = GoalMemoryBridge(memory_manager=ltm)
    assert await bridge.get_relevant_context("anything", ("a.py",)) == ""


@pytest.mark.asyncio
async def test_reader_skips_hits_with_empty_content(thought_log):
    manager = MagicMock()
    manager.query = AsyncMock(return_value=[
        {"id": "1", "type": "episodes", "content": "", "metadata": {},
         "similarity": 0.9},
        {"id": "2", "type": "facts", "content": None, "metadata": {},
         "similarity": 0.8},
    ])
    bridge = GoalMemoryBridge(memory_manager=manager)
    assert await bridge.get_relevant_context("x", ("a.py",)) == ""
    assert not thought_log.exists()


@pytest.mark.asyncio
async def test_reader_query_failure_is_logged(caplog, thought_log):
    manager = MagicMock()
    manager.query = AsyncMock(side_effect=RuntimeError("chroma down"))
    bridge = GoalMemoryBridge(memory_manager=manager)
    with caplog.at_level("WARNING"):
        assert await bridge.get_relevant_context("x", ("a.py",)) == ""
    assert "chroma down" in caplog.text


@pytest.mark.asyncio
async def test_reader_shape_mismatch_is_not_swallowed(thought_log):
    """A hit without the manager's keys must surface, not render ``""``."""
    manager = MagicMock()
    manager.query = AsyncMock(return_value=[{"document": "old shape"}])
    bridge = GoalMemoryBridge(memory_manager=manager)
    with pytest.raises(KeyError):
        await bridge.get_relevant_context("x", ("a.py",))


# --------------------------------------------------------------------------
# Writer
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_record_outcome_stores_one_episode(ltm, thought_log):
    bridge = GoalMemoryBridge(memory_manager=ltm)
    await bridge.record_outcome(
        op_id="op-123",
        description="add retry jitter",
        target_files=("backend/net/client.py", "tests/test_client.py"),
        success=False,
        failure_reason="verify_regression",
    )
    got = ltm._collections["episodes"].get(include=["documents", "metadatas"])
    assert len(got["ids"]) == 1
    doc = got["documents"][0]
    assert doc.startswith("Operation op-123: FAILED. Goal: add retry jitter.")
    assert "Failure: verify_regression." in doc
    meta = got["metadatas"][0]
    assert meta["op_id"] == "op-123"
    assert meta["success"] is False
    assert meta["files"] == "backend/net/client.py, tests/test_client.py"
    assert "POST_APPLY" in thought_log.read_text()


@pytest.mark.asyncio
async def test_record_then_read_round_trip(ltm, thought_log):
    bridge = GoalMemoryBridge(memory_manager=ltm)
    await bridge.record_outcome(
        op_id="op-1", description="add retry jitter to http client",
        target_files=("backend/net/client.py",), success=True,
    )
    ctx = await bridge.get_relevant_context(
        description="add retry jitter to http client",
        target_files=("backend/net/client.py",),
    )
    assert "Operation op-1: SUCCESS" in ctx


@pytest.mark.asyncio
async def test_record_outcome_no_files_and_many_files(ltm, thought_log):
    bridge = GoalMemoryBridge(memory_manager=ltm)
    await bridge.record_outcome("op-a", "docs only", (), True)
    many = tuple(f"f{i}.py" for i in range(15))
    await bridge.record_outcome("op-b", "wide change", many, True)
    got = ltm._collections["episodes"].get(include=["metadatas"])
    by_op = {m["op_id"]: m for m in got["metadatas"]}
    assert by_op["op-a"]["files"] == ""
    assert by_op["op-b"]["files"].split(", ") == list(many[:10])


@pytest.mark.asyncio
async def test_record_outcome_skips_synthetic_probe(ltm, thought_log):
    from backend.core.ouroboros.governance.doctor_probe import (
        SYNTHETIC_OP_PREFIX,
    )
    bridge = GoalMemoryBridge(memory_manager=ltm)
    await bridge.record_outcome(
        f"{SYNTHETIC_OP_PREFIX}probe", "probe", ("a.py",), True,
    )
    assert ltm._collections["episodes"].count() == 0


@pytest.mark.asyncio
async def test_record_outcome_store_failure_is_logged(caplog, thought_log):
    manager = MagicMock()
    manager.store_episode = AsyncMock(side_effect=RuntimeError("disk full"))
    bridge = GoalMemoryBridge(memory_manager=manager)
    with caplog.at_level("WARNING"):
        await bridge.record_outcome("op-x", "d", ("a.py",), True)
    assert "disk full" in caplog.text
    assert not thought_log.exists()


@pytest.mark.asyncio
async def test_record_outcome_noop_without_manager(thought_log):
    await GoalMemoryBridge(memory_manager=None).record_outcome(
        "op", "d", ("a.py",), True,
    )
    assert not thought_log.exists()
