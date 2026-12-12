"""LongTermMemoryManager never lets ChromaDB embed (and so never downloads).

ChromaDB embeds any write or query that comes without ``embeddings`` using
the collection's embedding function, and ``get_or_create_collection``
attaches its ``DefaultEmbeddingFunction`` (ONNX MiniLM), which downloads
its model on first call. Before this guard, a failed local embedder turned
every ``store_*`` into ``add(embeddings=None, documents=...)``, which went to
the default function. Each test monkeypatches chromadb's default function and
its ONNX backend to raise and record, stubs the embedder failure, and asserts
neither is ever constructed (ONNX) or invoked (either).
"""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

chromadb = pytest.importorskip("chromadb")

import chromadb.api.types as chroma_types  # noqa: E402
from chromadb.utils.embedding_functions import onnx_mini_lm_l6_v2 as onnx_mod  # noqa: E402

from backend.intelligence import long_term_memory as ltm_mod  # noqa: E402
from backend.intelligence.long_term_memory import (  # noqa: E402
    LongTermMemoryManager,
    OutcomeType,
)


@pytest.fixture
def default_ef_calls(monkeypatch):
    """Record and refuse every use of chromadb's default embedding path."""
    calls: list = []

    def _default_call(self, input):  # noqa: A002 — chromadb's signature
        calls.append(("DefaultEmbeddingFunction.__call__", list(input)))
        raise AssertionError("chromadb default embedding function was invoked")

    def _onnx_init(self, *a, **kw):
        calls.append(("ONNXMiniLM_L6_V2.__init__", None))
        raise AssertionError("chromadb ONNX embedder was constructed")

    def _onnx_call(self, input):  # noqa: A002
        calls.append(("ONNXMiniLM_L6_V2.__call__", list(input)))
        raise AssertionError("chromadb ONNX embedder was invoked")

    monkeypatch.setattr(chroma_types.DefaultEmbeddingFunction, "__call__", _default_call)
    monkeypatch.setattr(onnx_mod.ONNXMiniLM_L6_V2, "__init__", _onnx_init)
    monkeypatch.setattr(onnx_mod.ONNXMiniLM_L6_V2, "__call__", _onnx_call)
    monkeypatch.setattr(ltm_mod, "_NO_EMBEDDER_WARNED", False, raising=False)
    return calls


@pytest.fixture
def failed_embedder(monkeypatch):
    """The shared EmbeddingService reports that its model failed to load."""
    import backend.core.embedding_service as es

    async def _load_model():
        return False

    svc = SimpleNamespace(_load_model=_load_model, _model=None,
                          _config=SimpleNamespace(model_name="stub"))

    async def _get_embedding_service():
        return svc

    monkeypatch.setattr(es, "get_embedding_service", _get_embedding_service)


async def _manager(tmp_path) -> LongTermMemoryManager:
    m = LongTermMemoryManager()
    m.CHROMADB_PATH = str(tmp_path / "chromadb")
    await m._init_chromadb()
    await m._init_embedder()
    assert m._chromadb is not None
    return m


def _counts(m):
    return {name: c.count() for name, c in m._collections.items()}


@pytest.mark.asyncio
async def test_failed_embedder_every_store_skipped_no_default_ef(
    tmp_path, default_ef_calls, failed_embedder, caplog,
):
    m = await _manager(tmp_path)
    assert m._embedder is None
    with caplog.at_level(logging.WARNING, logger=ltm_mod.logger.name):
        ep = await m.store_episode("op failed in a.py")
        fact = await m.store_fact("user_prefers_celsius", True)
        proc = await m.store_procedure("deploy", ["build", "push"])
        chain = await m.start_reasoning_chain("why did it fail?", {})
        await m.complete_chain(chain, OutcomeType.SUCCESS)
        hits = await m.query("op failed")
    # Existing return values are unchanged: ids still returned, no hits.
    assert ep and fact and proc
    assert hits == []
    assert set(_counts(m).values()) == {0}
    assert default_ef_calls == []
    warnings = [r for r in caplog.records
                if r.levelno == logging.WARNING
                and "Local embedder unavailable" in r.getMessage()]
    assert len(warnings) == 1
    assert "EmbeddingService model load failed" in warnings[0].getMessage()


