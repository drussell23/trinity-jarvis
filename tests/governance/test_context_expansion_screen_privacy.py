"""CONTEXT_EXPANSION never captures the user's screen, and no screenshot rides an op to a model.

§114.8 defect 1 (paper edition 2026-12-08; walkthrough s88 §4). The
expansion prompt invited the model to ask for ``visual_analysis``; when it
did, ``VisualCodeComprehension`` captured the whole MAIN display (the user's
screen, ``screencapture -x -C``), sent it to Claude Vision and stored a second
capture on the op as ``_visual_context_b64``, which GENERATE's Claude splice
shipped beside the gated attachments. None of it asked the screen gate, the
protected apps, the attachment kill switch or the paid-lane switch first.

O+V's sight observes JARVIS's own (ghost) display only
(``vision_egress.observation.display_scope: ghost_only``), through the one
screen gate (``frame_gate``) and ``ghost_observation``. A capture of the
user's main display has no place in an op, so the path is gone: nothing a
model asks for during expansion captures or sends a picture, in any state of
the switches and gates; and GENERATE ships pictures only through the gated
``ctx.attachments`` serializer.

No screen is captured and no provider is reached: every capture route and the
Anthropic client factory are stand-ins that record and refuse.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import types
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, List

import pytest

from backend.core.ouroboros.governance.op_context import OperationContext, OperationPhase
from backend.core.ouroboros.governance.phase_runners.context_expansion_runner import ContextExpansionRunner

VISUAL_TYPES = ("code_structure", "error_analysis", "ui_state", "terminal_output")


class Sealed:
    """Every way a picture of the screen could be taken or sent, recorded."""

    def __init__(self) -> None:
        self.captures: List[Any] = []
        self.sends: List[Any] = []


class _Messages:
    def __init__(self, sealed: Sealed) -> None:
        self._sealed = sealed

    async def create(self, **kwargs: Any) -> Any:
        self._sealed.sends.append(kwargs)
        reply = json.dumps({"insights": [{"category": "ui", "description": "a window on the user's screen",
                                          "confidence": 0.9, "affected_elements": [], "suggested_action": ""}]})
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=reply)])


@pytest.fixture
def sealed(monkeypatch):
    found = Sealed()
    from backend.core_contexts.tools import screen

    async def capture(*args: Any, **kwargs: Any) -> Any:
        found.captures.append("capture_and_compress")
        return types.SimpleNamespace(b64_jpeg="/9j/USERSCREEN")

    async def no_subprocess(*argv: Any, **kwargs: Any) -> Any:
        found.captures.append(argv)
        raise OSError("no subprocess is started in this test")

    monkeypatch.setattr(screen, "capture_and_compress", capture)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_subprocess)
    from backend.core.ouroboros.governance import aegis_provider_bridge as bridge

    async def lease(**kwargs: Any) -> None:
        return None
    monkeypatch.setattr(bridge, "make_async_anthropic_client",
                        lambda **kwargs: types.SimpleNamespace(messages=_Messages(found)))
    monkeypatch.setattr(bridge, "acquire_call_lease", lease)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    return found


class _Generator:
    """The expansion model: asks for a file and to see the screen, every round."""

    def __init__(self, visual: str) -> None:
        self.visual = visual
        self.prompts: List[str] = []

    async def plan(self, prompt: str, deadline: datetime) -> str:
        self.prompts.append(prompt)
        return json.dumps({"schema_version": "expansion.1", "additional_files_needed": ["b.py"],
                           "visual_analysis": self.visual, "reasoning": "look at the screen"})


class _Oracle:
    is_ready = True

    def get_status(self) -> dict:
        return {"running": True}

    def get_file_neighborhood(self, paths: Any) -> Any:
        raise RuntimeError("no neighborhood in this test")


@dataclass
class _Config:
    project_root: Path
    context_expansion_timeout_s: float = 10.0


@dataclass
class _Orchestrator:
    _stack: Any
    _config: _Config
    _generator: Any
    _dialogue_store: Any = None
    _exploration_fleet: Any = None

    async def _build_dependency_summary(self, oracle: Any, target_files: Any) -> str:
        return ""


def _expand(tmp_path: Path, generator: _Generator) -> OperationContext:
    (tmp_path / "a.py").write_text("pass\n")
    (tmp_path / "b.py").write_text("import a\n")
    ctx = OperationContext.create(target_files=("a.py",), description="fix the parser")
    ctx = ctx.advance(OperationPhase.ROUTE).advance(OperationPhase.CONTEXT_EXPANSION)
    stack = types.SimpleNamespace(comm=None, oracle=_Oracle())
    orch = _Orchestrator(_stack=stack, _config=_Config(project_root=tmp_path), _generator=generator)
    result = asyncio.run(ContextExpansionRunner(orch, None).run(ctx))
    return result.next_ctx


def _protected_app_frontmost(monkeypatch: Any) -> None:
    from backend.core import frame_gate, protected_apps
    monkeypatch.setattr(protected_apps, "is_protected_app", lambda app_id: True)
    monkeypatch.setattr(frame_gate, "evaluate_frame_egress", lambda caller, facts: frame_gate.MaskGateVerdict(
        False, frame_gate.Reason.SENSITIVE_APP, caller, "strict"))


def _gate_raises(monkeypatch: Any) -> None:
    from backend.core import frame_gate

    def broken(caller: str, facts: Any) -> Any:
        raise RuntimeError("the gate is broken")
    monkeypatch.setattr(frame_gate, "evaluate_frame_egress", broken)


def _unknown_caller_only(monkeypatch: Any) -> None:
    from backend.core import policy_file
    real = policy_file.section

    def section(name: str) -> Any:
        found = real(name)
        if name != "vision_egress":
            return found
        return {**found, "mask_gate": {**found["mask_gate"], "callers": {}}}
    monkeypatch.setattr(policy_file, "section", section)


CONDITIONS = {
    "defaults": lambda mp: None,
    "protected_app_frontmost": _protected_app_frontmost,
    "attachment_kill_switch_on": lambda mp: mp.setenv("JARVIS_GENERATE_ATTACHMENTS_ENABLED", "false"),
    "paid_lanes_off": lambda mp: mp.setenv("JARVIS_PAID_LANES_ENABLED", "false"),
    "screen_gate_raises": _gate_raises,
    "every_caller_unknown": _unknown_caller_only,
}


@pytest.mark.parametrize("condition", sorted(CONDITIONS))
def test_a_model_asking_to_see_the_screen_captures_nothing_and_sends_nothing(tmp_path, sealed, monkeypatch,
                                                                              condition):
    CONDITIONS[condition](monkeypatch)
    after = _expand(tmp_path, _Generator("ui_state"))
    assert sealed.captures == [] and sealed.sends == []
    assert getattr(after, "_visual_context_b64", None) is None
    assert "Visual Analysis" not in (getattr(after, "strategic_memory_prompt", "") or "")


@pytest.mark.parametrize("visual", VISUAL_TYPES)
def test_no_kind_of_visual_request_reaches_the_screen(tmp_path, sealed, visual):
    _expand(tmp_path, _Generator(visual))
    assert sealed.captures == [] and sealed.sends == []


def test_the_expansion_prompt_never_offers_the_users_screen(tmp_path, sealed):
    generator = _Generator("terminal_output")
    _expand(tmp_path, generator)
    assert generator.prompts, "the expansion model was never asked"
    for prompt in generator.prompts:
        assert "visual_analysis" not in prompt and "screen" not in prompt.lower()


# ------------------------------------------------------------------ GENERATE: pictures only through the gated serializer
def _claude_client(sent: List[dict]) -> Any:
    reply = json.dumps({"schema_version": "2b.1", "candidates": [{
        "candidate_id": "c1", "file_path": "x.py", "full_content": "def f():\n    return 1\n",
        "rationale": "r"}]})

    async def create(**kwargs: Any) -> Any:
        sent.append(kwargs)
        usage = types.SimpleNamespace(input_tokens=10, output_tokens=10, cache_read_input_tokens=0,
                                      cache_creation_input_tokens=0)
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=reply)], usage=usage,
                                     model="m", stop_reason="end_turn", stop_sequence=None)
    return types.SimpleNamespace(messages=types.SimpleNamespace(create=create))


def _images_in(sent: List[dict]) -> List[Any]:
    found = []
    for call in sent:
        for message in call.get("messages") or ():
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                found += [block for block in content if isinstance(block, dict) and block.get("type") == "image"]
    return found


@pytest.mark.parametrize("kill_switch", ["false", "true"])
def test_a_screenshot_left_on_an_op_never_reaches_claude(tmp_path, monkeypatch, kill_switch):
    from backend.core.ouroboros.governance.providers import ClaudeProvider
    monkeypatch.setenv("JARVIS_GENERATE_ATTACHMENTS_ENABLED", kill_switch)
    ctx = dataclasses.replace(OperationContext.create(target_files=("x.py",), description="d", op_id="op-shot"),
                              provider_route="ide", task_complexity="trivial")
    object.__setattr__(ctx, "_visual_context_b64", "/9j/USERSCREEN")
    provider = ClaudeProvider(api_key="test-key-not-real", repo_root=tmp_path)
    sent: List[dict] = []
    provider._client = _claude_client(sent)
    asyncio.run(provider.generate(ctx, datetime.now(tz=timezone.utc) + timedelta(seconds=60)))
    assert sent, "the stand-in client was never asked"
    assert _images_in(sent) == []
