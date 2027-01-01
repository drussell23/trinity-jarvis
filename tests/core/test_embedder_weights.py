"""Where the embedding model is on this disk."""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.core import state_dirs
from backend.core.embedder import weights
from backend.core.embedder.space import SpaceUnavailable

REPO = "qdrant/bge-small-en-v1.5-onnx-q"


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv(weights.CACHE_ENV, str(tmp_path))
    return tmp_path


def _kept(cache, revision, files=(weights.WEIGHTS, weights.TOKENIZER), current=True):
    home = cache / "models--qdrant--bge-small-en-v1.5-onnx-q"
    found = home / "snapshots" / revision
    found.mkdir(parents=True)
    for name in files:
        (found / name).write_bytes(b"x")
    if current:
        (home / "refs").mkdir(exist_ok=True)
        (home / "refs" / "main").write_text(revision + "\n")
    return found


def test_the_revision_the_cache_calls_current_is_used(cache):
    _kept(cache, "aaa", current=False)
    wanted = _kept(cache, "bbb")
    _kept(cache, "ccc", current=False)
    assert weights.folder(REPO) == wanted


def test_no_model_says_how_to_get_it_and_makes_nothing(cache):
    with pytest.raises(SpaceUnavailable, match="prefetch_fastembed"):
        weights.folder(REPO)
    assert list(cache.iterdir()) == []


@pytest.mark.parametrize("files, missing", [((weights.WEIGHTS,), weights.TOKENIZER),
                                            ((weights.TOKENIZER,), weights.WEIGHTS)])
def test_half_a_download_is_named(cache, files, missing):
    _kept(cache, "aaa", files)
    with pytest.raises(SpaceUnavailable, match=missing):
        weights.folder(REPO)


def test_an_empty_reference_is_no_model(cache):
    _kept(cache, "aaa")
    (cache / "models--qdrant--bge-small-en-v1.5-onnx-q" / "refs" / "main").write_text("\n")
    with pytest.raises(SpaceUnavailable, match="prefetch_fastembed"):
        weights.folder(REPO)


def test_the_cache_is_the_environments_else_the_checkouts(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)                 # wherever it was started
    monkeypatch.setenv(weights.CACHE_ENV, "~/somewhere")
    assert weights.cache_dir() == Path.home() / "somewhere"
    monkeypatch.setenv(weights.CACHE_ENV, "  ")
    assert weights.cache_dir() == state_dirs.workspace_dir(weights.ROOT) / "fastembed_cache"
    assert weights.ROOT == Path(__file__).resolve().parents[2]


def test_it_is_where_the_prefetch_puts_it(cache):
    from backend.core.ouroboros.governance import semantic_index
    assert weights.cache_dir() == semantic_index._fastembed_cache_dir()
