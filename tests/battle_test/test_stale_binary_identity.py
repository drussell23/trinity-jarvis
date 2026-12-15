"""The stale-binary warning asks the filesystem whether two folders are one, never their spelling.

2026-12-06: ``ov`` warned "stale ov binary" on the operator's Mac because the
code root was spelt ``.../jarvis`` and the repo ``.../JARVIS`` -- one folder
on a case-insensitive volume, two strings to a text comparison.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.core.ouroboros.battle_test import daemon_provenance as dp


def _flipped(path: Path) -> Path:
    """*path* with the case of its last part flipped."""
    return path.with_name(path.name.swapcase())


def _volume_ignores_case(folder: Path) -> bool:
    probe = folder / "CaseProbe"
    probe.mkdir()
    return _flipped(probe).exists()


def test_a_folder_is_inside_itself_and_its_ancestors_only(tmp_path):
    deep = tmp_path / "repo" / "backend" / "core"
    deep.mkdir(parents=True)
    (tmp_path / "other").mkdir()
    repo = tmp_path / "repo"
    assert dp._inside(repo, repo) and dp._inside(deep, repo)
    assert not dp._inside(repo, deep) and not dp._inside(repo, tmp_path / "other")
    assert not dp._inside(tmp_path / "other", repo)


def test_a_sibling_whose_name_starts_like_the_repo_is_not_inside_it(tmp_path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo-copy" / "backend").mkdir(parents=True)
    assert not dp._inside(tmp_path / "repo-copy" / "backend", tmp_path / "repo")


def test_another_spelling_of_one_folder_is_that_folder(tmp_path):
    if not _volume_ignores_case(tmp_path):
        pytest.skip("this volume tells spellings apart: two spellings are two folders here")
    repo = tmp_path / "Repo"
    (repo / "backend").mkdir(parents=True)
    assert dp._inside(_flipped(repo), repo) and dp._inside(repo, _flipped(repo))
    assert dp._inside(_flipped(repo) / "backend", repo)


def test_a_link_to_the_repo_is_the_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "backend").mkdir(parents=True)
    link = tmp_path / "link"
    try:
        link.symlink_to(repo, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("links cannot be made here")
    assert dp._inside(link, repo) and dp._inside(link / "backend", repo) and dp._inside(repo, link)


def test_identity_is_what_the_filesystem_says_whatever_the_spelling(tmp_path, monkeypatch):
    """Any platform: the filesystem (stood in for here) says two differently
    spelt folders are one, and says two equally named ones are not."""
    one, other = tmp_path / "a" / "x", tmp_path / "b" / "x"
    same = {(str(one), str(tmp_path / "ALIAS"))}
    monkeypatch.setattr(os.path, "samefile", lambda a, b: (str(a), str(b)) in same)
    assert dp._inside(one, tmp_path / "ALIAS") and dp._inside(one / "deep", tmp_path / "ALIAS")
    assert not dp._inside(other, tmp_path / "ALIAS") and not dp._inside(one, one)   # equal text is not asked


def test_folders_that_cannot_be_asked_about_are_compared_as_written(tmp_path):
    gone = tmp_path / "gone" / "repo"
    assert dp._inside(gone, gone) and dp._inside(gone / "backend", gone)
    assert not dp._inside(gone, tmp_path / "elsewhere") and not dp._inside(gone, gone / "backend")


def test_no_warning_for_the_repo_under_another_spelling(monkeypatch):
    import backend
    code_root = Path(backend.__file__).resolve().parent.parent
    if not _flipped(code_root).exists():
        pytest.skip("this volume tells spellings apart")
    monkeypatch.setenv("JARVIS_REPO_PATH", str(_flipped(code_root)))
    assert dp.client_binary_warning() == ""


def test_no_warning_from_inside_the_repo_or_for_a_repo_inside_the_code_root(monkeypatch):
    import backend
    code_root = Path(backend.__file__).resolve().parent.parent
    monkeypatch.setenv("JARVIS_REPO_PATH", str(code_root / "backend"))
    assert dp.client_binary_warning() == ""
    monkeypatch.setenv("JARVIS_REPO_PATH", str(code_root.parent))
    assert dp.client_binary_warning() == ""


def test_a_real_copy_elsewhere_still_warns_and_names_both(monkeypatch, tmp_path):
    import backend
    code_root = Path(backend.__file__).resolve().parent.parent
    monkeypatch.setenv("JARVIS_REPO_PATH", str(tmp_path))
    said = dp.client_binary_warning()
    assert dp._shown(code_root) in said and dp._shown(tmp_path.resolve()) in said
    assert "pip install" not in said and "\n" not in said


def test_a_filesystem_that_cannot_answer_is_silent(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_REPO_PATH", str(tmp_path))
    monkeypatch.setattr(dp, "_inside", lambda a, b: (_ for _ in ()).throw(RuntimeError("boom")))
    assert dp.client_binary_warning() == ""


def test_a_path_under_home_is_shown_from_home(tmp_path):
    from pathlib import Path
    assert dp._shown(Path.home() / "Trinity AI" / "jarvis") == "~/Trinity AI/jarvis"
    assert dp._shown(Path("/opt/other")) == "/opt/other"
