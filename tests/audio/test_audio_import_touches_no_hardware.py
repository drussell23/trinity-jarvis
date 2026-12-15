"""Importing the audio package touches no audio hardware.

Importing sounddevice initialises PortAudio. full_duplex_device imported it at
module top, so ``import backend.audio`` (and every module that imports from
the package, the voice loop among them) started the audio host, and on a host
without one the import itself raised PortAudioError
(tests/core/test_boot_loop_gap.py on GitHub's Linux runners, 2026-12-12).
sounddevice is now imported at the first use that needs the device.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from backend.audio import full_duplex_device as fdd

REPO = Path(__file__).resolve().parents[2]


def _import_with_a_sounddevice_that_raises(tmp_path: Path, code: str) -> subprocess.CompletedProcess:
    """Run *code* in a child whose ``sounddevice`` raises the moment it is
    imported, as PortAudio does on a host with no audio."""
    (tmp_path / "sounddevice.py").write_text('raise OSError("PortAudio initialised at import")\n')
    return subprocess.run([sys.executable, "-c", code], cwd=str(REPO), capture_output=True, text=True,
                          timeout=120, env={"PYTHONPATH": f"{tmp_path}", "PATH": "/usr/bin:/bin",
                                            "HOME": str(tmp_path)})


def test_the_audio_package_and_the_voice_loop_import_without_starting_audio(tmp_path: Path) -> None:
    done = _import_with_a_sounddevice_that_raises(
        tmp_path, "import sys, backend.audio, backend.audio.mac_voice_loop; "
                  "print('sounddevice' in sys.modules)")
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().splitlines()[-1] == "False"


def test_a_host_with_no_audio_is_reported_where_the_device_is_used(tmp_path: Path) -> None:
    done = _import_with_a_sounddevice_that_raises(
        tmp_path, "from backend.audio import full_duplex_device as f; "
                  "print(f._sounddevice() is None, f.FullDuplexDevice.__name__)")
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().splitlines()[-1] == "True FullDuplexDevice"
    assert "sounddevice unavailable: OSError" in done.stderr


def test_a_module_already_assigned_is_used_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    stand_in = object()
    monkeypatch.setattr(fdd, "sd", stand_in)
    assert fdd._sounddevice() is stand_in
