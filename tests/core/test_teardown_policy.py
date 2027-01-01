"""The bounds of the kernel's stop are declared in the policy (``backend/core/teardown``)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from backend.core import policy_file, teardown

REPO = Path(__file__).resolve().parents[2]
POLICY = REPO / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
#: Every key a step of the stop reads, and the step that reads it.
READ_BY = {"backend_stop_s": "unified_supervisor.py", "backend_cancel_s": "unified_supervisor.py",
           "thread_cleanup_s": "unified_supervisor.py", "thread_exit_wait_s": "backend/core/thread_manager.py"}


@pytest.fixture
def declared(monkeypatch):
    held = {}
    monkeypatch.setattr(policy_file, "section", lambda name: dict(held) if name == "teardown" else {})
    return held


def test_a_step_gets_what_the_policy_declares(declared):
    declared["backend_stop_s"] = 5
    assert teardown.seconds("backend_stop_s", 15.0) == 5.0


def test_this_runs_override_wins(declared, monkeypatch):
    declared["backend_stop_s"] = 5
    monkeypatch.setenv("JARVIS_TEARDOWN_BACKEND_STOP_S", "0.5")
    assert teardown.seconds("backend_stop_s", 15.0) == 0.5


@pytest.mark.parametrize("bad", [None, 0, -1, "soon", True, float("inf"), float("nan"), [], {}])
def test_a_value_that_is_not_a_positive_number_of_seconds_is_not_used(declared, monkeypatch, bad):
    declared["backend_stop_s"] = bad
    monkeypatch.setenv("JARVIS_TEARDOWN_BACKEND_STOP_S", "never")
    assert teardown.seconds("backend_stop_s", 15.0) == 15.0


def test_a_policy_that_cannot_be_read_never_refuses_a_stop(monkeypatch):
    def unreadable(name):
        raise OSError("the policy file is gone")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert teardown.seconds("backend_stop_s", 15.0) == 15.0


def test_the_shipped_policy_declares_every_bound_the_stop_reads():
    shipped = yaml.safe_load(POLICY.read_text())["teardown"]
    assert set(READ_BY) <= set(shipped)        # (every key, and no other: tests/core/test_stop_steps.py)
    assert all(teardown._positive(shipped[key]) is not None for key in READ_BY)
    # The whole measured path fits the stop the operator asked for (< 5 s is the target of the
    # steps together; no single bound may be longer than the 15 s that was waited out).
    assert shipped["backend_stop_s"] <= 5 and shipped["thread_exit_wait_s"] <= 1


@pytest.mark.parametrize("key, reader", sorted(READ_BY.items()))
def test_each_bound_is_read_where_the_step_is(key, reader):
    assert f'teardown.seconds("{key}"' in (REPO / reader).read_text().replace("_teardown_seconds(", "teardown.seconds(")


# -- the kernel's own two steps (its methods, lifted from the source: the kernel is not imported) ----------

def _kernel_method(name: str):
    """The kernel's method *name*, compiled alone, and its source."""
    import ast
    import sys
    import textwrap
    source = (REPO / "unified_supervisor.py").read_text()
    node = next(n for n in ast.walk(ast.parse(source))
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    text = textwrap.dedent(ast.get_source_segment(source, node))
    scope = {"sys": sys}
    exec(compile(text, f"<kernel {name}>", "exec"), scope)   # noqa: S102 -- the repo's own source
    return scope[name], text


class _Kernel:
    class logger:                                            # noqa: N801
        debug = staticmethod(lambda *a, **k: None)

    class _signal_handler:                                   # noqa: N801
        shutdown_reason = "SIGHUP"


@pytest.mark.parametrize("imported_as", ["backend.core.ov_sibling", "core.ov_sibling"])
def test_the_shutdown_gate_tells_o_v_however_it_was_imported(monkeypatch, imported_as):
    import sys
    import types
    told = []
    monkeypatch.setitem(sys.modules, imported_as, types.SimpleNamespace(refuse_starts=told.append))
    refuse, _ = _kernel_method("_refuse_child_starts")
    refuse(_Kernel(), "cleanup")
    assert "SIGHUP" in told                                  # the signal's own reason, not "cleanup"


def test_the_shutdown_gate_is_where_o_v_is_told():
    _, gate = _kernel_method("_begin_shutdown")
    assert "self._refuse_child_starts(reason)" in gate


def test_a_fault_telling_o_v_never_stops_the_shutdown(monkeypatch):
    import sys
    import types

    def broken(_why):
        raise RuntimeError("no")
    monkeypatch.setitem(sys.modules, "backend.core.ov_sibling", types.SimpleNamespace(refuse_starts=broken))
    refuse, _ = _kernel_method("_refuse_child_starts")
    refuse(_Kernel(), "cleanup")


@pytest.mark.parametrize("imported_as", ["backend.api.device_stream_manager", "api.device_stream_manager"])
def test_the_streams_are_ended_before_the_server_is_asked_to_stop(monkeypatch, imported_as):
    import sys
    import types
    ended = []
    manager = types.SimpleNamespace(end_all=lambda *, reason: ended.append(reason))
    monkeypatch.setitem(sys.modules, imported_as, types.SimpleNamespace(get_device_manager=lambda: manager))
    end, _ = _kernel_method("_end_live_streams")
    end(_Kernel(), "cleanup")
    assert "the server is stopping (cleanup)" in ended
    _, stop = _kernel_method("_stop_backend_in_process")
    assert stop.index("self._end_live_streams(reason)") < stop.index("should_exit = True")

