#!/usr/bin/env python3
"""Fetch, verify and install the jarvis-audiod model weights.

The ONLY thing that downloads the daemon's models. The daemon itself never
fetches: it loads from the directory this writes and refuses to start, naming
this command, when anything is missing (``JARVISAudio/ModelStore.swift``).

    python3 scripts/voice/setup_audio_models.py            # install / repair
    python3 scripts/voice/setup_audio_models.py --check    # verify, fetch nothing

What it installs is pinned in ``scripts/voice/audio_models.json``: each model's
Hugging Face repository, an exact revision (commit), and every file's size and
hash as Hugging Face itself publishes them (sha256 for LFS objects, the git
blob sha1 for small files). A file is accepted only if its size AND hash match;
it is written to ``<name>.part`` while hashing and renamed into place only once
verified, so an interrupted run leaves nothing a daemon would mistake for a
model. ``audiod_models.lock.json`` is written last, atomically, and lists only
what was verified.

Destination: ``--dest``, else ``JARVIS_AUDIOD_MODELS_DIR``, else
``~/.jarvis/models/audiod`` (the daemon's default). The STT variant follows
``--stt-chunk-ms`` / ``JARVIS_AUDIOD_STT_CHUNK_MS`` (160 by default) so the
setup installs the build the daemon is configured to load.

Exit: 0 installed/verified, 1 a file failed verification or could not be
fetched, 2 usage. Stdlib only; Python 3.9+.
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    try:
        from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
    except ModuleNotFoundError:  # run as a file: the checkout this file is in
        import sys as _sys
        from pathlib import Path as _Path

        _sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents
                                     if (p / "backend" / "core" / "state_dirs.py").is_file())))
        from backend.core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import argparse
import datetime as _dt
import hashlib
import json
import os
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

LOCK_NAME = "audiod_models.lock.json"
LOCK_SCHEMA = "audiod_models.lock.1"
_CHUNK = 1 << 20


def default_manifest() -> Path:
    return Path(__file__).resolve().with_name("audio_models.json")


def default_dest() -> Path:
    raw = (os.environ.get("JARVIS_AUDIOD_MODELS_DIR") or "").strip()
    return Path(raw).expanduser() if raw else _state_dirs().data_dir / "models" / "audiod"


def default_chunk_ms() -> int:
    raw = (os.environ.get("JARVIS_AUDIOD_STT_CHUNK_MS") or "").strip()
    try:
        return int(raw) if raw else 160
    except ValueError:
        return 160


def select(manifest: Dict[str, Any], chunk_ms: int) -> List[Dict[str, Any]]:
    """The models one daemon configuration needs: VAD, the STT build for
    *chunk_ms*, and the end-of-turn model."""
    models = manifest.get("models") or []
    out = [m for m in models if m.get("role") in ("vad", "turn")]
    stt = [m for m in models if m.get("role") == "stt" and (m.get("contract") or {}).get("chunk_ms") == chunk_ms]
    if not stt:
        have = sorted({(m.get("contract") or {}).get("chunk_ms") for m in models if m.get("role") == "stt"})
        raise SystemExit(f"no STT build pinned for {chunk_ms} ms chunks (pinned: {have})")
    return out + stt


class Verifier:
    """Hashes a stream as it is written, the way its manifest entry says."""

    def __init__(self, entry: Dict[str, Any]) -> None:
        self.entry = entry
        self.size = 0
        if entry.get("sha256"):
            self.kind, self.want = "sha256", str(entry["sha256"]).lower()
            self.h = hashlib.sha256()
        elif entry.get("git_blob_sha1"):
            self.kind, self.want = "git_blob_sha1", str(entry["git_blob_sha1"]).lower()
            self.h = hashlib.sha1()
            self.h.update(f"blob {int(entry['size'])}\0".encode())   # git's blob header
        else:
            raise ValueError(f"{entry.get('path')}: no hash pinned")

    def update(self, data: bytes) -> None:
        self.size += len(data)
        self.h.update(data)

    def check(self) -> Tuple[bool, str]:
        if self.size != int(self.entry["size"]):
            return False, f"size {self.size}, expected {self.entry['size']}"
        got = self.h.hexdigest()
        if got != self.want:
            return False, f"{self.kind} {got}, expected {self.want}"
        return True, ""


def verify_file(path: Path, entry: Dict[str, Any]) -> Tuple[bool, str]:
    if not path.is_file():
        return False, "missing"
    if path.stat().st_size != int(entry["size"]):
        return False, f"size {path.stat().st_size}, expected {entry['size']}"
    v = Verifier(entry)
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(_CHUNK), b""):
            v.update(block)
    return v.check()


def fetch(url: str, dest: Path, entry: Dict[str, Any], *, timeout: float) -> Tuple[bool, str]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    v = Verifier(entry)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "jarvis-audiod-setup/1"})
        with urllib.request.urlopen(req, timeout=timeout) as r, open(part, "wb") as out:
            for block in iter(lambda: r.read(_CHUNK), b""):
                v.update(block)
                out.write(block)
                if v.size > int(entry["size"]):
                    break          # more than pinned: wrong object; stop reading it
    except Exception as exc:  # noqa: BLE001 -- reported, and nothing is left in place
        part.unlink(missing_ok=True)
        return False, f"fetch failed: {exc}"
    ok, why = v.check()
    if not ok:
        part.unlink()
        return False, why
    os.replace(part, dest)
    return True, ""


def write_path(dest: Path, model: Dict[str, Any], entry: Dict[str, Any]) -> Path:
    """Where the setup writes one file: ``<dest>/<dest_dir>/<file dest>``.
    The daemon (``ModelStore.swift``) opens ``<dest>/<dest_dir>/<loads[i]>``;
    :func:`check_layout` proves every ``loads`` entry is one of these files or
    the directory holding some, so the two cannot disagree."""
    return dest / model["dest_dir"] / entry["dest"]


def check_layout(model: Dict[str, Any]) -> List[str]:
    """The ``loads`` entries no installed file backs (empty: consistent)."""
    dests = [f["dest"] for f in model.get("files") or []]
    loads = model.get("loads") or []
    if not loads:
        return ["<nothing declared to load>"]
    return [ld for ld in loads if not any(d == ld or d.startswith(ld + "/") for d in dests)]


def migrate(root: Path, entry: Dict[str, Any]) -> Optional[str]:
    """Move a file a previous release installed under an older layout into
    its manifest place, if (and only if) it verifies there. Returns where it
    came from, or None. The older layouts are the file's ``dest`` with leading
    directories removed (the Silero bundle's files once landed directly in
    ``silero-vad/``)."""
    target = root / entry["dest"]
    parts = Path(entry["dest"]).parts
    for i in range(1, len(parts)):
        old = root.joinpath(*parts[i:])
        if old == target or not old.is_file():
            continue
        ok, _ = verify_file(old, entry)
        if ok:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(old, target)
            return str(old.relative_to(root))
    return None


def _prune_empty_dirs(root: Path) -> None:
    for d in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            d.rmdir()
        except OSError:
            pass


def write_lock(dest: Path, models: Iterable[Dict[str, Any]]) -> Path:
    doc = {
        "schema": LOCK_SCHEMA,
        "verified_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "models": [{k: m[k] for k in ("name", "role", "repo", "revision", "dest_dir", "loads", "contract", "loaded_by")
                    if k in m} | {"files": [{k: f[k] for k in ("dest", "size", "sha256", "git_blob_sha1") if k in f}
                                            for f in m["files"]]} for m in models],
    }
    fd, tmp = tempfile.mkstemp(dir=str(dest), prefix=".lock.", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True)
        fh.write("\n")
    target = dest / LOCK_NAME
    os.replace(tmp, target)
    return target


def run(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dest", type=Path, default=None)
    ap.add_argument("--manifest", type=Path, default=None)
    ap.add_argument("--stt-chunk-ms", type=int, default=None, choices=(160, 320, 1280))
    ap.add_argument("--base-url", default="https://huggingface.co")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--check", action="store_true", help="verify what is installed; fetch nothing")
    a = ap.parse_args(argv)

    dest = (a.dest or default_dest()).expanduser()
    manifest = json.loads((a.manifest or default_manifest()).read_text(encoding="utf-8"))
    models = select(manifest, a.stt_chunk_ms or default_chunk_ms())
    dest.mkdir(parents=True, exist_ok=True)

    failures = 0
    for m in models:
        bad = check_layout(m)
        if bad:
            print(f"FAILED  {m['name']}: manifest declares {bad} to load but no file installs there")
            failures += 1
            continue
        root = dest / m["dest_dir"]
        moved = 0
        for f in m["files"]:
            target = write_path(dest, m, f)
            ok, why = verify_file(target, f)
            if not ok and not a.check:
                came = migrate(root, f)
                if came is not None:
                    moved += 1
                    print(f"moved   {m['name']}: {came} -> {f['dest']} (verified, not re-downloaded)")
                    continue
            elif not ok and a.check:
                parts = Path(f["dest"]).parts
                if any((root.joinpath(*parts[i:])).is_file() for i in range(1, len(parts))):
                    why = "LAYOUT MISMATCH: present in an older layout; run without --check to move it"
            if ok:
                print(f"ok      {m['name']}: {f['dest']}")
                continue
            if a.check:
                print(f"FAILED  {m['name']}: {f['dest']} ({why})")
                failures += 1
                continue
            url = f"{a.base_url.rstrip('/')}/{m['repo']}/resolve/{m['revision']}/{f['path']}"
            ok, why = fetch(url, target, f, timeout=a.timeout)
            print(f"{'fetched' if ok else 'FAILED '} {m['name']}: {f['dest']}{'' if ok else f' ({why})'}")
            failures += 0 if ok else 1
        if moved:
            _prune_empty_dirs(root)
    if failures:
        # No lock: the daemon must not start on a partial set.
        if not a.check:
            (dest / LOCK_NAME).unlink(missing_ok=True)
        print(f"{failures} file(s) not verified; {LOCK_NAME} {'left as it was' if a.check else 'not written'}.")
        return 1
    if not a.check:
        print(f"verified; wrote {write_lock(dest, models)}")
    return 0


if __name__ == "__main__":
    sys.exit(run())
