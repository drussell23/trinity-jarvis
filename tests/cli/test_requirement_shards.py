"""The dependency shards `trinity bootstrap-env` installs must be installable
and say one thing per package.

2026-11-10: the voice shard pinned torchaudio==2.12.0, a release that does
not exist, so with voice enabled bootstrap-env could never succeed -- the
hermetic venv stayed core-only (no torch, no speechbrain) and the kernel ran
on a hand-assembled interpreter. And the core shard repeated, as loose
floors, packages the governance file pins exactly (redis>=4.2.0 resolved to
8.1.0 while the host ran 7.4.0).
"""
from __future__ import annotations

import re
from pathlib import Path

from backend.core.ouroboros.cli import trinity_env

_LINE = re.compile(r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)")


def _files():
    """Every file an install reads: the shards and what they include."""
    seen, todo = [], [trinity_env.shard_dir() / s.filename for s in trinity_env._SHARDS]
    while todo:
        path = todo.pop(0).resolve()
        if path in seen:
            continue
        seen.append(path)
        for line in path.read_text().splitlines():
            m = re.match(r"^\s*-[rc]\s+(\S+)", line)
            if m:
                todo.append(path.parent / m.group(1))
    return seen


def _pins():
    pins = {}
    for path in _files():
        for line in path.read_text().splitlines():
            m = _LINE.match(line.split("#", 1)[0].strip())
            if m:
                pins.setdefault(m.group(1).lower().replace("_", "-"), set()).add((m.group(2), path.name))
    return pins


def test_every_included_file_exists():
    for path in _files():
        assert path.is_file(), path


def test_the_core_shard_takes_the_governance_pins_by_inclusion():
    names = [p.name for p in _files()]
    assert "requirements-governance.txt" in names


def test_no_package_is_pinned_to_two_versions():
    conflicts = {n: sorted(v) for n, v in _pins().items() if len({ver for ver, _ in v}) > 1}
    assert conflicts == {}


def test_torch_and_torchaudio_are_one_release():
    """They are released together and must move together. (Whether a pinned
    release EXISTS needs the package index; `uv pip compile` of the shards is
    the check for that -- it is what found torchaudio==2.12.0.)"""
    pins = {n: {ver for ver, _ in v} for n, v in _pins().items()}
    assert pins.get("torch") and pins.get("torchaudio")
    assert pins["torch"] == pins["torchaudio"]
