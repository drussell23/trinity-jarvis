"""Tests for Exercise 2.2. Run: pytest docs/architecture/paper_assets/exercises/part-ii -k ex_2_2"""
from __future__ import annotations

import hashlib
import json
import random
import struct
from pathlib import Path

import pytest

from _exlib import load

m = load("ex_2_2_adapter_registry")
M, T = "qwen3-coder-ov:30b", "qwen3-coder-ov:30b-trial"
EVIDENCE = {"format": {"tasks": 6, "candidate": 6}, "heldout": {"verdict": "better"}}


def test_names():
    assert m.canonical_name("qwen3-coder") == "qwen3-coder:latest"
    assert m.canonical_name("  ns/model:30b ") == "ns/model:30b"
    assert m.canonical_name("host:5000/ns/model") == "host:5000/ns/model:latest"   # a port is not a tag
    assert m.canonical_name("") == ""
    assert m.trial_name(M) == T and m.trial_name("qwen3-coder") == "qwen3-coder:latest-trial"
    assert m.model_of(T) == M and m.model_of(M) == M and m.model_of("x") == "x:latest"


def test_publish_is_a_trial_and_never_what_the_model_serves():
    r = m.Registry(M)
    out = r.publish("v1")
    assert out == {"version": "v1", "active": m.ORIGIN, "status": m.TRIAL}
    assert r.served(M) == m.ORIGIN_ADAPTERS and r.served(T) == ("v1",)
    assert r.record["trial"] == "v1" and r.record["active"] == m.ORIGIN
    assert [v["version"] for v in r.record["versions"]] == [m.ORIGIN, "v1"]


def test_a_trial_activates_only_with_evidence_and_activation_is_atomic():
    r = m.Registry(M)
    r.publish("v1")
    before = json.dumps(r.record, sort_keys=True, default=list)
    for bad in (None, {}, "yes"):
        with pytest.raises(m.AdapterRejected):
            r.activate("v1", bad)
    assert json.dumps(r.record, sort_keys=True, default=list) == before   # nothing was saved
    assert r.activate("v1", EVIDENCE) == {"active": "v1", "previous": m.ORIGIN}
    assert r.served(M) == ("v1",) and r.served(T) is None
    assert r.entry("v1")["status"] == m.VERIFIED and r.record["trial"] is None


def test_a_newer_trial_abandons_the_unfinished_one():
    r = m.Registry(M)
    r.publish("v1")
    r.publish("v2")
    assert r.entry("v1")["status"] == m.ABANDONED and r.entry("v1")["adapters"] == ()
    assert "v1" not in r.files and r.served(T) == ("v2",) and r.record["trial"] == "v2"
    with pytest.raises(m.AdapterRejected):
        r.activate("v1", EVIDENCE)


def test_rollback_is_one_step_of_undo():
    r = m.Registry(M)
    r.publish("v1"); r.activate("v1", EVIDENCE)
    r.publish("v2"); r.activate("v2", EVIDENCE)
    assert r.rollback() == {"active": "v1", "previous": "v2"}
    assert r.rollback() == {"active": "v2", "previous": "v1"}        # an undo of the undo, not a stack
    with pytest.raises(m.AdapterRejected):
        m.Registry(M).rollback()


def test_rejecting_trial_active_and_origin():
    r = m.Registry(M)
    r.publish("v1"); r.activate("v1", EVIDENCE)
    r.publish("v2")
    out = r.reject("v2")
    assert out["active"] == "v1" and out["restored"] is None
    assert r.served(T) is None and "v2" not in r.files and r.served(M) == ("v1",)
    out = r.reject("v1")                                  # the only fine-tune: back to origin
    assert out["active"] == m.ORIGIN and r.served(M) == m.ORIGIN_ADAPTERS
    assert r.record["previous"] is None
    with pytest.raises(m.AdapterRejected):
        r.reject(m.ORIGIN)
    with pytest.raises(m.AdapterRejected):
        r.reject("nope")


def test_reconcile_abandons_an_open_trial_and_makes_serving_follow_the_record():
    r = m.Registry(M)
    assert r.reconcile() == []
    r.publish("v1")
    assert r.reconcile() == [{"abandoned": "v1"}]
    assert r.served(T) is None and "v1" not in r.files and r.served(M) == m.ORIGIN_ADAPTERS
    r.publish("v2"); r.activate("v2", EVIDENCE)
    assert r.reconcile() == []                            # a clean boot changes nothing
    r.record["active"], r.record["previous"] = m.ORIGIN, "v2"   # crash between the two writes
    assert r.reconcile() == [{"restored": m.ORIGIN}]
    assert r.served(M) == m.ORIGIN_ADAPTERS


