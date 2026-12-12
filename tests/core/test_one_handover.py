"""One handover, and a status reply that does not wait on the filesystem
(2026-10-16 01:22).

The running kernel answered `status` in 26 s -- its code identity resolved
every loaded module's path, one GIL hand-back per filesystem call -- so
--restart skipped its handover, and the startup-lock takeover's own handover
(5 s to acknowledge, 30 s to exit) force-killed the old kernel with no
shutdown at all."""
from __future__ import annotations

import asyncio
import os
import sys
import types
from pathlib import Path

import pytest


def test_sources_are_classified_without_resolving_each_module(monkeypatch, tmp_path):
    from backend.core import daemon_handover as dh

    root = tmp_path / "repo"
    (root / "backend" / "core").mkdir(parents=True)
    inside = root / "backend" / "core" / "x.py"
    dotted = str(root / "backend" / ".." / "backend" / "core" / "y.py")
    outside = tmp_path / "site-packages" / "z.py"
    modules = {
        "x": types.SimpleNamespace(__file__=str(inside)),
        "y": types.SimpleNamespace(__file__=dotted),
        "z": types.SimpleNamespace(__file__=str(outside)),
        "built": types.SimpleNamespace(),
    }
    monkeypatch.setattr(sys, "modules", modules)
    monkeypatch.setattr(sys, "path", [str(root), str(tmp_path / "site-packages")])
    calls = []
    real_resolve = Path.resolve

    def counting_resolve(self, *a, **k):
        calls.append(str(self))
        return real_resolve(self, *a, **k)
    monkeypatch.setattr(Path, "resolve", counting_resolve)

    assert dh.loaded_sources(root) == ["backend/core/x.py", "backend/core/y.py"]
    assert len(calls) <= len(sys.path) + 3          # the root and its spellings, not one per module


def test_a_path_entry_inside_the_checkout_maps_back_to_it(monkeypatch, tmp_path):
    from backend.core import daemon_handover as dh

    root = tmp_path / "repo"
    (root / "backend").mkdir(parents=True)
    module = root / "backend" / "m.py"
    monkeypatch.setattr(sys, "modules", {"m": types.SimpleNamespace(__file__=str(module))})
    monkeypatch.setattr(sys, "path", [str(root / "backend")])
    assert dh.loaded_sources(root) == ["backend/m.py"]


def _quiet_kernel(monkeypatch):
    """A stand-in kernel that has begun shutting down (its status says so)
    and keeps going for as long as the test lets it."""
    from backend.core import daemon_handover as dh
    import backend.core.process_identity as pi

    killed = []
    state = {"alive": True}

    def query(sock, request, answer_type=None):
        if request.get("command") == "status":
            return {"success": True, "result": {"state": "shutting_down",
                                                "shutdown": {"budget_s": 3600.0}}}
        return {"success": True}

    monkeypatch.setattr(dh, "_query", query)
    monkeypatch.setattr(dh, "_send", lambda *a, **k: True)
    monkeypatch.setattr(pi, "kill_process_tree", lambda pid, t: killed.append(pid) or True)
    monkeypatch.setattr(dh, "_process_watch",
                        lambda pid: (lambda: state["alive"] and pid not in killed))
    monkeypatch.setenv("JARVIS_RESTART_SETTLE_POLL_S", "0.02")
    return killed, state


def test_a_bounded_handover_ends_at_its_ceiling(monkeypatch):
    from backend.core import daemon_handover as dh

    killed, _ = _quiet_kernel(monkeypatch)
    said = []
    gone = asyncio.run(dh.hand_over(4242, Path("k"), Path("s"), say=said.append,
                                    ceiling_s=0.3, show=False))
    assert gone and killed == [4242]
    assert "terminating its process tree" in said[-1]


def test_a_kernel_shutting_down_is_waited_for_by_its_own_budget(monkeypatch):
    from backend.core import daemon_handover as dh

    killed, state = _quiet_kernel(monkeypatch)

    async def main():
        task = asyncio.ensure_future(dh.hand_over(4242, Path("k"), Path("s"),
                                                  say=lambda s: None, show=False))
        await asyncio.sleep(0.5)          # past any small ceiling: still waiting
        assert not task.done()
        state["alive"] = False            # the old kernel finishes its shutdown
        return await asyncio.wait_for(task, timeout=5)

    assert asyncio.run(main()) is True and killed == []


def test_the_takeover_hands_over_through_the_one_handover():
    src = Path("unified_supervisor.py").read_text(encoding="utf-8")
    start = src.index("async def _graceful_handover(")
    body = src[start:src.index("async def _force_kill_process(", start)]
    assert "hand_over(pid, self._ipc_socket_path" in body
    assert "ceiling_s=self.handover_timeout" in body
    assert "KernelHealthStatus.UNRESPONSIVE,\n            ):" in src   # asked, not killed
    assert "or await asyncio.to_thread(kernel_holder)" in src         # --restart's fallback
