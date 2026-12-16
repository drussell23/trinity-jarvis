"""No picture leaves for a model except through a checked exit: the static half (gap G2).

``tests/core/test_image_egress.py`` proves each exit refuses an unapproved
picture. This file proves there is no other way out, by reading the source:

* an Anthropic request is billed only inside ``anthropic_seam.held``, which
  only ``paid_call`` enters, and ``paid_call`` checks every picture first
  (no other module may build an Anthropic client: ``test_anthropic_seam``);
* nothing names the Anthropic endpoint to send to it by hand;
* each J-Prime post that can carry a picture runs inside ``image_egress.sending``;
* only the screen gate issues screen approvals and only O+V's attachment
  boundary issues operator ones;
* every module that builds a picture part is listed with the exit it takes,
  so a new one must be looked at before it lands.
"""
from __future__ import annotations

import ast
import functools
import subprocess
from pathlib import Path
from typing import Dict, Iterator, Set, Tuple

REPO = Path(__file__).resolve().parents[2]
KINDS = {"image", "image_url", "input_image"}

# Every module that builds a picture part, by how its pictures leave:
#   paid_call     -- through voice_brain_lane.paid_call (every picture checked there)
#   jprime        -- through the J-Prime client or the Mind's vision client (checked there)
#   seam_refused  -- through an Anthropic client outside a held paid call: refused by
#                    anthropic_seam gate C before it is sent (kept refused, not migrated)
#   not_a_send    -- reads a picture from a reply, or hands blocks to a caller's transport
#   the_check     -- the exits' check itself (it names the forms it looks for)
BUILDERS: Dict[str, str] = {
    "backend/agi_os/jarvis_integration.py": "seam_refused",
    "backend/api/unified_command_processor.py": "paid_call",
    "backend/autonomy/langchain_tools.py": "not_a_send",
    "backend/chatbots/claude_vision_chatbot.py": "seam_refused",
    "backend/context_intelligence/handlers/predictive_query_handler.py": "seam_refused",
    "backend/context_intelligence/managers/ocr_strategy_manager.py": "seam_refused",
    "backend/core/claude_lane_transport.py": "paid_call",
    "backend/core/image_egress.py": "the_check",
    "backend/core/mind_client.py": "seam_refused",
    "backend/core/ouroboros/governance/providers.py": "paid_call",
    "backend/core/prime_client.py": "jprime",
    "backend/intelligence/computer_use_refinements.py": "not_a_send",
    "backend/neural_mesh/agents/native_app_control_agent.py": "paid_call",
    "backend/neural_mesh/agents/visual_browser_agent.py": "seam_refused",
    "backend/vision/claude_vision_analyzer_main.py": "seam_refused",
    "backend/vision/lean_loop.py": "paid_call",
    "backend/vision/local_vision_client.py": "jprime",
    "backend/vision/memory_efficient_vision_analyzer.py": "seam_refused",
    "backend/vision/omniparser_core.py": "seam_refused",
    "backend/vision/optimized_claude_vision.py": "seam_refused",
    "backend/vision/screen_capture_fallback.py": "seam_refused",
    "backend/vision/understand/lanes.py": "paid_call",
    "backend/voice_unlock/security/visual_context_integration.py": "seam_refused",
}

# Modules that name the Anthropic host, and why none of them sends to it by hand.
ENDPOINT_NAMED: Dict[str, str] = {
    "backend/core/anthropic_seam.py": "the seam itself",
    "backend/core/ouroboros/aegis/upstream_registry.py": "a base URL the SDK client is given",
    "backend/core/ouroboros/brain_orchestrator.py": "a provider record (host, port); nothing is posted",
    "backend/core/ouroboros/governance/providers.py": "a comment",
    "backend/core/ouroboros/governance/saga/trinity_integration_gate.py": "a host list the gate checks",
    "backend/core/resilience/unified_resilience_engine.py": "a failover endpoint only health-checked (GET)",
    "scripts/a1_deterministic_fixture.py": "a host list a fixture blocks",
}


@functools.lru_cache(maxsize=1)
def _texts() -> Tuple[Tuple[str, str], ...]:
    """Every tracked production module's text (read once, when a test first asks)."""
    listed = subprocess.run(["git", "ls-files", "backend/*.py", "scripts/*.py", "unified_supervisor.py"],
                            cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
    found = []
    for path in listed:
        if "/tests/" not in path:
            try:
                found.append((path, (REPO / path).read_text(encoding="utf-8")))
            except (UnicodeDecodeError, FileNotFoundError):
                continue
    return tuple(found)


@functools.lru_cache(maxsize=None)
def _tree(path: str) -> ast.AST:
    return ast.parse(dict(_texts())[path])


def _sources(*markers: str) -> Iterator[Tuple[str, ast.AST]]:
    """The modules whose text holds any of *markers*, parsed (the rest cannot match)."""
    for path, text in _texts():
        if any(marker in text for marker in markers):
            try:
                yield path, _tree(path)
            except SyntaxError:
                continue


def _builds_a_picture(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and key.value == "type"
                        and isinstance(value, ast.Constant) and value.value in KINDS):
                    return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "data:image/" in node.value:
            return True
    return False


def _calls(tree: ast.AST, name: str) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if called == name:
                return True
    return False


def _function(path: str, name: str) -> ast.AST:
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"{path} has no {name}")


def test_every_module_that_builds_a_picture_is_listed_with_its_exit():
    found = {path for path, tree in _sources("'image", '"image', "data:image/") if _builds_a_picture(tree)}
    assert found - set(BUILDERS) == set(), "a new picture builder: list it with the exit its pictures take"
    assert set(BUILDERS) - found == set(), "no longer builds a picture: take it off the list"


def test_only_the_paid_seam_holds_a_paid_call_and_it_checks_pictures_first():
    holders = {path for path, tree in _sources(".held(")
               if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "held"
                      and isinstance(n.func.value, ast.Name) and n.func.value.id == "anthropic_seam"
                      for n in ast.walk(tree))}
    assert holders == {"backend/core/voice_brain_lane.py"}
    assert _calls(_function("backend/core/voice_brain_lane.py", "paid_call"), "_pictures_checked")
    checked = _function("backend/core/voice_brain_lane.py", "_pictures_checked")
    assert _calls(checked, "held") and _calls(checked, "sending")


def test_nobody_sends_to_the_anthropic_endpoint_by_hand():
    named = {path for path, text in _texts() if "api.anthropic.com" in text}
    assert named == set(ENDPOINT_NAMED)


def test_each_j_prime_post_that_can_carry_a_picture_is_checked():
    for path, name, check in (("backend/vision/local_vision_client.py", "_post", "sending"),
                              ("backend/core/prime_client.py", "_post_inference", "_checked"),
                              ("backend/core/prime_client.py", "_do_execute_stream_request", "_checked"),
                              ("backend/core/prime_client.py", "_checked", "sending")):
        assert _calls(_function(path, name), check), f"{path}::{name} sends without the image check"


def test_only_the_gate_and_the_attachment_boundary_issue_approvals():
    def callers(name: str) -> Set[str]:
        return {path for path, tree in _sources(name) if path != "backend/core/image_egress.py" and _calls(tree, name)}
    assert callers("seal_screen") == {"backend/core/frame_gate.py"}
    assert callers("seal_operator") == {"backend/core/ouroboros/governance/providers.py"}
