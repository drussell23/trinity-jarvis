"""The audio package loads its names on first use.

Importing one submodule, such as the audio daemon's client, must not load the
voice stack: ``sounddevice`` loads PortAudio, which on Linux runs ``ldconfig``
and ``gcc`` to find it, so a test that only imported the client started
processes there. Checked in a fresh interpreter, so nothing this session
imported earlier hides it.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _fresh(code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True, timeout=120)


def test_importing_the_daemon_client_loads_no_voice_stack():
    done = _fresh("import sys, backend.audio.mac_audio_daemon\n"
                  "print(sorted(m for m in ('sounddevice', 'backend.audio.audio_bus',"
                  " 'backend.audio.full_duplex_device') if m in sys.modules))")
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip() == "[]"


def test_every_exported_name_comes_from_its_own_module():
    import backend.audio as audio
    assert set(audio.__all__) == set(audio._EXPORTS) | set(audio._RENAMED)
    for name, module in audio._EXPORTS.items():
        assert getattr(audio, name).__module__ == f"backend.audio.{module}", name
    for name, (module, attr) in audio._RENAMED.items():
        source = __import__(f"backend.audio.{module}", fromlist=[attr])
        assert getattr(audio, name) is getattr(source, attr), name


def test_a_name_the_package_does_not_export_is_an_attribute_error():
    import backend.audio as audio
    with pytest.raises(AttributeError, match="no_such_name"):
        audio.no_such_name  # noqa: B018
