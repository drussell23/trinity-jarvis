"""The ML engine registry is one object under both of its import names.

2026-11-08: with ``backend/`` also on sys.path the registry loaded twice, as
``backend.voice_unlock.ml_engine_registry`` and ``voice_unlock.ml_engine_registry``.
The first loaded ECAPA-TDNN; the second, the one speaker verification asks,
reported "Both cloud and local ECAPA unavailable", so the voice check could
never verify a speaker. Each order of import is run in a fresh interpreter so
this file cannot disturb other tests' sys.modules.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]

_PROBE = """
import sys
sys.path[:0] = [{repo!r}, {backend!r}]
import importlib
first = importlib.import_module({first!r})
second = importlib.import_module({second!r})
assert first is second, "two module objects"
a = first.get_ml_registry_sync(auto_create=True)
b = second.get_ml_registry_sync(auto_create=False)
assert a is not None and a is b, "two registries"
print("one")
"""


@pytest.mark.parametrize("first,second", [
    ("backend.voice_unlock.ml_engine_registry", "voice_unlock.ml_engine_registry"),
    ("voice_unlock.ml_engine_registry", "backend.voice_unlock.ml_engine_registry"),
])
def test_both_import_names_share_one_registry(first: str, second: str) -> None:
    code = _PROBE.format(repo=str(REPO), backend=str(REPO / "backend"), first=first, second=second)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180,
                         cwd=str(REPO))
    assert out.returncode == 0 and out.stdout.strip().endswith("one"), out.stderr[-2000:]
