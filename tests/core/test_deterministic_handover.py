"""A handover judged by what the kernel reports, and a shutdown request the
kernel cannot fail to honour (2026-10-19 09:25:58).

The memory guard asked kernel 75380 to shut down. The kernel's command
socket acknowledged, the kernel went on emitting its 5 s display heartbeat,
and the handover -- whose only escalation was log SILENCE -- waited 6 min
44 s; the guard sampled no memory for all of it. The kernel's own side had
no record of the request: it never reached cleanup() until a second request
arrived. Now:

* the handover is ASK -> ACCEPT -> DRAIN -> TERMINATE, every stage under a
  deadline, never decided by whether the kernel is still logging;
* the kernel records the request, reports it in ``status``, and enforces it:
  a lifecycle that has not begun to stop within half the accept window is
  cancelled, and its cancellation path is cleanup.
"""
from __future__ import annotations

import asyncio
import time
import types
from pathlib import Path

import pytest

from backend.core import daemon_handover as dh


# ------------------------------------------------------------- the handover
def _kernel(monkeypatch, *, acknowledges=True, state="running", budget_s=None, answers=True):
    """A stand-in kernel behind the handover's three seams (its command
    socket, the stream, its process) plus the terminator. ``k`` is mutable:
    a test moves the kernel through its states."""
    import backend.core.process_identity as pi

    k = {"alive": True, "state": state, "budget_s": budget_s, "answers": answers,
         "asked": [], "streamed": [], "killed": [], "status_polls": 0}

    def query(sock, request, answer_type=None):
        if not k["alive"] or not k["answers"]:
            return None
        if request.get("command") == "shutdown":
            k["asked"].append(time.monotonic())
            return {"success": True, "result": {"acknowledged": True}} if acknowledges else None
        if request.get("command") == "status":
            k["status_polls"] += 1
            shutdown = {} if k["budget_s"] is None else {"budget_s": k["budget_s"]}
            return {"success": True, "result": {"state": k["state"], "shutdown": shutdown}}
        return None

    def kill(pid, grace):
        k["killed"].append((pid, grace))
        k["alive"] = False
        return True

    monkeypatch.setattr(dh, "_query", query)
    monkeypatch.setattr(dh, "_send", lambda sock, req: k["streamed"].append(req) or True)
    monkeypatch.setattr(dh, "_process_watch", lambda pid: (lambda: k["alive"]))
    monkeypatch.setattr(pi, "kill_process_tree", kill)
    monkeypatch.setenv("JARVIS_RESTART_SETTLE_POLL_S", "0.02")
    return k


def _hand_over(**kw):
    said = []
    kw.setdefault("show", False)
    gone = asyncio.run(dh.hand_over(4242, Path("k"), Path("s"), say=said.append, **kw))
    return gone, said


def test_a_kernel_that_acknowledges_and_keeps_talking_is_terminated_on_time(monkeypatch):
    """The 09:25:58 case: acknowledged, still 'running', still logging."""
    k = _kernel(monkeypatch, state="running")
    monkeypatch.setenv("JARVIS_DAEMON_HANDOVER_ACCEPT_S", "1")
    started = time.monotonic()
    gone, said = _hand_over()
    took = time.monotonic() - started
    assert gone and [pid for pid, _ in k["killed"]] == [4242]
    assert 1.0 <= took < 3.0                        # the accept window, not forever
    assert k["status_polls"] >= 2                   # judged by status, repeatedly
    assert any("acknowledged nothing for 1s" in s and "state: running" in s for s in said)


def test_a_kernel_that_reports_stopping_is_waited_for_and_not_killed(monkeypatch):
    k = _kernel(monkeypatch, state="running", budget_s=60.0)

    async def main():
        task = asyncio.ensure_future(dh.hand_over(4242, Path("k"), Path("s"), say=said.append,
                                                  show=False))
        await asyncio.sleep(0.1)
        k["state"] = "shutting_down"                # cleanup has begun
        await asyncio.sleep(0.3)
        assert not task.done()                      # draining by its 60 s budget
        k["alive"] = False                          # it exits on its own
        return await asyncio.wait_for(task, timeout=5)

    said = []
    assert asyncio.run(main()) is True
    assert k["killed"] == []
    assert any("is shutting down" in s for s in said)


def test_the_drain_is_bounded_by_the_budget_the_kernel_reports(monkeypatch):
    """Not by the asker's environment: the kernel says how long it needs."""
    k = _kernel(monkeypatch, state="shutting_down", budget_s=0.4)
    monkeypatch.setenv("JARVIS_FINALLY_SHUTDOWN_TIMEOUT", "3600")
    started = time.monotonic()
    gone, said = _hand_over()
    assert gone and k["killed"]
    assert time.monotonic() - started < 2.0
    assert any("after its 0s budget" in s or "after its 0s" in s for s in said) or \
        any("budget" in s for s in said)


