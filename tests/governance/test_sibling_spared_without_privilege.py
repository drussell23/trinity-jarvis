"""A serving sibling is spared by every boot sweep on a host that refuses the
system-wide connection table to an unprivileged process (macOS).

2026-11-15 08:38: the takeover ended a healthy J-Prime (PID 27802, model
loaded) because ``serving_sibling_pids`` found its PID through
``psutil.net_connections()``, which macOS refuses without root -- the refusal
was caught as "no listener", so the set every sweep consults was empty.
"""
from __future__ import annotations

from types import SimpleNamespace as NS

import psutil
import pytest

from backend.core import process_identity as pi
from backend.core.ouroboros.governance import trinity_siblings as ts


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    for k in ("JARVIS_PRIME_URL", "JARVIS_PRIME_API_URL", "INVINCIBLE_NODE", "REACTOR_CORE_API_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(pi, "_SYSTEM_TABLE_REFUSED", False)


def _refused(kind="inet"):
    raise psutil.AccessDenied(pid=0)


def _conn(port, status=psutil.CONN_LISTEN):
    return NS(status=status, laddr=NS(port=port))


class _Proc:
    def __init__(self, pid, conns=(), denied=False, children=()):
        self.pid, self._conns, self._denied, self._children = pid, list(conns), denied, list(children)

    def net_connections(self, kind="inet"):
        if self._denied:
            raise psutil.AccessDenied(pid=self.pid)
        return self._conns

    def children(self, recursive=True):
        return [NS(pid=c) for c in self._children]


def _table(monkeypatch, procs):
    by_pid = {p.pid: p for p in procs}
    monkeypatch.setattr(psutil, "net_connections", _refused)
    monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: iter(procs))
    monkeypatch.setattr(psutil, "Process", lambda pid: by_pid[pid] if pid in by_pid else (_ for _ in ()).throw(psutil.NoSuchProcess(pid)))


def test_listeners_are_found_without_the_system_table(monkeypatch):
    _table(monkeypatch, [_Proc(10, [_conn(8000)]), _Proc(11, [_conn(9999)]),
                         _Proc(12, denied=True), _Proc(13, [_conn(8000, status="ESTABLISHED")])])
    assert pi.listener_pids({8000}) == {10}
    assert pi._SYSTEM_TABLE_REFUSED is True          # asked once; each process after that
    assert pi.listener_pids({9999, 8000}) == {10, 11}
    assert pi.listener_pids(set()) == set()


def test_the_serving_mind_is_spared_by_its_own_identity(monkeypatch):
    """J-Prime reports its pid and checkout; confirmed on this host, it and
    its engines are spared even when no port table can be read."""
    _table(monkeypatch, [_Proc(27802, [_conn(8000)], children=(27900,)), _Proc(27900)])
    monkeypatch.setattr(ts, "_get_json", lambda url, timeout:
                        {"code": {"pid": 27802, "root": "/repos/jarvis-prime"}} if url.endswith("/api/version") else None)
    monkeypatch.setattr(ts, "_runs_from", lambda pid, root: pid == 27802 and str(root) == "/repos/jarvis-prime")
    probe = lambda url, timeout: url.startswith("http://127.0.0.1:8000")
    assert ts.serving_sibling_pids(probe=probe) == {27802, 27900}


def test_an_identity_that_names_another_process_is_not_believed(monkeypatch):
    """A reported pid that does not run from the reported checkout, or does
    not listen on the port, is not the sibling: its port's listener is."""
    _table(monkeypatch, [_Proc(500, [_conn(8000)]), _Proc(4242)])
    monkeypatch.setattr(ts, "_get_json", lambda url, timeout: {"code": {"pid": 4242, "root": "/repos/jarvis-prime"}})
    monkeypatch.setattr(ts, "_runs_from", lambda pid, root: True)
    probe = lambda url, timeout: url.startswith("http://127.0.0.1:8000")
    assert ts.serving_sibling_pids(probe=probe) == {500}


def test_a_sibling_that_answers_but_cannot_be_named_spares_its_whole_checkout(monkeypatch, caplog):
    """Fail closed: never an empty answer for a sibling that is serving."""
    _table(monkeypatch, [_Proc(70, denied=True), _Proc(71, denied=True), _Proc(72, denied=True)])
    monkeypatch.setattr(ts, "_get_json", lambda url, timeout: None)
    monkeypatch.setattr(ts, "_runs_from", lambda pid, root: pid in (70, 71))
    monkeypatch.setattr("backend.core.trinity_repos.repo_path", lambda name: __import__("pathlib").Path("/repos/" + name))
    probe = lambda url, timeout: url.startswith("http://127.0.0.1:8000")
    with caplog.at_level("WARNING"):
        assert ts.serving_sibling_pids(probe=probe) == {70, 71}
    assert any("sparing every process run from its checkout" in r.getMessage() for r in caplog.records)


def test_nothing_is_spared_for_a_sibling_that_does_not_answer(monkeypatch):
    _table(monkeypatch, [_Proc(10, [_conn(8000)])])
    monkeypatch.setattr(ts, "_get_json", lambda url, timeout: None)
    assert ts.serving_sibling_pids(probe=lambda url, timeout: False) == set()


def test_a_remote_sibling_names_no_process_here(monkeypatch):
    """Served from another host (WSL/Windows): nothing on this side is it,
    and the fail-closed sweep of its checkout is not this host's either."""
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_BASE_URL", "http://192.168.1.50:8000")
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://192.168.1.50:8000")
    _table(monkeypatch, [_Proc(10, [_conn(8000)])])
    monkeypatch.setattr(ts, "_get_json", lambda url, timeout: None)
    monkeypatch.setattr(ts, "_runs_from", lambda pid, root: True)          # a local checkout exists
    probe = lambda url, timeout: url.startswith("http://192.168.1.50:8000")
    assert ts.serving_sibling_pids(probe=probe) == set()
