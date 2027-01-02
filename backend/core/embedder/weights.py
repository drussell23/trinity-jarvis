"""Where the model's files are on this disk: fastembed's download cache, read and never written.

``scripts/prefetch_fastembed.py`` fills it. It is laid out the way Hugging Face
keeps downloads: ``models--<owner>--<name>/snapshots/<revision>``, with the
current revision's name in ``refs/main``.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import List

from backend.core.embedder.space import SpaceUnavailable

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

WEIGHTS, TOKENIZER = "model_optimized.onnx", "tokenizer.json"
CACHE_ENV = "JARVIS_FASTEMBED_CACHE_DIR"
ROOT = Path(__file__).resolve().parents[3]


def cache_dir() -> Path:
    """The download cache: the one the environment names, else the checkout's."""
    named = os.environ.get(CACHE_ENV, "").strip()
    return Path(named).expanduser() if named else state_dirs.workspace_dir(ROOT) / "fastembed_cache"


def files(folder: Path) -> List[Path]:
    """The files that make the vectors, in the order that names their space."""
    return [Path(folder) / WEIGHTS, Path(folder) / TOKENIZER]


def folder(repo: str) -> Path:
    """The folder of *repo*'s current revision, both files in it; SpaceUnavailable says what is missing."""
    home = cache_dir() / f"models--{repo.replace('/', '--')}"
    try:
        revision = (home / "refs" / "main").read_text(encoding="utf-8").strip()
    except OSError:
        revision = ""
    if not revision:
        raise SpaceUnavailable(f"{repo} is not in {cache_dir()} (scripts/prefetch_fastembed.py gets it)")
    found = home / "snapshots" / revision
    missing = [name for name in (WEIGHTS, TOKENIZER) if not (found / name).is_file()]
    if missing:
        raise SpaceUnavailable(f"{' and '.join(missing)} missing from {found}")
    return found
