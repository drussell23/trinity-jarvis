"""Tools are found where this machine has them -- the tool's own override, else
the user's PATH -- never under a package manager's prefix written in the code
(desktop_distribution.md D7). A service is given the installing user's PATH,
since launchd gives it none."""
from __future__ import annotations

import os
from pathlib import Path

from backend.core import host_tools as ht


def tool(folder: Path, name: str, executable: bool = True) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(0o755 if executable else 0o644)
    return p


def test_search_path_keeps_absolute_folders_once_in_order(tmp_path) -> None:
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    env = {"PATH": os.pathsep.join([a, "relative/bin", "", b, a + "/", b])}
    assert ht.search_path(env) == [a, b]
    assert ht.search_path({}) == []


def test_a_tool_is_found_on_the_path_given(tmp_path) -> None:
    found = tool(tmp_path / "pm" / "bin", "frob")
    env = {"PATH": os.pathsep.join([str(tmp_path / "empty"), str(found.parent)])}
    assert ht.find_tool("frob", env=env) == str(found)
    assert ht.find_tool("frob", env={"PATH": str(tmp_path / "empty")}) is None


def test_the_tools_own_override_wins_and_a_bad_one_is_not_trusted(tmp_path) -> None:
    on_path = tool(tmp_path / "bin", "frob")
    named = tool(tmp_path / "elsewhere", "frob-custom")
    not_executable = tool(tmp_path / "x", "frob", executable=False)
    env = {"PATH": str(on_path.parent)}
    assert ht.find_tool("frob", override="FROB_PATH", env={**env, "FROB_PATH": str(named)}) == str(named)
    # Named but not an executable: ignored, as a missing tool would be.
    assert ht.find_tool("frob", override="FROB_PATH", env={**env, "FROB_PATH": str(not_executable)}) == str(on_path)
    assert ht.find_tool("frob", override="FROB_PATH", env={**env, "FROB_PATH": str(tmp_path / "gone")}) == str(on_path)


def test_several_override_names_are_tried_in_order(tmp_path) -> None:
    first, second = tool(tmp_path / "1", "frob"), tool(tmp_path / "2", "frob")
    names = ("NEW_FROB_PATH", "FROB_PATH")
    assert ht.find_tool("frob", override=names, env={"FROB_PATH": str(second), "PATH": ""}) == str(second)
    assert ht.find_tool("frob", override=names,
                        env={"NEW_FROB_PATH": str(first), "FROB_PATH": str(second), "PATH": ""}) == str(first)


def test_a_non_executable_match_on_path_is_not_a_tool(tmp_path) -> None:
    tool(tmp_path / "bin", "frob", executable=False)
    assert ht.find_tool("frob", env={"PATH": str(tmp_path / "bin")}) is None


def test_a_service_path_puts_its_own_folders_first_then_the_users(tmp_path) -> None:
    venv_bin, user_a, user_b = str(tmp_path / "venv/bin"), str(tmp_path / "pm/bin"), "/usr/bin"
    env = {"PATH": os.pathsep.join([user_a, venv_bin, user_b, "relative"])}
    assert ht.service_path(venv_bin, env=env) == os.pathsep.join([venv_bin, user_a, user_b])
    assert ht.service_path("", "not/absolute", env=env) == os.pathsep.join([user_a, venv_bin, user_b])


def test_nothing_here_starts_a_process(monkeypatch, tmp_path) -> None:
    import subprocess
    def refuse(*a, **k):
        raise AssertionError("host_tools started a process")
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    ht.find_tool("frob", override="FROB_PATH", env={"PATH": str(tmp_path)})
    ht.service_path(str(tmp_path))


# -- yabai: one answer for its executable --------------------------------------


def test_yabai_executable_honours_both_spellings_then_path(tmp_path, monkeypatch) -> None:
    from backend.core import desktop_truth as dt
    on_path = tool(tmp_path / "bin", "yabai")
    old, new = tool(tmp_path / "old", "yabai"), tool(tmp_path / "new", "yabai")
    for var in dt.YABAI_EXECUTABLE_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PATH", str(on_path.parent))
    assert dt.yabai_executable() == str(on_path)
    monkeypatch.setenv("YABAI_PATH", str(old))
    assert dt.yabai_executable() == str(old)
    monkeypatch.setenv("JARVIS_YABAI_PATH", str(new))
    assert dt.yabai_executable() == str(new)
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    monkeypatch.delenv("YABAI_PATH")
    monkeypatch.delenv("JARVIS_YABAI_PATH")
    assert dt.yabai_executable() is None


def test_a_yabai_message_needs_no_binary(monkeypatch, tmp_path) -> None:
    """The detector's command lines name yabai bare when it is not installed:
    a -m message is parsed the same and never runs anything."""
    from backend.core import desktop_truth as dt
    from backend.vision import yabai_space_detector as ysd
    for var in dt.YABAI_EXECUTABLE_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert ysd._yabai_binary() == "yabai"
    assert ysd._yabai_binary("/some/where/yabai") == "/some/where/yabai"
    assert dt.message_args([ysd._yabai_binary(), "-m", "query", "--spaces"]) == ("query", "--spaces")
    assert dt.message_args(["/any/prefix/bin/yabai", "-m", "query", "--spaces"]) == ("query", "--spaces")


# -- a service is given the installing user's PATH --------------------------------------


def test_the_installed_agent_carries_the_users_path_after_its_venv(tmp_path, monkeypatch) -> None:
    from backend.core.ouroboros.cli import trinity_installer as inst
    user_bin = tmp_path / "pm" / "bin"
    user_bin.mkdir(parents=True)
    monkeypatch.setenv("PATH", os.pathsep.join([str(user_bin), "/usr/bin", "/bin"]))
    python = tmp_path / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    plist = inst.build_supervisor_plist(python=python)
    parts = plist["EnvironmentVariables"]["PATH"].split(os.pathsep)
    assert parts[0] == str(python.parent)
    assert str(user_bin) in parts and parts.index(str(user_bin)) > 0
    assert parts[1:] == [p for p in os.environ["PATH"].split(os.pathsep) if p != str(python.parent)]
