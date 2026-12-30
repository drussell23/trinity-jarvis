"""The kernel never holds two native libraries that cannot share a process.

2026-11-17, two boots died at 41% ("Fatal Python error: Aborted"): loading the
SpeechBrain speech-recognition model's SentencePiece tokenizer, with
coremltools already imported, aborted the process (protobuf's mutex,
SIGABRT). Reproduced alone: coremltools imported first -> the tokenizer load
aborts; the tokenizer loaded first -> importing coremltools hangs. Three
causes, each closed here:

* "Is coremltools there?" was answered by IMPORTING it (the optional
  dependency manager, the Neural Engine check), so its native code was in the
  kernel for nobody.
* "Memory is tight and no cloud exists" read as "memory is fine", so the boot
  loaded every engine registered instead of only what voice unlock needs.
* The SpeechBrain speech-recognition engine was loaded though nothing reads it.

And the pair itself is known in one place (``backend.core.native_conflicts``):
whichever side comes second is REFUSED -- an exception its caller reports --
instead of an abort or a hang nothing can report.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, List

import pytest

REPO = Path(__file__).resolve().parents[2]


def _python(code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(REPO)!r})\n"
                           + textwrap.dedent(code)], capture_output=True, text=True, timeout=180)


def test_asking_whether_a_package_is_installed_does_not_import_it():
    run = _python("""
        from backend.core import optional_dependencies as od
        import importlib.util
        installed = importlib.util.find_spec("coremltools") is not None
        assert od.is_coreml_available() is installed
        assert "coremltools" not in sys.modules, "the availability check imported it"
        if installed:
            assert od.get_optional_module("coremltools") is not None and "coremltools" in sys.modules
        print("ok", installed)
    """)
    assert run.returncode == 0 and run.stdout.startswith("ok"), run.stderr[-2000:]


def test_an_installed_package_that_does_not_import_is_unavailable_when_used(tmp_path, monkeypatch):
    from backend.core import optional_dependencies as od
    (tmp_path / "jarvis_broken_pkg_xyz").mkdir()
    (tmp_path / "jarvis_broken_pkg_xyz" / "__init__.py").write_text("raise RuntimeError('native library missing')\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = od.OptionalDependencyManager.__new__(od.OptionalDependencyManager)
    od.OptionalDependencyManager.__init__(manager)
    monkeypatch.setitem(manager.KNOWN_DEPENDENCIES, "jarvis_broken_pkg_xyz", od.DependencyInfo(
        name="broken", import_name="jarvis_broken_pkg_xyz", category=od.DependencyCategory.MISC, description="x"))
    assert manager.check_dependency("jarvis_broken_pkg_xyz") is True          # installed
    assert manager.get_module("jarvis_broken_pkg_xyz") is None                 # but it does not import
    assert manager.check_dependency("jarvis_broken_pkg_xyz") is False
    assert "native library missing" in (manager.get_error("jarvis_broken_pkg_xyz") or "")
    assert manager.check_dependency("jarvis_no_such_pkg_xyz") is False


def test_the_classifiers_neural_engine_check_reads_the_version_without_importing():
    run = _python("""
        import importlib.util
        from backend.core import coreml_intent_classifier as cic
        c = object.__new__(cic.CoreMLIntentClassifier)
        c._write_cross_repo_state = lambda **k: None
        c.neural_engine_available = False
        c._check_neural_engine()
        assert "coremltools" not in sys.modules, "it imported coremltools to log a version"
        print("ok")
    """)
    assert run.returncode == 0 and run.stdout.strip() == "ok", run.stderr[-2000:]


def test_the_neural_engine_check_and_the_classifiers_fallback_do_not_import_coremltools():
    run = _python("""
        import importlib.util
        from backend.core import dynamic_component_manager as dcm
        owner = next(c for c in vars(dcm).values() if isinstance(c, type) and "_check_neural_engine" in vars(c))
        o = object.__new__(owner); o.is_m1 = True
        assert o._check_neural_engine() is (importlib.util.find_spec("coremltools") is not None)
        assert "coremltools" not in sys.modules
        print("ok")
    """)
    assert run.returncode == 0 and run.stdout.strip() == "ok", run.stderr[-2000:]


def test_the_speech_recognition_engine_nothing_reads_is_off_unless_asked(monkeypatch):
    run = _python("""
        import os
        os.environ.pop("JARVIS_ML_ENABLE_SPEECHBRAIN_STT", None)
        from backend.voice_unlock.ml_engine_registry import MLConfig
        assert MLConfig.ENABLE_SPEECHBRAIN_STT is False
        print("ok")
    """)
    assert run.returncode == 0 and run.stdout.strip() == "ok", run.stderr[-2000:]
    import subprocess as sp
    used = sp.run(["git", "grep", "-n", "-E", r"get_engine\(\"speechbrain_stt\"\)|_engines\[\"speechbrain_stt\"\]\.", "--",
                   "backend/*.py"], cwd=REPO, capture_output=True, text=True).stdout
    assert used.strip() == "" or "ml_engine_registry.py" in used, f"something reads it now:\n{used}"


@pytest.mark.asyncio
async def test_tight_memory_and_no_cloud_load_only_what_voice_unlock_needs(monkeypatch):
    from backend.voice_unlock import ml_engine_registry as mer
    MLConfig = mer.MLConfig
    monkeypatch.setattr(MLConfig, "SKIP_PREWARM", False)
    monkeypatch.setattr(MLConfig, "CLOUD_FIRST_MODE", False)
    monkeypatch.setattr("backend.core.cloud_switch.gcp_enabled", lambda: True)   # GCP on; the account refuses
    monkeypatch.setattr(MLConfig, "check_memory_pressure",
                        classmethod(lambda cls: (True, 2.5, "Low RAM: 2.5GB < 6.0GB")))
    monkeypatch.setattr(MLConfig, "cloud_refusal", classmethod(lambda cls: "the GCP account refuses every call: billing"))
    registry = mer.MLEngineRegistry()
    did: List[str] = []

    async def cloud(*a, **k):
        did.append("cloud")
        return (False, "x")

    async def local_ecapa(reason):
        did.append(f"ecapa:{reason}")
        return True

    async def ready(*a, **k):
        return True
    monkeypatch.setattr(registry, "_activate_cloud_routing", cloud)
    monkeypatch.setattr(registry, "_verify_cloud_backend_ready", cloud)
    monkeypatch.setattr(registry, "_fallback_to_local_ecapa", local_ecapa)
    monkeypatch.setattr(registry, "_verify_semantic_readiness", ready)
    for name, engine in registry._engines.items():
        async def refuse(*a, _n=name, **k):
            raise AssertionError(f"engine {_n} was loaded in full")
        monkeypatch.setattr(engine, "load", refuse)
    status = await registry.prewarm_all_blocking(startup_decision=None)
    assert did == ["ecapa:no cloud (the GCP account refuses every call: billing)"]   # no cloud attempt
    assert status.is_ready and status.prewarm_completed


# -- the pair, known once, refused from either side ------------------------------------

def _library(name: str):
    """A module as a real library is: loaded from a file."""
    import types
    module = types.ModuleType(name)
    module.__file__ = f"/site-packages/{name}/__init__.py"
    return module


@pytest.fixture
def conflicts(monkeypatch):
    """``native_conflicts`` looking at a module table of the test's own --
    the real one holds whatever this test process imported (torchvision brings
    TensorFlow in), and removing a native library from it is not safe."""
    import types
    from backend.core import native_conflicts as nc
    nc.reset_for_tests()
    table: dict = {}
    monkeypatch.setattr(nc, "sys", types.SimpleNamespace(modules=table))
    yield types.SimpleNamespace(nc=nc, modules=table, library=_library)
    nc.reset_for_tests()


def test_whichever_side_comes_second_is_refused(conflicts):
    nc, modules = conflicts.nc, conflicts.modules
    nc.refuse(nc.SENTENCEPIECE_MODEL, "a model")                              # nothing to meet: fine
    nc.refuse(nc.COREMLTOOLS, "a model")
    for library in ("coremltools", "tensorflow"):
        modules[library] = _library(library)
        with pytest.raises(nc.NativeLibraryConflict, match=f"cannot share this process with {library}"):
            nc.refuse(nc.SENTENCEPIECE_MODEL, "the speech recognition model 'x'")
        del modules[library]
    nc.loaded(nc.SENTENCEPIECE_MODEL)
    for side in (nc.COREMLTOOLS, nc.TENSORFLOW):
        with pytest.raises(nc.NativeLibraryConflict, match="sentencepiece model"):
            nc.refuse(side, "a model")
    modules["sentencepiece"] = _library("sentencepiece")    # the module alone is not a model: harmless
    nc.reset_for_tests()
    nc.refuse(nc.COREMLTOOLS, "the CoreML intent model")


def test_an_empty_folder_named_like_a_library_is_not_the_library(conflicts):
    """An uninstalled package can leave a folder of bytecode caches behind:
    Python imports it as an empty namespace package. That is not TensorFlow,
    and a tokenizer may load beside it."""
    import types
    nc, modules = conflicts.nc, conflicts.modules
    shell = types.ModuleType("tensorflow")
    shell.__spec__ = types.SimpleNamespace(origin=None)
    modules["tensorflow"] = shell
    nc.refuse(nc.SENTENCEPIECE_MODEL, "a model")                              # not refused
    modules["tensorflow"] = _library("tensorflow")
    with pytest.raises(nc.NativeLibraryConflict):
        nc.refuse(nc.SENTENCEPIECE_MODEL, "a model")


def test_a_speech_recognition_model_is_refused_beside_coremltools_before_any_load(conflicts, monkeypatch):
    from backend.voice.engines import speechbrain_engine as sbe
    nc, modules = conflicts.nc, conflicts.modules
    called: List[str] = []

    class EncoderDecoderASR:
        @classmethod
        def from_hparams(cls, **kw):
            called.append("load")
            return "model"
    EncoderDecoderASR.__module__ = "speechbrain.inference.ASR"
    monkeypatch.setattr(sbe, "ensure_speechbrain_patches_applied", lambda: None)
    monkeypatch.setattr(sbe, "_load_with_meta_tensor_recovery", lambda fn, name: fn())
    modules["coremltools"] = _library("coremltools")
    with pytest.raises(nc.NativeLibraryConflict):
        sbe.safe_from_hparams(EncoderDecoderASR, model_name="asr", source="x")
    assert called == [] and not nc.present(nc.SENTENCEPIECE_MODEL)
    del modules["coremltools"]
    assert sbe.safe_from_hparams(EncoderDecoderASR, model_name="asr", source="x") == "model"
    assert nc.present(nc.SENTENCEPIECE_MODEL)                                 # recorded: CoreML is refused now

    class EncoderClassifier:                                                  # a speaker model: no tokenizer
        @classmethod
        def from_hparams(cls, **kw):
            return "ecapa"
    EncoderClassifier.__module__ = "speechbrain.inference.speaker"
    modules["coremltools"] = _library("coremltools")
    assert sbe.safe_from_hparams(EncoderClassifier, model_name="ecapa", source="x") == "ecapa"


def test_the_coreml_intent_model_is_refused_beside_a_tokenizer_and_pytorch_answers(conflicts, monkeypatch, tmp_path):
    from backend.core import coreml_intent_classifier as cic
    nc = conflicts.nc
    already = "coremltools" in sys.modules
    nc.loaded(nc.SENTENCEPIECE_MODEL)
    c = object.__new__(cic.CoreMLIntentClassifier)
    c.coreml_model_path = tmp_path / "intent_classifier.mlpackage"
    c.coreml_model = "stale"
    monkeypatch.setattr(cic, "is_coreml_available", lambda: True)
    assert c._load_coreml_model() is False and c.coreml_model is None
    assert ("coremltools" in sys.modules) == already                         # refused before any import


def test_with_the_real_libraries_the_second_side_is_refused_and_the_process_lives():
    """The reproduction of the crash, made safe: no abort, no hang."""
    model = next(Path.home().glob(".cache/huggingface/hub/models--speechbrain--asr-wav2vec2-commonvoice-en/"
                                  "snapshots/*/tokenizer.ckpt"), None)
    import importlib.util
    if model is None or importlib.util.find_spec("coremltools") is None:
        pytest.skip("needs the cached SpeechBrain tokenizer and coremltools")
    coreml_first = _python(f"""
        import coremltools
        import sentencepiece as spm   # (importing the engine module brings TensorFlow in too, through torchvision)
        from backend.voice.engines.speechbrain_engine import _tokenizer_load
        from backend.core.native_conflicts import NativeLibraryConflict
        try:
            _tokenizer_load("the tokenizer", lambda: spm.SentencePieceProcessor(model_file={str(model)!r}))
        except NativeLibraryConflict:
            print("refused")
    """)
    assert coreml_first.returncode == 0 and coreml_first.stdout.strip() == "refused", coreml_first.stderr[-1500:]
    tokenizer_first = _python(f"""
        import sentencepiece as spm
        from backend.core import native_conflicts as nc
        spm.SentencePieceProcessor(model_file={str(model)!r})
        nc.loaded(nc.SENTENCEPIECE_MODEL)                  # what the loader records after a load
        for side in (nc.COREMLTOOLS, nc.TENSORFLOW):
            try:
                nc.refuse(side, side)
            except nc.NativeLibraryConflict:
                print("refused", side)
    """)
    assert tokenizer_first.returncode == 0, tokenizer_first.stderr[-1500:]
    assert tokenizer_first.stdout.split("\n")[:2] == ["refused coremltools", "refused tensorflow"]
