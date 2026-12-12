"""libraries - the knowledge stores' heavy libraries, asked about without importing, imported when a store starts.

The shared knowledge graph and semantic memory imported ChromaDB and
sentence-transformers at module scope; sentence-transformers alone pulled in
torch, transformers, nltk, scipy and scikit-learn -- about 12 s cold,
holding the GIL. Every neural-mesh agent imports the graph through its base
class, and the memory agent imports semantic memory, so anything that only
read an agent's description or declared actions paid it: the planning
catalogue imports every agent module to read them, and a first planning turn
stalled the loop (2026-11-26, d6's root cause).

Through the one optional-dependency seam (``backend.core.optional_dependencies``):
:func:`installed` asks the import system without importing; the loaders
import on first use and are called off the event loop, by the code that
starts a store.
"""
from __future__ import annotations

import importlib
from typing import Any, Tuple

from backend.core.optional_dependencies import get_optional_module, is_available

#: The libraries, by the name the dependency seam knows them by.
EMBEDDER = "sentence_transformers"
VECTOR_DB = "chromadb"
GRAPH = "networkx"


def installed(name: str) -> bool:
    """Whether library *name* is installed here (nothing is imported)."""
    return is_available(name)


def load_embedder(model_name: str, **options: Any) -> Any:
    """The sentence-transformers model *model_name* (the library imported on
    first use: call off the event loop). Raises ImportError when the library
    is not importable here."""
    library = get_optional_module(EMBEDDER)
    if library is None:
        raise ImportError(f"{EMBEDDER} is not importable here")
    return library.SentenceTransformer(model_name, **options)


def vector_db() -> Tuple[Any, Any]:
    """ChromaDB and its ``Settings`` (imported on first use: call off the
    event loop), or (None, None) when it is not importable here."""
    library = get_optional_module(VECTOR_DB)
    if library is None:
        return None, None
    return library, importlib.import_module(f"{VECTOR_DB}.config").Settings


def graph() -> Any:
    """NetworkX (imported on first use: call off the event loop), or None."""
    return get_optional_module(GRAPH)


__all__ = ["EMBEDDER", "GRAPH", "VECTOR_DB", "graph", "installed", "load_embedder", "vector_db"]
