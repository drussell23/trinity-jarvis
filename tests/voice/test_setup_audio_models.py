"""The model setup command: pinned, verified, atomic -- against a local server.

No real weights are downloaded: a loopback HTTP server serves small files
under a manifest whose hashes the test computes, in the same layout as
Hugging Face's ``/<repo>/resolve/<revision>/<path>``.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import threading
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

import importlib.util

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("setup_audio_models", REPO / "scripts" / "voice" / "setup_audio_models.py")
sam = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sam)  # type: ignore[union-attr]


def blob_sha1(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


FILES = {
    "org/vad/resolve/r1/v.mlmodelc/weights/weight.bin": b"\x01" * 4096,
    "org/vad/resolve/r1/v.mlmodelc/model.mil": b"program(1.0)\n",
    "org/stt/resolve/r2/160ms/vocab.json": b'{"a": 1}',
    "org/turn/resolve/r3/st.onnx": b"\x02" * 2048,
}


def manifest(tamper: str = "") -> Dict[str, Any]:
    def entry(url: str, dest: str, lfs: bool) -> Dict[str, Any]:
        data = FILES[url]
        e: Dict[str, Any] = {"path": url.split("/resolve/")[1].split("/", 1)[1], "dest": dest, "size": len(data)}
        if lfs:
            e["sha256"] = hashlib.sha256(data).hexdigest() if tamper != dest else "0" * 64
        else:
            e["git_blob_sha1"] = blob_sha1(data)
        return e
    return {"schema": "audiod_models.1", "models": [
        {"name": "silero_vad", "role": "vad", "repo": "org/vad", "revision": "r1", "dest_dir": "silero-vad",
         "loads": ["v.mlmodelc"], "contract": {"sample_rate": 16000}, "files": [
             entry("org/vad/resolve/r1/v.mlmodelc/weights/weight.bin", "v.mlmodelc/weights/weight.bin", True),
             entry("org/vad/resolve/r1/v.mlmodelc/model.mil", "v.mlmodelc/model.mil", False)]},
        {"name": "parakeet_eou_160ms", "role": "stt", "repo": "org/stt", "revision": "r2", "dest_dir": "parakeet-eou/160ms",
         "loads": ["vocab.json"], "contract": {"chunk_ms": 160}, "files": [entry("org/stt/resolve/r2/160ms/vocab.json", "vocab.json", False)]},
        {"name": "smart_turn", "role": "turn", "repo": "org/turn", "revision": "r3", "dest_dir": "smart-turn",
         "loads": ["st.onnx"], "contract": {"input_seconds": 8}, "files": [entry("org/turn/resolve/r3/st.onnx", "st.onnx", True)]},
    ]}


class Handler(http.server.BaseHTTPRequestHandler):
    hits: Dict[str, int] = {}

    def do_GET(self) -> None:  # noqa: N802
        key = self.path.lstrip("/")
        Handler.hits[key] = Handler.hits.get(key, 0) + 1
        data = FILES.get(key)
        if data is None:
            self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a: Any) -> None:
        pass


@pytest.fixture()
def server() -> Any:
    Handler.hits = {}
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def run(tmp: Path, base: str, man: Dict[str, Any], *extra: str) -> int:
    mp = tmp / "m.json"
    mp.write_text(json.dumps(man))
    return sam.run(["--dest", str(tmp / "models"), "--manifest", str(mp), "--base-url", base,
                    "--stt-chunk-ms", "160", "--timeout", "5", *extra])


def test_installs_verifies_and_writes_the_lock_last(tmp_path: Path, server: str) -> None:
    assert run(tmp_path, server, manifest()) == 0
    d = tmp_path / "models"
    lock = json.loads((d / sam.LOCK_NAME).read_text())
    assert lock["schema"] == sam.LOCK_SCHEMA and {m["role"] for m in lock["models"]} == {"vad", "stt", "turn"}
    assert (d / "smart-turn" / "st.onnx").read_bytes() == FILES["org/turn/resolve/r3/st.onnx"]
    assert not list(d.rglob("*.part"))
    hits = dict(Handler.hits)
    assert run(tmp_path, server, manifest()) == 0              # second run: verified in place, nothing fetched
    assert Handler.hits == hits
    assert run(tmp_path, server, manifest(), "--check") == 0


def test_a_hash_mismatch_installs_nothing_and_writes_no_lock(tmp_path: Path, server: str) -> None:
    assert run(tmp_path, server, manifest(tamper="st.onnx")) == 1
    d = tmp_path / "models"
    assert not (d / sam.LOCK_NAME).exists()
    assert not (d / "smart-turn" / "st.onnx").exists() and not list(d.rglob("*.part"))


def test_a_corrupted_install_is_repaired_and_check_reports_it(tmp_path: Path, server: str) -> None:
    assert run(tmp_path, server, manifest()) == 0
    f = tmp_path / "models" / "silero-vad" / "v.mlmodelc" / "model.mil"
    f.write_bytes(b"program(9.9)\n")                            # same size, different content
    assert run(tmp_path, server, manifest(), "--check") == 1
    assert run(tmp_path, server, manifest()) == 0
    assert f.read_bytes() == FILES["org/vad/resolve/r1/v.mlmodelc/model.mil"]


def test_an_unreachable_source_fails_cleanly(tmp_path: Path) -> None:
    assert run(tmp_path, "http://127.0.0.1:9", manifest()) == 1
    assert not (tmp_path / "models" / sam.LOCK_NAME).exists()


def test_an_old_layout_is_moved_into_place_without_downloading(tmp_path: Path, server: str) -> None:
    """The release-1 bug: Silero's bundle files installed WITHOUT their
    .mlmodelc directory. The fix moves verified files, re-verifies, rewrites
    the lock, and fetches nothing."""
    assert run(tmp_path, server, manifest()) == 0
    root = tmp_path / "models" / "silero-vad"
    bundle = root / "v.mlmodelc"
    for f in list(bundle.rglob("*")):                         # recreate the old, flattened layout
        if f.is_file():
            old = root / f.relative_to(bundle)
            old.parent.mkdir(parents=True, exist_ok=True)
            f.replace(old)
    assert not (bundle / "model.mil").exists()
    assert run(tmp_path, server, manifest(), "--check") == 1   # reported, not mistaken for complete
    hits = dict(Handler.hits)
    assert run(tmp_path, server, manifest()) == 0
    assert Handler.hits == hits                                # nothing re-downloaded
    assert (bundle / "model.mil").read_bytes() == FILES["org/vad/resolve/r1/v.mlmodelc/model.mil"]
    assert not (root / "model.mil").exists() and not (root / "weights").exists()
    lock = json.loads((tmp_path / "models" / sam.LOCK_NAME).read_text())
    assert [m["loads"] for m in lock["models"] if m["role"] == "vad"] == [["v.mlmodelc"]]


def test_a_manifest_whose_loads_no_file_backs_is_refused(tmp_path: Path, server: str) -> None:
    man = manifest()
    man["models"][0]["loads"] = ["elsewhere.mlmodelc"]
    assert run(tmp_path, server, man) == 1
    assert not (tmp_path / "models" / sam.LOCK_NAME).exists()


def test_every_path_the_daemon_loads_is_a_path_the_setup_writes(tmp_path: Path) -> None:
    """For every entry of the REAL manifest: ModelStore.swift opens
    <dest>/<dest_dir>/<loads[i]>; the setup writes <dest>/<dest_dir>/<file dest>.
    Each load must be one of those files or the directory holding some."""
    man = json.loads((REPO / "scripts" / "voice" / "audio_models.json").read_text())
    for m in man["models"]:
        assert sam.check_layout(m) == [], m["name"]
        written = {sam.write_path(tmp_path, m, f) for f in m["files"]}
        for load in m["loads"]:
            target = tmp_path / m["dest_dir"] / load
            assert target in written or any(target in w.parents for w in written), (m["name"], load)


def test_the_real_manifest_is_pinned_completely() -> None:
    man = json.loads((REPO / "scripts" / "voice" / "audio_models.json").read_text())
    for m in man["models"]:
        assert len(m["revision"]) == 40                          # a commit, never a branch
        assert m["files"]
        for f in m["files"]:
            assert f["size"] > 0 and (len(f.get("sha256", "")) == 64 or len(f.get("git_blob_sha1", "")) == 40)
    chunks = sorted(m["contract"]["chunk_ms"] for m in man["models"] if m["role"] == "stt")
    assert chunks == [160, 320, 1280]
    turn = next(m for m in man["models"] if m["role"] == "turn")
    assert turn["contract"]["input_seconds"] == 8
    with pytest.raises(SystemExit):
        sam.select(man, 999)