def test_a_command_socket_that_answered_then_closed_is_a_kernel_in_cleanup(monkeypatch):
    """Only cleanup closes the command socket: that is acceptance, not refusal."""
    k = _kernel(monkeypatch, state="running", budget_s=60.0)

    async def main():
        task = asyncio.ensure_future(dh.hand_over(4242, Path("k"), Path("s"), say=said.append,
                                                  show=False))
        await asyncio.sleep(0.1)
        k["answers"] = False                        # IPC server closed, process alive
        await asyncio.sleep(0.3)
        assert not task.done()
        k["alive"] = False
        return await asyncio.wait_for(task, timeout=5)

    said = []
    assert asyncio.run(main()) is True and k["killed"] == []
    assert any("is shutting down" in s for s in said)


def test_an_unanswering_kernel_is_asked_over_the_stream_then_terminated(monkeypatch):
    k = _kernel(monkeypatch, acknowledges=False, answers=False)
    monkeypatch.setenv("JARVIS_DAEMON_HANDOVER_ACCEPT_S", "1")
    gone, said = _hand_over()
    assert gone and k["streamed"] == [{"cmd": "shutdown"}]
    assert k["killed"]
    assert any("asked over the stream" in s for s in said)
    assert any("state: no answer" in s for s in said)


def test_a_ceiling_caps_every_stage(monkeypatch):
    k = _kernel(monkeypatch, state="shutting_down", budget_s=3600.0)
    started = time.monotonic()
    gone, _ = _hand_over(ceiling_s=0.3)
    assert gone and k["killed"]
    assert time.monotonic() - started < 2.0


def test_a_kernel_already_gone_is_not_touched(monkeypatch):
    k = _kernel(monkeypatch)
    k["alive"] = False
    gone, said = _hand_over()
    assert gone and k["killed"] == [] and said == []


def test_the_whole_handover_is_bounded_however_long_the_kernel_talks():
    """Structural: nothing in hand_over waits on the stream or on silence."""
    import inspect
    src = inspect.getsource(dh.hand_over)
    assert "silence" not in src.replace("Silence", "")
    assert "relay(stop_when=lambda: not alive())" in src     # display only
    assert "accept_s()" in src and "shutdown_budget_s()" in src and "kill_grace_s()" in src


def test_a_recycled_pid_is_not_the_kernel(monkeypatch):
    import backend.core.process_identity as pi
    monkeypatch.setattr(dh, "_process_started_at", lambda pid: 100.0)
    monkeypatch.setattr(pi, "is_same_process", lambda pid, started: False)
    monkeypatch.setattr(pi, "pid_alive", lambda pid: True)
    assert dh._process_watch(4242)() is False


def test_the_memory_guard_hands_over_headless():
    src = Path("backend/core/memory_guard.py").read_text(encoding="utf-8")
    start = src.index("async def _hand_over(")
    assert "show=False" in src[start:start + 800]


# ---------------------------------------------------- the kernel's side
def _stub_kernel(us, state):
    kernel = object.__new__(us.JarvisSystemKernel)
    kernel._signal_handler = us.UnifiedSignalHandler()
    kernel._shutdown_request = None
    kernel._lifecycle_task = None
    kernel._shutdown_enforcer = None
    kernel._shutdown_event = asyncio.Event()
    kernel._is_shutting_down = False
    kernel._state = state
    logged = []
    kernel.logger = types.SimpleNamespace(
        error=logged.append, info=logged.append, debug=lambda *a, **k: None,
        warning=logged.append)
    return kernel, logged


def test_a_request_the_lifecycle_does_not_honour_is_enforced_into_cleanup(monkeypatch):
    """The lifecycle task is suspended somewhere that is not the shutdown
    wait. The request is still honoured: the enforcer cancels it, and the
    cancellation path runs cleanup -- with where it was stuck on record."""
    import unified_supervisor as us
    monkeypatch.setenv("JARVIS_DAEMON_HANDOVER_ACCEPT_S", "1")     # enforce at 0.5 s
    monkeypatch.setenv("JARVIS_RESTART_SETTLE_POLL_S", "0.02")
    kernel, logged = _stub_kernel(us, us.KernelState.RUNNING)
    cleaned = []

    async def stuck_somewhere_else():
        never = asyncio.get_running_loop().create_future()
        try:
            await never                              # not the shutdown event
        except asyncio.CancelledError:
            kernel.absorb_enforced_cancel()
            cleaned.append(asyncio.current_task().cancelling())
            return "cleanup"

    async def main():
        kernel._lifecycle_task = asyncio.ensure_future(stuck_somewhere_else())
        await asyncio.sleep(0)
        reply = await kernel._ipc_shutdown()
        result = await asyncio.wait_for(kernel._lifecycle_task, timeout=5)
        return reply, result

    started = time.monotonic()
    reply, result = asyncio.run(main())
    assert reply["acknowledged"] is True
    assert result == "cleanup" and cleaned == [0]     # cancellation absorbed before cleanup
    assert 0.5 <= time.monotonic() - started < 3.0
    assert kernel._shutdown_request["enforced"] is True
    assert kernel._shutdown_request["reason"] == "ipc"
    assert any("was not honoured" in str(m) and "stuck_somewhere_else" in str(m) for m in logged)


