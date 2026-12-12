"""The knowledge graph's embedding model: one copy per process, loaded on first use.

Capture 2 (2026-12-06, 11:03:09-11:03:18): two neural-mesh coordinators each
built a SharedKnowledgeGraph, and each graph loaded its own all-MiniLM-L6-v2
during boot -- two copies on the GPU, ~9 s, before anything was asked of either.
Now ``initialize`` loads nothing; the first add or query loads the one shared
copy (``shared_embedder``), under the same guards as before (a free-RAM floor
and the process-wide weight-load slot). The model and its vectors are the
same as before, so what is already in the store still matches.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time

import pytest

from backend.neural_mesh.knowledge import shared_knowledge_graph as skg


class _Model:
    def __init__(self, name):
        self.name = name

    def encode(self, text, show_progress_bar=False):
        import numpy as np
        return np.zeros(3)


@pytest.fixture
def loads(monkeypatch):
    """Count model loads; plenty of RAM; a free slot; no real model."""
    made = []

    def load(name):
        time.sleep(0.05)                                    # long enough for racers to meet
        made.append(name)
        return _Model(name)
    monkeypatch.setattr(skg.libraries, "load_embedder", load)
    monkeypatch.setattr(skg.libraries, "installed", lambda name: True)
    monkeypatch.setattr(skg, "_available_ram_mib", lambda: 10_000.0)
    monkeypatch.setattr(skg, "_EMBEDDERS", {})
    monkeypatch.setattr(skg, "_refusal_said", False)
    return made


def test_eight_threads_asking_at_once_load_one_copy(loads):
    got = []
    threads = [threading.Thread(target=lambda: got.append(skg.shared_embedder("m"))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert loads == ["m"] and len({id(m) for m in got}) == 1


def test_each_model_name_is_its_own_copy(loads):
    assert skg.shared_embedder("a") is not skg.shared_embedder("b")
    assert loads == ["a", "b"]


def test_no_room_loads_nothing_says_so_once_and_asks_again_next_time(loads, monkeypatch, caplog):
    monkeypatch.setattr(skg, "_available_ram_mib", lambda: 1.0)
    caplog.set_level(logging.DEBUG, logger=skg.logger.name)
    assert skg.shared_embedder("m") is None and skg.shared_embedder("m") is None
    warned = [r for r in caplog.records if r.levelno == logging.WARNING and "not loaded" in r.getMessage()]
    assert len(warned) == 1 and loads == []
    monkeypatch.setattr(skg, "_available_ram_mib", lambda: 10_000.0)
    assert skg.shared_embedder("m") is not None and loads == ["m"]          # room now: loaded


def test_a_busy_slot_or_a_failing_load_is_not_kept(loads, monkeypatch):
    @contextlib.contextmanager
    def busy(*a, **k):
        yield False
    monkeypatch.setattr(skg, "ml_weight_load_sync", busy)
    assert skg.shared_embedder("m") is None
    monkeypatch.undo()


def test_a_load_that_raises_is_refused_not_raised(loads, monkeypatch):
    def broken(name):
        raise OSError("weights missing")
    monkeypatch.setattr(skg.libraries, "load_embedder", broken)
    assert skg.shared_embedder("m") is None and skg._EMBEDDERS == {}


def test_the_load_holds_the_process_wide_weight_slot(loads, monkeypatch):
    held = []

    @contextlib.contextmanager
    def slot(component, required_mib=0.0, skip_on_low_ram=True):
        held.append(component)
        yield True
    monkeypatch.setattr(skg, "ml_weight_load_sync", slot)
    skg.shared_embedder("m")
    assert held == ["knowledge_graph_embedder"]


def _graph(tmp_path):
    from backend.neural_mesh.config import KnowledgeGraphConfig
    return skg.SharedKnowledgeGraph(KnowledgeGraphConfig(chroma_persist_directory=str(tmp_path / "chroma")))


def test_initialize_loads_no_model_and_two_graphs_share_one(loads, tmp_path, monkeypatch):
    monkeypatch.setattr(skg.libraries, "vector_db", lambda: (None, None))
    monkeypatch.setattr(skg.libraries, "installed", lambda name: name == skg.libraries.EMBEDDER)

    async def run():
        a, b = _graph(tmp_path / "a"), _graph(tmp_path / "b")
        await a.initialize()
        await b.initialize()
        assert loads == []                                                     # the boot loads nothing
        ma, mb = await a._get_embedder(), await b._get_embedder()
        return ma, mb
    ma, mb = asyncio.run(run())
    assert ma is mb and len(loads) == 1


def test_without_the_library_no_model_is_sought(loads, tmp_path, monkeypatch):
    monkeypatch.setattr(skg.libraries, "installed", lambda name: False)
    assert asyncio.run(_graph(tmp_path)._get_embedder()) is None and loads == []


def test_a_graph_keeps_the_model_it_has_and_asks_no_more(loads, tmp_path, monkeypatch):
    graph = _graph(tmp_path)
    held = _Model("held")
    graph._embedder = held

    def asked(name):
        raise AssertionError("asked the shared store again")
    monkeypatch.setattr(skg, "shared_embedder", asked)
    assert asyncio.run(graph._get_embedder()) is held