@pytest.mark.asyncio
async def test_sentence_transformers_missing_reason(tmp_path, default_ef_calls, monkeypatch, caplog):
    import builtins

    real_import = builtins.__import__

    def _no_embedders(name, *a, **kw):
        if name in ("backend.core.embedding_service", "sentence_transformers"):
            raise ImportError(name)
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", _no_embedders)
    m = await _manager(tmp_path)
    monkeypatch.setattr(builtins, "__import__", real_import)
    with caplog.at_level(logging.WARNING, logger=ltm_mod.logger.name):
        await m.store_episode("x")
    assert "sentence_transformers not installed" in caplog.text
    assert default_ef_calls == []


@pytest.mark.asyncio
async def test_encode_failure_skips_that_write(tmp_path, default_ef_calls, failed_embedder, caplog):
    m = await _manager(tmp_path)

    class _Broken:
        def encode(self, text):
            raise RuntimeError("cuda oom")

    m._embedder = _Broken()
    with caplog.at_level(logging.WARNING, logger=ltm_mod.logger.name):
        await m.store_episode("x")
    assert m._collections["episodes"].count() == 0
    assert "embedding failed: cuda oom" in caplog.text
    assert default_ef_calls == []


@pytest.mark.asyncio
async def test_working_embedder_still_stores_and_queries(tmp_path, default_ef_calls, failed_embedder):
    m = await _manager(tmp_path)

    class _Enc:
        def encode(self, text):
            return [1.0, 0.0, 0.5]

    m._embedder = _Enc()
    await m.store_episode("hello")
    await m.store_fact("k", 1)
    assert m._collections["episodes"].count() == 1
    assert m._collections["facts"].count() == 1
    hits = await m.query("hello", memory_types=["episodes"])
    assert hits and hits[0]["content"] == "hello"
    assert default_ef_calls == []


@pytest.mark.asyncio
async def test_guard_refuses_every_embedding_call_shape(tmp_path, default_ef_calls, failed_embedder):
    m = await _manager(tmp_path)
    col = m._collections["episodes"]
    assert col.add(ids=["a"], documents=["doc"]) is None
    assert col.add(ids=["a"], embeddings=None, documents=["doc"]) is None
    assert col.add(ids=["a", "b"], embeddings=[[0.1, 0.2]], documents=["d", "e"]) is None
    assert col.add(ids=["a"], embeddings=[[]], documents=["d"]) is None
    assert col.upsert(ids=["a"], documents=["doc"]) is None
    assert col.update(ids=["a"], documents=["doc"]) is None
    assert col.query(query_texts=["q"], n_results=1)["ids"] == []
    assert col.query(query_embeddings=None, n_results=1)["ids"] == []
    assert col.count() == 0
    # With our vectors every call goes through.
    col.add(ids=["a"], embeddings=[[0.1, 0.2]], documents=["d"])
    col.update(ids=["a"], metadatas=[{"k": "v"}])  # no documents: no embedding
    assert col.get(ids=["a"])["metadatas"][0]["k"] == "v"
    assert col.query(query_embeddings=[[0.1, 0.2]], n_results=1)["ids"] == [["a"]]
    assert default_ef_calls == []


@pytest.mark.asyncio
async def test_reopens_store_created_with_default_ef(tmp_path, default_ef_calls, failed_embedder):
    """Stores on disk persist chromadb's ``default`` function; the guard must
    open them unchanged (an explicit embedding function would be refused by
    chromadb as a conflict)."""
    from chromadb.config import Settings

    path = str(tmp_path / "chromadb")
    raw = chromadb.PersistentClient(
        path=path, settings=Settings(anonymized_telemetry=False, allow_reset=True),
    )
    raw.get_or_create_collection("episodes").add(
        ids=["old"], embeddings=[[0.1, 0.2, 0.3]], documents=["legacy"],
    )
    m = await _manager(tmp_path)
    assert m._collections["episodes"].count() == 1
    await m.store_episode("new")  # embedder failed: skipped, not embedded
    assert m._collections["episodes"].count() == 1
    assert default_ef_calls == []