def test_a_request_the_lifecycle_honours_is_not_enforced(monkeypatch):
    import unified_supervisor as us
    monkeypatch.setenv("JARVIS_DAEMON_HANDOVER_ACCEPT_S", "1")
    monkeypatch.setenv("JARVIS_RESTART_SETTLE_POLL_S", "0.02")
    kernel, _ = _stub_kernel(us, us.KernelState.RUNNING)

    async def waits_for_shutdown():
        await kernel._signal_handler.wait_for_shutdown()
        kernel._is_shutting_down = True               # cleanup's first act
        await asyncio.sleep(1.0)                       # cleanup still running
        return "clean"

    async def main():
        kernel._lifecycle_task = asyncio.ensure_future(waits_for_shutdown())
        await asyncio.sleep(0)
        await kernel._ipc_shutdown()
        await asyncio.wait_for(kernel._shutdown_enforcer, timeout=5)
        return await kernel._lifecycle_task

    assert asyncio.run(main()) == "clean"             # never cancelled mid-cleanup
    assert kernel._shutdown_request["enforced"] is False
    assert kernel._signal_handler.shutdown_reason == "ipc"


def test_a_second_request_is_the_same_request_not_an_escalation():
    import unified_supervisor as us
    handler = us.UnifiedSignalHandler()
    assert handler.request_shutdown("ipc") is True
    assert handler.request_shutdown("stream") is False
    assert handler.shutdown_count == 1 and handler.shutdown_reason == "ipc"
    assert not handler.is_fast_shutdown


def test_a_request_from_another_thread_wakes_the_loop():
    import threading
    import unified_supervisor as us
    handler = us.UnifiedSignalHandler()

    async def main():
        handler._loop = asyncio.get_running_loop()
        threading.Timer(0.1, handler.request_shutdown, args=("ipc",)).start()
        await asyncio.wait_for(handler.wait_for_shutdown(), timeout=5)

    asyncio.run(main())
    assert handler.shutdown_requested


def test_status_reports_the_shutdown_a_handover_judges_by():
    src = Path("unified_supervisor.py").read_text(encoding="utf-8")
    start = src.index("    async def _ipc_status(self)")
    body = src[start:start + 1600]
    assert '"shutdown": {' in body and '"budget_s": shutdown_budget_s()' in body
    assert '"in_progress": self._shutdown_honoured()' in body


def test_every_external_shutdown_goes_through_the_one_request():
    src = Path("unified_supervisor.py").read_text(encoding="utf-8")
    start = src.index("    async def _ipc_shutdown(self)")
    assert 'self.request_shutdown("ipc")' in src[start:start + 600]
    assert "_supervisor_ipc.set_shutdown_handler(kernel.request_shutdown)" in src
    assert "kernel._lifecycle_task = asyncio.current_task()" in src


def test_a_stream_shutdown_reaches_the_daemons_handler():
    from backend.core import supervisor_ipc

    asked = []
    ipc = supervisor_ipc.SupervisorIPC()
    ipc.set_shutdown_handler(asked.append)

    class _W:
        def write(self, *_): pass
        async def drain(self): pass

    asyncio.run(ipc._handle_command({"cmd": "shutdown"}, _W()))
    assert asked == ["stream"]


def test_an_unhonoured_shutdown_names_the_line_it_is_stuck_on():
    """09:25 and 22:23 on 2026-10-19: the enforcer's report was one frame,
    ``await async_main(args)`` -- ``Task.print_stack`` gives one frame for a
    suspended coroutine. It must show the whole await chain and, when the end
    is a worker thread's future, what that thread is doing."""
    import threading
    import unified_supervisor as us

    release = threading.Event()

    def blocking_io_somewhere():
        release.wait(5)

    async def innermost():
        await asyncio.to_thread(blocking_io_somewhere)

    async def middle():
        await innermost()

    async def lifecycle():
        await middle()

    async def main():
        task = asyncio.ensure_future(lifecycle())
        await asyncio.sleep(0.2)
        try:
            return us.JarvisSystemKernel._describe_task(task)
        finally:
            release.set()
            await task

    where = asyncio.run(main())
    for name in ("in lifecycle", "in middle", "in innermost", "blocking_io_somewhere"):
        assert name in where, f"{name!r} missing from:\n{where}"
