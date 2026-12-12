"""The mesh keeps its data where backend/core/state_dirs.py puts the data
folder: it does not read JARVIS_HOME again, which a JARVIS_DATA_DIR outranks."""
from __future__ import annotations

from pathlib import Path

from backend.core import state_dirs as sd
from backend.neural_mesh.config import NeuralMeshConfig


def test_an_empty_data_directory_is_the_resolvers_data_folder() -> None:
    cfg = NeuralMeshConfig()
    assert Path(cfg.data_directory) == sd.get().data_dir / "neural_mesh"
    assert Path(cfg.log_directory) == Path(cfg.data_directory) / "logs"


def test_jarvis_home_does_not_outrank_the_data_folder(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "elsewhere"))
    assert Path(NeuralMeshConfig().data_directory) == sd.get().data_dir / "neural_mesh"


def test_a_named_data_directory_is_kept(tmp_path) -> None:
    assert NeuralMeshConfig(data_directory=str(tmp_path)).data_directory == str(tmp_path)
