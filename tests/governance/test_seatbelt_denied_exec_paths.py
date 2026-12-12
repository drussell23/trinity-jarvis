"""The sandbox denies a forbidden program wherever this machine keeps it.

Wave 1A named a package manager's prefix as a literal (the host-path fence
went red). Where a machine keeps its tools is its PATH: every folder on it is
searched -- not only the first match -- so a second copy of a denied program
cannot be run from another folder.
"""
from __future__ import annotations

import os
from pathlib import Path

from backend.core import policy_file
from backend.core.ouroboros.governance import seatbelt_sandbox as sb


def program(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def declared(monkeypatch, *, input_control=(), denied=()) -> None:
    sections = {"command_policy": {"input_control": {"programs": list(input_control)}},
                "runtime_sandbox": {"denied_exec_programs": list(denied)}}
    monkeypatch.setattr(policy_file, "section", lambda name: sections.get(name) or {})


def test_every_copy_on_the_path_is_denied_not_only_the_first(tmp_path, monkeypatch):
    first, second = program(tmp_path / "a", "harmless-tool"), program(tmp_path / "b", "harmless-tool")
    program(tmp_path / "b", "other-tool")
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "a"), "relative/bin", str(tmp_path / "b"), "/bin"]))
    declared(monkeypatch, input_control=["harmless-tool"], denied=["other-tool", "nowhere-tool", "harmless-tool", " "])
    found = sb._denied_exec_paths()
    for path in (first, second, tmp_path / "b" / "other-tool"):
        assert str(path) in found and str(path.resolve()) in found
    assert not any("nowhere-tool" in p for p in found) and len(found) == len(set(found))


def test_a_link_is_denied_under_both_its_names(tmp_path, monkeypatch):
    real = program(tmp_path / "real", "harmless-tool")
    (tmp_path / "links").mkdir()
    (tmp_path / "links" / "harmless-tool").symlink_to(real)
    monkeypatch.setenv("PATH", str(tmp_path / "links"))
    declared(monkeypatch, denied=["harmless-tool"])
    found = sb._denied_exec_paths()
    assert str(tmp_path / "links" / "harmless-tool") in found and str(real.resolve()) in found


def test_the_oss_own_folder_is_searched_even_when_the_path_is_empty(monkeypatch):
    monkeypatch.setenv("PATH", "")
    declared(monkeypatch, denied=["env"])                                  # /usr/bin/env exists on every Mac
    assert "/usr/bin/env" in sb._denied_exec_paths()


def test_nothing_declared_or_an_unreadable_policy_denies_nothing_and_never_raises(monkeypatch):
    declared(monkeypatch)
    assert sb._denied_exec_paths() == ()

    def unreadable(name):
        raise OSError("policy")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert sb._denied_exec_paths() == ()


def test_no_package_managers_prefix_is_written_in_the_sandbox():
    source = Path(sb.__file__).read_text()
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    assert "/opt/" not in code and "Cellar" not in code and "host_tools.search_path()" in code