def test_the_reject_defect_leaves_the_model_on_a_deleted_file():
    # §5.5 "Defects": activate v1, activate v2, reject v1, publish v3, restart, reject v2.
    r = m.Registry(M)
    r.publish("v1"); r.activate("v1", EVIDENCE)
    r.publish("v2"); r.activate("v2", EVIDENCE)
    r.reject("v1")
    assert r.record["previous"] is None
    r.publish("v3"); r.reconcile()                        # v3 abandoned at boot
    with pytest.raises(m.AdapterRejected):
        r.reject("v2")
    assert r.record["active"] == "v2" and r.entry("v2")["status"] == m.REJECTED   # the save stuck
    assert r.served(M) == ("v2",) and "v2" not in r.files                         # a deleted file
    assert r.reconcile() == [{"restored": "v2"}] and r.served(M) == ()            # next boot: bare base


def _invariants(r):
    if r.record is None:
        return
    trials = [v["version"] for v in r.record["versions"] if v["status"] == m.TRIAL]
    assert trials == ([r.record["trial"]] if r.record["trial"] else [])
    live = {f for v in r.record["versions"] if v["status"] not in (m.REJECTED, m.ABANDONED) for f in v["adapters"]}
    assert r.files <= live
    assert r.record["versions"][0]["version"] == m.ORIGIN
    if r.served(T) is not None:
        assert r.served(T) == (r.record["trial"],)


def _random_ops(rng, n):
    ops, k = [], 0
    for _ in range(n):
        x = rng.random()
        if x < 0.3:
            k += 1
            ops.append(("publish", f"v{k}"))
        elif x < 0.55:
            ops.append(("activate", rng.randint(0, k + 1), rng.choice([None, {}, EVIDENCE])))
        elif x < 0.65:
            ops.append(("rollback",))
        elif x < 0.9:
            ops.append(("reject", rng.randint(0, k + 1)))
        else:
            ops.append(("restart",))
    return ops


def _pick(versions, i):
    return versions[i] if i < len(versions) else "nope"


def test_random_sequences_keep_the_registry_invariants():
    rng = random.Random(3)
    for _ in range(300):
        r = m.Registry(M)
        for op in _random_ops(rng, 30):
            names = [v["version"] for v in (r.record or {"versions": []})["versions"]]
            try:
                if op[0] == "publish":
                    r.publish(op[1])
                elif op[0] == "activate":
                    r.activate(_pick(names, op[1]), op[2])
                elif op[0] == "rollback":
                    r.rollback()
                elif op[0] == "reject":
                    r.reject(_pick(names, op[1]))
                else:
                    r.reconcile()
            except m.AdapterRejected:
                pass
            _invariants(r)


# ------------------------------------------------------------------ oracle: the real AdapterRegistry
def _gguf(path: Path, kv: dict) -> Path:
    """A minimal GGUF v3 header, as jarvis-prime/tests/engine/test_engine.py:25 writes them."""
    def s(x: str) -> bytes:
        b = x.encode()
        return struct.pack("<Q", len(b)) + b
    body = b"".join(s(k) + (struct.pack("<I", 8) + s(v) if isinstance(v, str) else
                            struct.pack("<I", 4) + struct.pack("<I", v)) for k, v in kv.items())
    path.write_bytes(b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kv)) + body)
    return path


_BASE = "Qwen3 Coder 30B A3B Instruct"


@pytest.fixture
def real(tmp_path, monkeypatch):
    pytest.importorskip("yaml")
    ar = pytest.importorskip("jarvis_prime.engine.adapter_registry")
    ms = pytest.importorskip("jarvis_prime.engine.model_store")
    monkeypatch.setenv("JPRIME_ENGINE_ADAPTER_DIR", str(tmp_path / "adapters"))
    monkeypatch.setenv("JPRIME_ENGINE_MODELS", str(tmp_path / "models.yaml"))
    root = tmp_path / "om"
    (root / "blobs").mkdir(parents=True)
    _gguf(root / "blobs" / "sha256-base", {"general.architecture": "qwen3moe", "general.name": _BASE})
    (root / "blobs" / "sha256-lora").write_bytes(b"GGUF-lora")
    (root / "blobs" / "sha256-params").write_text(json.dumps({"temperature": 0.7}))
    man = root / "manifests" / "registry.ollama.ai" / "library" / "qwen3-coder-ov"
    man.mkdir(parents=True)
    (man / "30b").write_text(json.dumps({"layers": [
        {"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:base"},
        {"mediaType": "application/vnd.ollama.image.adapter", "digest": "sha256:lora"},
        {"mediaType": "application/vnd.ollama.image.params", "digest": "sha256:params"}]}))
    store = ms.ModelStore(ms.DeclaredModels(tmp_path / "models.yaml"), ms.OllamaManifestStore(root))
    assert store.resolve(M) is not None and store.resolve(M).adapter_paths
    lora = _gguf(tmp_path / "lora.gguf", {"general.architecture": "qwen3moe", "general.type": "adapter",
                                          "adapter.type": "lora", "general.base_model.0.name": _BASE}).read_bytes()
    return ar, store, tmp_path, lora


