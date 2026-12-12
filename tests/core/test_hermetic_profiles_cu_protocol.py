"""Batch 0b-2b part 2b-1: no unit test reaches a paid provider, a job's task
budget profile only ever tightens its task, and the computer-use loop speaks
Anthropic's tool through a protocol named by the policy.

Nothing here reaches the network: the guard's hook is called directly, and a
client that would go out is refused before it connects.
"""
from __future__ import annotations

import ast
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import task_budget as tb
from tests import network_guard as ng

REPO = Path(__file__).resolve().parents[2]


def _mine():
    return os.environ.get("PYTEST_CURRENT_TEST", "").rsplit(" (", 1)[0]


# ------------------------------------------------------------------ the network guard
def test_the_providers_hosts_are_read_from_the_clients_own_configuration():
    hosts = ng.provider_hosts()
    assert "api.anthropic.com" in hosts and "api.doubleword.ai" in hosts
    assert not hosts & {"localhost", "127.0.0.1", "::1"}


def test_a_lookup_of_a_paid_providers_host_is_refused_and_the_test_named(monkeypatch):
    monkeypatch.delenv(ng.LIVE_ENV, raising=False)
    with pytest.raises(PermissionError) as refused:
        ng._hook("socket.getaddrinfo", ("api.anthropic.com", 443, 0, 0, 0))
    assert "stand-in at the seam" in str(refused.value)
    assert ng._hook("socket.getaddrinfo", ("localhost", 8000, 0, 0, 0)) is None          # J-Prime: local
    assert ng._hook("socket.connect", ("api.anthropic.com", 443)) is None                 # one event is watched
    taken = ng.take(_mine())                                                              # (this test's own subject)
    assert [a.host for a in taken] == ["api.anthropic.com"]


def test_live_tests_opt_in(monkeypatch):
    monkeypatch.setenv(ng.LIVE_ENV, "1")
    assert ng._hook("socket.getaddrinfo", ("api.anthropic.com", 443, 0, 0, 0)) is None
    assert ng.take(_mine()) == []


def test_a_real_client_in_a_unit_test_is_stopped_before_it_connects(monkeypatch):
    """What happened to the planner's tests: a client with a placeholder key
    went out. Now the lookup is refused, even with a key that looks real."""
    import anthropic
    monkeypatch.delenv(ng.LIVE_ENV, raising=False)

    async def go():
        client = anthropic.AsyncAnthropic(api_key="sk-ant-placeholder", max_retries=0)
        await client.messages.create(model="claude-haiku-5-5", max_tokens=1,
                                     messages=[{"role": "user", "content": "hi"}])
    with pytest.raises(Exception):
        asyncio.run(go())
    attempts = ng.take(_mine())
    assert attempts and {a.host for a in attempts} == {"api.anthropic.com"}


def test_the_guard_is_installed_for_every_test_session():
    source = (REPO / "tests/conftest.py").read_text(encoding="utf-8")
    assert "network_guard.install()" in source and "network_guard.take(item.nodeid)" in source


# ------------------------------------------------------------------ budget profiles
def test_a_profile_names_tighter_limits_than_the_default():
    default = tb.limits()
    question = tb.limits("screen_question")
    assert all(q <= d for q, d in zip(question, default)) and question != default
    assert tb.limits("no_such_profile") == default


def test_a_job_inside_a_task_is_a_frame_of_its_own_and_leaves_the_task_as_it_was(monkeypatch):
    # 2026-11-25 22:26: a screen look narrowed the whole turn to 3 calls, for
    # good. A job's profile is now its own frame, linked to the task: its
    # limits apply while it runs, and the task's are never touched.
    profiles = {None: (0.5, 1.0, 40), "screen_question": (0.05, 0.1, 3), "big": (5.0, 10.0, 400)}
    monkeypatch.setattr(tb, "limits", lambda profile=None: profiles.get(profile, profiles[None]))
    with tb.task_scope("t1") as task:
        assert (task.caps.soft_usd, task.caps.hard_usd, task.caps.max_calls) == (0.5, 1.0, 40)
        with tb.task_scope(profile="screen_question") as inner:
            assert inner is not task and inner.parent is task and tb.current() is inner
            assert (inner.caps.hard_usd, inner.caps.max_calls) == (0.1, 3)
            assert inner.caps.parent is task.caps and inner.ledgers is task.ledgers
            assert inner.task_id.startswith("t1/screen_question.") and inner.scope == "screen_question"
        assert tb.current() is task and (task.caps.hard_usd, task.caps.max_calls) == (1.0, 40)
        with tb.task_scope(profile="big") as big:
            # its own limits are the profile's; the task's frame above still binds
            # every call it makes (spend_ledger checks the whole chain)
            assert [f.caps.max_calls for f in big.frames()] == [400, 40]
        with tb.task_scope() as step:
            assert step is task                                                  # a step is the task
    with tb.task_scope(profile="screen_question") as alone:
        assert (alone.caps.hard_usd, alone.caps.max_calls) == (0.1, 3) and alone.parent is None


def test_screen_questions_and_vision_goals_name_their_profiles():
    for rel, profile in (("backend/vision/screen_question.py", "screen_question"),
                         ("backend/vision/lean_loop.py", "vision_task")):
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        named = [k.value.value for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and ast.unparse(n.func).endswith("task_scope") for k in n.keywords
                 if k.arg == "profile" and isinstance(k.value, ast.Constant)]
        assert named == [profile], rel


# ------------------------------------------------------------------ the computer-use protocol
def test_the_policy_names_the_tool_version_the_loop_speaks():
    from backend.core.voice_brain_lane import job_spec
    from backend.vision import computer_use_protocol as cup
    spec = job_spec("computer_use")
    protocol = cup.for_spec(spec)
    assert protocol.version == spec["computer_use_tool_version"]
    with pytest.raises(ValueError):
        cup.for_spec({"computer_use_tool_version": "computer_toolset_29990101"})


def test_computer_20251124_reads_the_action_from_the_computer_tools_input():
    from backend.vision.computer_use_protocol import Computer20251124
    protocol = Computer20251124()
    assert protocol.tools(1280, 800) == [{"type": "computer_20251124", "name": "computer",
                                          "display_width_px": 1280, "display_height_px": 800}]
    content = [SimpleNamespace(type="text", text="I will click"),
               SimpleNamespace(type="tool_use", id="t1", name="computer", input={"action": "left_click",
                                                                                    "coordinate": [10, 20]}),
               SimpleNamespace(type="tool_use", id="t2", name="computer", input={}),
               SimpleNamespace(type="tool_use", id="t3", name="bash", input={"command": "ls"})]
    calls = protocol.calls(content)
    assert [(c.id, c.action, c.refusal) for c in calls] == [("t1", "left_click", ""), ("t2", "screenshot", ""),
                                                            ("t3", "", "Unknown tool: bash")]
    assert calls[0].params["coordinate"] == [10, 20]


def test_the_loop_reads_calls_only_through_the_protocol():
    source = (REPO / "backend/vision/lean_loop.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    loop = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_loop_computer_use")
    body = ast.unparse(loop)
    assert "protocol.calls(" in body and "protocol.tools(" in body
    assert "block.input" not in body and "'computer'" not in body and '"computer"' not in body
