"""backend.core.shutdown_diagnostics -- its record holds no credential, is private, and reads no source file."""
from __future__ import annotations

import inspect
import json
import linecache
import stat
import sys

import pytest

from backend.core import shutdown_diagnostics as sd


@pytest.fixture
def diagnostics(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "_forensics_file", tmp_path / "forensics.json")
    monkeypatch.setattr(sd.ShutdownDiagnostics, "_instance", None, raising=False)
    monkeypatch.setenv("JARVIS_EXAMPLE_HMAC_SECRET", "not-a-real-secret")
    monkeypatch.setenv("JARVIS_EXAMPLE_MODE", "quiet")
    made = object.__new__(sd.ShutdownDiagnostics)
    made.__dict__.update(_startup_time=0.0, _startup_time_iso="", _events=[], _checkpoints={},
                         _event_lock=sd.threading.Lock(), _shutdown_triggered=False, _shutdown_trigger_info=None)
    made._initial_env = made._capture_env_snapshot()
    made._write_forensics_header()
    return made


def asked_by(diagnostics):
    return _public(diagnostics)


def _public(diagnostics):
    return diagnostics.record_event("trigger", "asked to stop")


def test_a_credentials_value_is_never_written_and_the_rest_is(diagnostics):
    asked_by(diagnostics)
    text = sd._forensics_file.read_text()
    said = json.loads(text)
    assert "not-a-real-secret" not in text
    for shown in (said["initial_environment"], said["events"][0]["environment_snapshot"]):
        assert shown["JARVIS_EXAMPLE_HMAC_SECRET"] == "<withheld>"
        assert shown["JARVIS_EXAMPLE_MODE"] == "quiet"


def test_nothing_is_shown_when_the_rule_cannot_be_asked(monkeypatch):
    monkeypatch.setitem(sys.modules, "backend.core.redaction.egress_redactor", None)
    assert sd._shown("JARVIS_EXAMPLE_MODE", "quiet") == "<withheld>"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_the_record_is_private(diagnostics):
    asked_by(diagnostics)
    assert stat.S_IMODE(sd._forensics_file.stat().st_mode) == 0o600


def test_who_asked_is_named_without_reading_a_source_file(diagnostics, monkeypatch):
    read = []
    with monkeypatch.context() as patched:
        for module, name in ((inspect, "findsource"), (linecache, "getline"), (linecache, "updatecache")):
            real = getattr(module, name)
            patched.setattr(module, name, lambda *a, _n=name, _r=real, **k: (read.append(_n), _r(*a, **k))[1])
        linecache.clearcache()
        event = asked_by(diagnostics)
    assert read == []
    assert (event.source_module, event.source_function) == ("test_shutdown_diagnostics_record.py", "asked_by")
    assert event.source_line == asked_by.__code__.co_firstlineno + 1
    last = event.stack_trace.strip().splitlines()[-1]
    assert last.endswith("in asked_by") and f"line {event.source_line}," in last
