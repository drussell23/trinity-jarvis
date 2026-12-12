"""One-off faults of the 2026-11-14 23:30 boot, each pinned at its cause.

* The ghost-hands actuator reported "Worker died" for a worker that had never
  been started (the first command starts it lazily).
* Clean Slate shut down "a pre-warmer from a previous boot" -- it was this
  boot's, started moments before: its results were lost and the loop held
  2.2 s in its synchronous wait.
* The knowledge graph ran the embedding model's forward pass on the event
  loop, drawing a progress bar into the terminal.
* The learning database warned of the same impossible stored values on every
  profile load; the memory quantizer warned when it acted on its own tier.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_a_worker_never_started_did_not_die(caplog):
    from backend.ghost_hands.silent_actuator import SilentActuator

    actuator = object.__new__(SilentActuator)
    actuator._proc = actuator._reader = actuator._writer = None
    actuator._started = False
    started = []

    async def start():
        started.append(True)
        return True

    actuator.start = start
    with caplog.at_level(logging.WARNING):
        assert asyncio.run(actuator._ensure_running()) is True
    assert started == [True]
    assert not [r for r in caplog.records if "Worker died" in r.getMessage()]


def test_a_worker_that_ran_and_stopped_is_said_to_have_died(caplog):
    from backend.ghost_hands.silent_actuator import SilentActuator

    class Exited:
        def poll(self):
            return 1

    actuator = object.__new__(SilentActuator)
    actuator._proc, actuator._reader, actuator._writer = Exited(), None, None
    actuator._started = True

    async def start():
        return True

    actuator.start = start
    with caplog.at_level(logging.WARNING):
        asyncio.run(actuator._ensure_running())
    assert [r for r in caplog.records if "Worker died" in r.getMessage()]


def test_clean_slate_leaves_this_boots_pre_warmer_alone():
    src = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    phase = src[src.index("    async def _phase_clean_slate(self) -> bool:"):]
    phase = phase[:phase.index("recovery_stats = {")]
    assert "_prewarm.shutdown" not in phase
    assert src.count("prewarm.shutdown") == 1
    assert "await asyncio.to_thread(prewarm.shutdown, 5.0)" in src


def test_the_startup_guard_is_cleared_before_the_pre_warmer_is_awaited():
    src = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    tail = src[src.index("# v360.0: Always shutdown pre-warmer") - 600:]
    assert tail.index("self._startup_in_progress.clear()") < tail.index("await asyncio.to_thread(prewarm.shutdown")


def test_embeddings_are_computed_off_the_loop_without_a_progress_bar():
    import threading

    from backend.neural_mesh.knowledge.shared_knowledge_graph import SharedKnowledgeGraph

    seen = {}

    class Embedder:
        def encode(self, _text, **options):
            seen["thread"] = threading.current_thread() is threading.main_thread()
            seen["options"] = options
            return [0.0]

    graph = object.__new__(SharedKnowledgeGraph)
    graph._embedder = Embedder()
    assert asyncio.run(graph._embed("hello")) == [0.0]
    assert seen == {"thread": False, "options": {"show_progress_bar": False}}
    src = (REPO / "backend/neural_mesh/knowledge/shared_knowledge_graph.py").read_text(encoding="utf-8")
    assert "self._embedder.encode(" not in src                # called only through _embed


def test_impossible_stored_values_are_warned_once_per_process():
    src = (REPO / "backend/intelligence/learning_database.py").read_text(encoding="utf-8")
    gate = src[src.index("dropped = _sanitize_profile_acoustics(profile)"):]
    gate = gate[:gate.index("has_acoustic = any([")]
    assert "_IMPOSSIBLE_VALUES_SAID" in gate and "logging.DEBUG if" in gate


def test_the_memory_tier_acting_is_not_a_warning():
    src = (REPO / "backend/core/memory_quantizer.py").read_text(encoding="utf-8")
    unload = src[src.index("elif strategy == OptimizationStrategy.COMPONENT_UNLOAD:"):]
    unload = unload[:unload.index("elif strategy == OptimizationStrategy.BUFFER_REDUCTION:")]
    assert 'logger.warning(\n                    f"[ComponentUnload] Firing' not in unload
    assert "logger.info(" in unload