def _adapters(paths, tmp):
    out = []
    for p in paths or []:
        p = Path(p)
        out.append(p.stem if (tmp / "adapters") in p.parents else "origin-blob")
    return tuple(out)


def _snap_real(ar, reg, tmp):
    vpath = reg._versions_path(M)
    if not vpath.exists():
        rec = None
    else:
        st = json.loads(vpath.read_text())
        rec = (st.get("active"), st.get("previous"), st.get("trial"),
               [(v["version"], v.get("status"), _adapters(v.get("adapters"), tmp)) for v in st["versions"]])
    decl = {mm["name"]: _adapters(mm.get("adapters"), tmp) for mm in (reg._declared().get("models") or [])}
    files = {p.stem for p in (tmp / "adapters").rglob("*.gguf")}
    return rec, decl.get(M), decl.get(T), files


def _snap_model(r):
    rec = None if r.record is None else (
        r.record.get("active"), r.record.get("previous"), r.record.get("trial"),
        [(v["version"], v["status"], tuple(v["adapters"])) for v in r.record["versions"]])
    return rec, r.declared.get(M), r.declared.get(T), set(r.files)


@pytest.mark.oracle
def test_names_match_the_real_registry(real):
    ar, *_ = real
    ms = pytest.importorskip("jarvis_prime.engine.model_store")
    for n in ["qwen3-coder", M, T, " ns/x:1 ", "host:5000/ns/model", "a:b-trial", ""]:
        assert m.canonical_name(n) == ms.canonical_name(n)
        if n.strip():
            assert m.trial_name(n) == ar.trial_name(n) and m.model_of(n) == ar.model_of(n)
    assert (m.TRIAL, m.VERIFIED, m.REJECTED, m.ABANDONED, m.TRIAL_SUFFIX) == \
           (ar.TRIAL, ar.VERIFIED, ar.REJECTED, ar.ABANDONED, ar.TRIAL_SUFFIX)


def _lockstep(ar, store, tmp, lora, ops):
    reg, model, n_pub, version, got = ar.AdapterRegistry(store), m.Registry(M), 0, None, None
    for step, op in enumerate(ops):
        names = [v["version"] for v in (model.record or {"versions": []})["versions"]]
        outcome = []
        for side in ("real", "model"):
            try:
                if op[0] == "publish":
                    if side == "real":
                        n_pub += 1
                        data = lora + b"\0" * n_pub
                        version = reg.publish(M, data, sha256=hashlib.sha256(data).hexdigest())["version"]
                    else:
                        model.publish(version)
                elif op[0] == "activate":
                    v = _pick(names, op[1])
                    (reg.activate(M, v, verification=op[2]) if side == "real" else model.activate(v, op[2]))
                elif op[0] == "rollback":
                    (reg.rollback(M) if side == "real" else model.rollback())
                elif op[0] == "reject":
                    v = _pick(names, op[1])
                    (reg.reject(M, v, "bad") if side == "real" else model.reject(v))
                elif side == "real":
                    reg = ar.AdapterRegistry(store)                  # a restarted engine
                    got = [{k: x for k, x in c.items() if k != "model"} for c in reg.reconcile()]
                else:
                    assert model.reconcile() == got
                outcome.append(None)
            except (ar.AdapterRejected, m.AdapterRejected) as exc:
                outcome.append(type(exc).__name__)
        assert (outcome[0] is None) == (outcome[1] is None), (step, op, outcome)
        assert _snap_model(model) == _snap_real(ar, reg, tmp), (step, op)
    return model


@pytest.mark.oracle
@pytest.mark.parametrize("seed", range(6))
def test_model_agrees_with_the_real_registry_step_by_step(real, seed):
    _lockstep(*real, _random_ops(random.Random(100 + seed), 45))


# Index i names the i-th published version (0 is origin), as _pick reads the version list.
SCRIPTS = {
    "reject_defect_abandoned": [("publish",), ("activate", 1, EVIDENCE), ("publish",), ("activate", 2, EVIDENCE),
                                ("reject", 1), ("publish",), ("restart",), ("reject", 2), ("restart",)],
    "reject_defect_open_trial": [("publish",), ("activate", 1, EVIDENCE), ("publish",), ("activate", 2, EVIDENCE),
                                 ("reject", 2), ("publish",), ("reject", 1), ("restart",)],
    "rollback_with_an_open_trial": [("publish",), ("activate", 1, EVIDENCE), ("publish",), ("rollback",),
                                    ("activate", 2, EVIDENCE), ("rollback",), ("reject", 1), ("restart",)],
}


@pytest.mark.oracle
@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_model_agrees_with_the_real_registry_on_the_edge_paths(real, name):
    model = _lockstep(*real, SCRIPTS[name])
    if name.startswith("reject_defect"):
        assert model.entry(model.record["active"])["status"] == m.REJECTED
