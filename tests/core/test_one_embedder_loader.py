"""Only the embedder's own process may hold an embedding model (checklist RC6).

Every tracked production file is searched for a way to load one: importing
``sentence_transformers`` or ``fastembed`` (a statement, ``import_module``,
``__import__``, ``get_optional_module`` or a ``-c`` string's text; the name may
sit in a constant), or naming an embedding model beside ``onnxruntime``. ``STILL_LOADING`` is who does today. It
may only shrink: a file that stopped must be taken off it.
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOME = "backend/core/embedder/"
PACKAGES = ("sentence_transformers", "fastembed")
MODELS = ("bge-small", "MiniLM")
LOADERS = ("import_module", "__import__", "get_optional_module")
_IMPORT_TEXT = re.compile(r"\b(?:import|from)\s+(?:%s)\b" % "|".join(PACKAGES))

STILL_LOADING = frozenset({
    "backend/autonomy/trinity_knowledge_indexer.py",
    "backend/core/budgeted_loaders.py",
    "backend/core/embedding_service.py",
    "backend/core/optional_dependencies.py",
    "backend/core/ouroboros/governance/semantic_index.py",
    "backend/core/smart_context.py",
    "backend/engines/rag_engine.py",
    "backend/install_rag_deps.py",
    "backend/intelligence/long_term_memory.py",
    "backend/ml_memory_manager.py",
    "backend/ml_model_loader.py",
    "backend/neural_mesh/knowledge/libraries.py",
    "backend/vision/intelligence/semantic_cache_lsh.py",
    "backend/vision/lazy_vision_engine.py",
    "scripts/prefetch_fastembed.py",
})


def _imported(node: ast.AST) -> bool:
    names = []
    if isinstance(node, ast.Import):
        names = [a.name for a in node.names]
    elif isinstance(node, ast.ImportFrom) and not node.level:
        names = [node.module or ""]
    return any(n.split(".")[0] in PACKAGES for n in names)


def _loader(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in LOADERS


def _strings(tree: ast.AST) -> list:
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def loads_a_model(source: str) -> bool:
    tree = ast.parse(source)
    nodes, said = list(ast.walk(tree)), _strings(tree)
    if any(map(_imported, nodes)) or any(s for n in nodes if isinstance(n, ast.Call)
                                         for a in n.args for s in _strings(a) if _IMPORT_TEXT.search(s)):
        return True
    if any(map(_loader, nodes)) and any(re.fullmatch(r"(%s)(\.\w+)*" % "|".join(PACKAGES), s) for s in said):
        return True
    return "onnxruntime" in source and any(m in s for m in MODELS for s in said)


def _candidates():
    asked = subprocess.run(["git", "grep", "-l", "-E", "|".join((*PACKAGES, "onnxruntime")), "--", "*.py"],
                           cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    return [f for f in asked if f and not f.startswith(HOME) and not re.search(r"(^|/)tests?/|(^|/)test_", f)]


def test_nobody_new_loads_an_embedding_model():
    found = {f for f in _candidates() if loads_a_model((ROOT / f).read_text(encoding="utf-8"))}
    assert not found - STILL_LOADING, "use the shared embedder (backend/core/embedder) instead"
    assert not STILL_LOADING - found, "no longer loads a model: take it off STILL_LOADING"


@pytest.mark.parametrize("source", [
    "import sentence_transformers", "import sentence_transformers.util as u", "from fastembed import TextEmbedding",
    "def f():\n    from sentence_transformers import SentenceTransformer", "import_module('fastembed')",
    "importlib.import_module(name='sentence_transformers')", "__import__('fastembed.text')",
    "run([exe, '-c', 'from fastembed import TextEmbedding'])",
    "NAME = 'sentence_transformers'\ndef load():\n    return get_optional_module(NAME)",
    "import onnxruntime\nNAME = 'BAAI/bge-small-en-v1.5'"])
def test_every_way_in_is_seen(source):
    assert loads_a_model(source)


@pytest.mark.parametrize("source", [
    "'''Vectors as fastembed made them.'''", "NAME = 'all-MiniLM-L6-v2'", "import onnxruntime",
    "from .fastembed import x", "log('fastembed is gone')", "import fastembedding",
    "KNOWN = {'fastembed': '0.8'}", "import_module('json')\nlog('no fastembed here')"])
def test_only_talking_about_it_is_not_loading(source):
    assert not loads_a_model(source)
