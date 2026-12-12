"""RouteGateContract -- one declaration of the tools each route's loop may run,
withholds until it has explored, and credits at the Iron Gate.

The rule that rules out the Slice 45 deadlock class (a gate demanding a tool
the loop does not offer) is checked on the shipped policy for every route:

    required_evidence_tools  is inside  allowed_tools - masked_tools

and every adversarial contract below is refused by name, failing closed.
"""
from __future__ import annotations

import copy
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import route_gate_contract as rgc
from backend.core.ouroboros.governance.tool_executor import (
    GoverningToolPolicy,
    PolicyContext,
    PolicyDecision,
    PolicyResult,
    ToolCall,
    ToolLoopCoordinator,
    ToolResult,
)

# ---------------------------------------------------------------------------
# What main ran before this change, captured from main 874a4a4492
# (~/.jarvis/tools/scratch/routegate_main_baseline.json): the tool registry,
# the tools the loop's prompt withheld below the floor (the Write-tools block),
# the Iron Gate's credited set (generate_runner._EXPLORATION_TOOLS) and the
# convergence/masking count set (tool_executor._READONLY_EXPLORATION_TOOLS).
# No route narrowed any of them, and no route ran a restricted loop.
# ---------------------------------------------------------------------------
MAIN_REGISTRY = frozenset({
    "ask_human", "bash", "code_explore", "delegate_to_agent", "delete_file",
    "dispatch_subagent", "edit_file", "get_callers", "git_blame", "git_diff",
    "git_log", "glob_files", "hypothesize", "list_dir", "list_symbols", "monitor",
    "read_file", "run_tests", "search_code", "task_complete", "task_create",
    "task_update", "type_check", "web_browse", "web_cite", "web_fetch",
    "web_follow", "web_search", "write_file",
})
MAIN_MASKED = frozenset({"edit_file", "write_file", "delete_file"})
MAIN_EVIDENCE = frozenset({
    "read_file", "search_code", "get_callers", "list_symbols", "glob_files", "list_dir",
})
MAIN_NAVIGATION = frozenset({
    "read_file", "search_code", "get_callers", "glob_files", "list_dir",
    "list_symbols", "git_log", "git_diff", "git_blame",
})
ROUTER_ROUTES = frozenset({
    "immediate", "standard", "complex", "background", "speculative",
    "informational", "wiring_validation",
})


@pytest.fixture(autouse=True)
def _fresh():
    rgc.reset_for_tests()
    yield
    rgc.reset_for_tests()


def _shipped() -> Dict[str, Any]:
    return copy.deepcopy(policy_file.section(rgc.POLICY_SECTION))


def _serve(monkeypatch, section: Any) -> None:
    """Serve *section* as the policy file's route_gate_contract."""
    real = policy_file.section

    def fake(name: str) -> Dict[str, Any]:
        if name == rgc.POLICY_SECTION:
            return section
        return real(name)

    monkeypatch.setattr(policy_file, "section", fake)


def _refused(monkeypatch, section: Any, needle: str) -> None:
    _serve(monkeypatch, section)
    with pytest.raises(rgc.RouteGateContractError) as err:
        rgc.gates_for("standard")
    assert needle in str(err.value)
    assert str(err.value).startswith("route_gate_contract_refused:")


# ===========================================================================
# A. The shipped contract: the static invariant
# ===========================================================================


def test_every_route_requires_only_tools_it_offers_unmasked():
    shipped = rgc.contract()
    for name, gates in shipped.routes.items():
        usable = gates.allowed_tools - gates.masked_tools
        assert gates.required_evidence_tools, name
        assert gates.required_evidence_tools <= usable, name


def test_every_tool_named_is_in_the_tool_registry():
    shipped = rgc.contract()
    registry = rgc.tool_registry()
    assert shipped.navigation_tools <= registry
    for gates in shipped.routes.values():
        for tools in (gates.allowed_tools, gates.masked_tools,
                      gates.required_evidence_tools, gates.background_tools):
            assert tools <= registry, gates.route


def test_every_route_the_router_can_produce_has_a_contract():
    from backend.core.ouroboros.governance.urgency_router import ProviderRoute
    routes = set(rgc.contract().routes)
    assert {r.value for r in ProviderRoute} <= routes
    assert rgc.UNROUTED in routes


def test_every_evidence_tool_earns_exploration_ledger_credit():
    """The ledger path of the Iron Gate scores by its own category table; a
    contract evidence tool it would score as nothing would pass the counter
    and fail the ledger."""
    from backend.core.ouroboros.governance.exploration_engine import _TOOL_CATEGORY
    for gates in rgc.contract().routes.values():
        assert gates.required_evidence_tools <= set(_TOOL_CATEGORY), gates.route


# ===========================================================================
# B. Behaviour pinned to main: the same sets on every route that runs today
# ===========================================================================


@pytest.mark.parametrize("route", sorted(ROUTER_ROUTES | {"", rgc.UNROUTED}))
def test_effective_sets_per_route_are_mains(route):
    gates = rgc.gates_for(route)
    assert gates.allowed_tools == MAIN_REGISTRY
    assert gates.masked_tools == MAIN_MASKED
    assert gates.required_evidence_tools == MAIN_EVIDENCE
    assert gates.navigation_tools == MAIN_NAVIGATION
    assert gates.background_tools == frozenset()


@pytest.mark.parametrize("route", ["immediate", "standard", "complex", "informational", ""])
def test_masking_withholds_exactly_the_write_block_on_the_real_prompt(route):
    from backend.core.ouroboros.governance import tool_masking as tm
    from backend.core.ouroboros.governance.providers import _build_tool_section
    sec = _build_tool_section(provider_route=route)
    i = sec.index("**Write tools")
    j = sec.index("\n\n", i)
    out = tm.masked_prompt(sec, explore_count=0, floor=2,
                           withheld=rgc.gates_for(route).masked_tools)
    assert out == sec[:i] + sec[j + 2:]


# ===========================================================================
# C. Adversarial contracts: each refused by name, failing closed
# ===========================================================================


def test_a_contract_requiring_a_masked_tool_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["standard"] = dict(s["routes"]["standard"])
    s["routes"]["standard"]["masked_tools"] = ["edit_file", "write_file", "delete_file", "read_file"]
    _refused(monkeypatch, s, "routes.standard requires ['read_file'] as evidence but does not offer them")


def test_a_contract_requiring_a_tool_it_does_not_allow_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["background"] = dict(s["routes"]["background"])
    s["routes"]["background"]["allowed_tools"] = ["web_search", "web_fetch", "web_cite"]
    s["routes"]["background"]["masked_tools"] = []
    _refused(monkeypatch, s, "routes.background requires")


def test_an_unknown_route_in_the_contract_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["turbo"] = copy.deepcopy(s["routes"]["standard"])
    _refused(monkeypatch, s, "unknown routes ['turbo']")


def test_asking_for_an_unknown_route_is_refused():
    with pytest.raises(rgc.RouteGateContractError) as err:
        rgc.gates_for("turbo")
    assert "no contract for route 'turbo'" in str(err.value)


def test_an_unknown_tool_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["standard"] = dict(s["routes"]["standard"])
    s["routes"]["standard"]["allowed_tools"] = list(s["routes"]["standard"]["allowed_tools"]) + ["rm_rf"]
    _refused(monkeypatch, s, "['rm_rf'] -- not in the tool registry")


@pytest.mark.parametrize("section", [{}, None])
def test_an_empty_or_missing_contract_is_refused(monkeypatch, section):
    _refused(monkeypatch, section, "route_gate_contract is missing")


def test_an_empty_evidence_set_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["standard"] = dict(s["routes"]["standard"])
    s["routes"]["standard"]["required_evidence_tools"] = []
    _refused(monkeypatch, s, "required_evidence_tools is empty")


@pytest.mark.parametrize("bad, needle", [
    ("allowed_tools: read_file", "route_gate_contract is missing or is not a mapping"),
    (["navigation_tools"], "route_gate_contract is missing or is not a mapping"),
    ({"navigation_tools": "read_file", "routes": {}}, "navigation_tools is not a list"),
    ({"navigation_tools": [1, 2], "routes": {}}, "not a tool name"),
    ({"navigation_tools": ["read_file", "read_file"], "routes": {}}, "names a tool twice"),
    ({"navigation_tools": ["read_file"], "routes": []}, "routes is missing or is not a mapping"),
    ({"navigation_tools": ["read_file"], "routes": {"x": 1}, "extra": 1}, "unknown keys ['extra']"),
])
def test_a_malformed_section_is_refused(monkeypatch, bad, needle):
    _refused(monkeypatch, bad, needle)


def test_a_route_entry_with_a_missing_or_unknown_key_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["standard"] = dict(s["routes"]["standard"])
    del s["routes"]["standard"]["masked_tools"]
    s["routes"]["standard"]["sneaky"] = []
    _refused(monkeypatch, s, "unknown ['sneaky'], missing ['masked_tools']")


def test_a_route_entry_with_only_an_unknown_key_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["standard"] = dict(s["routes"]["standard"], sneaky=[])
    _refused(monkeypatch, s, "unknown ['sneaky'], missing []")


def test_a_route_entry_with_only_a_missing_key_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["standard"] = dict(s["routes"]["standard"])
    del s["routes"]["standard"]["background_tools"]
    _refused(monkeypatch, s, "unknown [], missing ['background_tools']")


def test_malformed_yaml_text_is_refused_by_the_loader(monkeypatch):
    text = "route_gate_contract:\n  navigation_tools: [read_file\n  routes: {}\n"
    with pytest.raises(Exception):
        policy_file.parse_strict(text)

    def unreadable(name: str) -> Dict[str, Any]:
        raise ValueError("while parsing a flow sequence")

    monkeypatch.setattr(policy_file, "section", unreadable)
    with pytest.raises(rgc.RouteGateContractError) as err:
        rgc.gates_for("standard")
    assert "the policy file cannot be read" in str(err.value)


@pytest.mark.parametrize("left_out", sorted(ROUTER_ROUTES | {rgc.UNROUTED}))
def test_a_route_the_router_can_produce_but_the_contract_omits_is_refused(monkeypatch, left_out):
    s = _shipped()
    del s["routes"][left_out]
    _refused(monkeypatch, s, f"has no contract for ['{left_out}']")


def test_evidence_outside_navigation_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["standard"] = dict(s["routes"]["standard"])
    s["routes"]["standard"]["required_evidence_tools"] = ["read_file", "type_check"]
    _refused(monkeypatch, s, "not inside navigation_tools")


def test_masking_a_navigation_tool_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["standard"] = dict(s["routes"]["standard"])
    s["routes"]["standard"]["masked_tools"] = ["edit_file", "git_log"]
    _refused(monkeypatch, s, "masks a navigation tool")


def test_masking_a_tool_not_allowed_is_refused(monkeypatch):
    s = _shipped()
    s["routes"]["standard"] = dict(s["routes"]["standard"])
    s["routes"]["standard"]["allowed_tools"] = [t for t in s["routes"]["standard"]["allowed_tools"]
                                                if t != "delete_file"]
    _refused(monkeypatch, s, "masks a tool it does not allow")


def test_a_refusal_is_said_once(monkeypatch, caplog):
    import logging
    caplog.set_level(logging.WARNING, logger=rgc.__name__)
    _serve(monkeypatch, {})
    for _ in range(3):
        with pytest.raises(rgc.RouteGateContractError):
            rgc.gates_for("standard")
    assert sum("RouteGateContract" in r.getMessage() for r in caplog.records) == 1


# ===========================================================================
# D. background_tools: expressible, and kept safe by the same rules
# ===========================================================================

_WEB = ["web_search", "web_fetch", "web_cite"]


def _with_background(tools: List[str], route: str = "background") -> Dict[str, Any]:
    s = _shipped()
    s["routes"][route] = dict(s["routes"][route])
    s["routes"][route]["background_tools"] = tools
    return s


def test_the_unlock_diff_holds(monkeypatch):
    """The policy diff that puts the web tools back on BACKGROUND/SPECULATIVE
    once PR R merges: a read-only loop that keeps the evidence tools."""
    unlock = sorted(MAIN_EVIDENCE) + _WEB
    s = _with_background(unlock)
    s["routes"]["speculative"] = dict(s["routes"]["speculative"])
    s["routes"]["speculative"]["background_tools"] = unlock
    _serve(monkeypatch, s)
    for route in ("background", "speculative"):
        assert rgc.gates_for(route).background_tools == frozenset(unlock)
    assert rgc.gates_for("standard").background_tools == frozenset()


def test_a_web_only_background_loop_is_refused(monkeypatch):
    """The Slice 45 class this contract exists to refuse: web tools with no
    way to earn the Iron Gate's evidence."""
    _refused(monkeypatch, _with_background(_WEB), "leaves out required evidence")


def test_a_mutation_tool_in_background_tools_is_refused(monkeypatch):
    _refused(monkeypatch, _with_background(sorted(MAIN_EVIDENCE) + ["bash"]), "mutation tool ['bash']")


def test_a_masked_tool_in_background_tools_is_refused(monkeypatch):
    _refused(monkeypatch, _with_background(sorted(MAIN_EVIDENCE) + ["edit_file"]), "mutation tool")


def test_background_tools_on_a_route_that_never_skips_is_refused(monkeypatch):
    _refused(monkeypatch, _with_background(sorted(MAIN_EVIDENCE), route="standard"),
             "never skips the Venom loop")


def test_a_masked_read_only_tool_in_background_tools_is_refused(monkeypatch):
    """Masked means withheld until the op has explored: a restricted loop
    may not offer it from the first round."""
    s = _with_background(sorted(MAIN_EVIDENCE) + _WEB)
    s["routes"]["background"]["masked_tools"] = ["edit_file", "write_file", "delete_file", "web_cite"]
    _refused(monkeypatch, s, "does not allow unmasked")


def test_background_tools_outside_allowed_is_refused(monkeypatch):
    s = _with_background(sorted(MAIN_EVIDENCE) + _WEB)
    s["routes"]["background"]["allowed_tools"] = [t for t in s["routes"]["background"]["allowed_tools"]
                                                  if t != "web_cite"]
    _refused(monkeypatch, s, "does not allow unmasked")


# ===========================================================================
# E. The consumers read the contract
# ===========================================================================


def _policy(tmp_path: Path) -> GoverningToolPolicy:
    return GoverningToolPolicy(repo_roots={"jarvis": tmp_path})


def _pctx(tmp_path: Path, allowed: Any) -> PolicyContext:
    return PolicyContext(repo="jarvis", repo_root=tmp_path, op_id="op", call_id="op:r0:x",
                         round_index=0, allowed_tools=allowed)


def test_policy_denies_a_registry_tool_the_route_does_not_allow(tmp_path):
    res = _policy(tmp_path).evaluate(ToolCall(name="list_dir", arguments={"path": "."}),
                                     _pctx(tmp_path, frozenset({"read_file"})))
    assert res.decision is PolicyDecision.DENY
    assert res.reason_code == "tool.denied.route_contract"


def test_policy_lets_an_allowed_tool_through_the_route_rule(tmp_path):
    res = _policy(tmp_path).evaluate(ToolCall(name="list_dir", arguments={"path": "."}),
                                     _pctx(tmp_path, frozenset({"list_dir"})))
    assert res.reason_code != "tool.denied.route_contract"


def test_policy_route_rule_leaves_mcp_and_unrouted_checks_alone(tmp_path):
    mcp = _policy(tmp_path).evaluate(ToolCall(name="mcp_x_y", arguments={}),
                                     _pctx(tmp_path, frozenset({"read_file"})))
    assert mcp.decision is PolicyDecision.ALLOW
    none = _policy(tmp_path).evaluate(ToolCall(name="list_dir", arguments={"path": "."}),
                                      _pctx(tmp_path, None))
    assert none.reason_code != "tool.denied.route_contract"


class _CapturingPolicy:
    def __init__(self, tmp_path: Path) -> None:
        self.seen: List[Any] = []
        self._root = tmp_path

    def evaluate(self, call: Any, ctx: Any) -> PolicyResult:
        self.seen.append(ctx.allowed_tools)
        return PolicyResult(decision=PolicyDecision.ALLOW, reason_code="ok")

    def repo_root_for(self, repo: str) -> Path:
        return self._root


class _Backend:
    async def execute_async(self, call: Any, ctx: Any, deadline: Any) -> ToolResult:
        return ToolResult(tool_call=call, output="x = 1\n")


def _loop(policy: Any) -> ToolLoopCoordinator:
    return ToolLoopCoordinator(backend=_Backend(), policy=policy,  # type: ignore[arg-type]
                               max_rounds=3, tool_timeout_s=5.0)


_LOOP_PROMPT = (
    "**Run:**\n- `bash(cmd)` — a shell.\n\n"
    "**Write tools:**\n- `edit_file(p)` — edit.\n\n"
    "tail\n"
)


async def _run(coord: ToolLoopCoordinator, route: str, prompts: List[str]) -> None:
    async def gen(prompt: str) -> str:
        prompts.append(prompt)
        return "CALL" if len(prompts) == 1 else "DONE"

    def parse(raw: str) -> Any:
        return [ToolCall(name="read_file", arguments={"path": "a.py"})] if raw == "CALL" else None

    try:
        await coord.run(_LOOP_PROMPT, gen, parse, repo="jarvis", op_id="op-route",
                        deadline=time.monotonic() + 120, provider_route=route)
    except rgc.RouteGateContractError:
        raise
    except RuntimeError:
        pass


@pytest.mark.asyncio
async def test_the_loop_refuses_to_run_on_a_refused_contract(monkeypatch, tmp_path):
    _serve(monkeypatch, {})
    prompts: List[str] = []
    with pytest.raises(rgc.RouteGateContractError) as err:
        await _run(_loop(_CapturingPolicy(tmp_path)), "standard", prompts)
    assert prompts == []                              # no round ran
    assert getattr(err.value, "tool_execution_records", None) == ()


@pytest.mark.asyncio
async def test_the_loop_refuses_an_unknown_route(tmp_path):
    prompts: List[str] = []
    with pytest.raises(rgc.RouteGateContractError):
        await _run(_loop(_CapturingPolicy(tmp_path)), "turbo", prompts)
    assert prompts == []


@pytest.mark.asyncio
async def test_the_loop_hands_the_routes_allowed_tools_to_policy(tmp_path):
    policy = _CapturingPolicy(tmp_path)
    await _run(_loop(policy), "standard", [])
    assert policy.seen and all(s == MAIN_REGISTRY for s in policy.seen)


@pytest.mark.asyncio
async def test_the_loop_masks_the_routes_masked_tools(monkeypatch, tmp_path):
    s = _shipped()
    s["routes"]["complex"] = dict(s["routes"]["complex"])
    s["routes"]["complex"]["masked_tools"] = ["bash"]
    _serve(monkeypatch, s)
    prompts: List[str] = []
    await _run(_loop(_CapturingPolicy(tmp_path)), "complex", prompts)
    assert "bash(" not in prompts[0] and "edit_file(" in prompts[0]
    std: List[str] = []
    await _run(_loop(_CapturingPolicy(tmp_path)), "standard", std)
    assert "bash(" in std[0] and "edit_file(" not in std[0]


def test_validate_records_the_routes_evidence_tools(monkeypatch):
    from types import SimpleNamespace
    from backend.core.ouroboros.governance.phase_runners.validate_runner import (
        _exploration_first_record,
    )
    monkeypatch.delenv("JARVIS_MIN_EXPLORATION_CALLS", raising=False)
    ctx = SimpleNamespace(provider_route="standard", op_id="op-validate")
    recs = tuple(SimpleNamespace(tool_name=n) for n in ("list_symbols", "glob_files", "bash"))
    assert _exploration_first_record(ctx, SimpleNamespace(tool_execution_records=recs)) == (True, 2)
    assert _exploration_first_record(ctx, SimpleNamespace(tool_execution_records=())) == (True, 0)
    _serve(monkeypatch, {})
    assert _exploration_first_record(ctx, SimpleNamespace(tool_execution_records=recs)) == (False, 0)


def test_an_empty_route_reads_unrouted_by_name(monkeypatch):
    s = _shipped()
    s["routes"][rgc.UNROUTED] = dict(s["routes"][rgc.UNROUTED])
    s["routes"][rgc.UNROUTED]["masked_tools"] = ["bash"]
    _serve(monkeypatch, s)
    assert rgc.gates_for("").masked_tools == frozenset({"bash"})
    assert rgc.gates_for(None).route == rgc.UNROUTED
    assert rgc.gates_for("standard").masked_tools == MAIN_MASKED


def test_a_route_name_is_read_case_and_space_blind():
    assert rgc.gates_for(" STANDARD ").route == "standard"


def test_background_tools_on_wiring_validation_is_refused(monkeypatch):
    """wiring_validation skips the loop for what the op IS, not to save money:
    a restricted loop has no place there."""
    _refused(monkeypatch, _with_background(sorted(MAIN_EVIDENCE), route="wiring_validation"),
             "never skips the Venom loop")


@pytest.mark.parametrize("path", [
    "backend/core/ouroboros/governance/providers.py",
    "backend/core/ouroboros/governance/doubleword_provider.py",
])
def test_every_provider_seat_hands_its_route_to_the_tool_loop(path):
    """Wiring pin (Slice 45 lesson): a seat that runs the loop without its
    route would judge every op by ``unrouted``."""
    import ast
    tree = ast.parse((Path(__file__).resolve().parents[2] / path).read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "run"
             and isinstance(n.func.value, ast.Attribute) and n.func.value.attr == "_tool_loop"]
    assert calls, path
    for call in calls:
        assert "provider_route" in {k.arg for k in call.keywords}, (path, call.lineno)


@pytest.mark.parametrize("path", [
    "backend/core/ouroboros/governance/phase_runners/generate_runner.py",
    "backend/core/ouroboros/governance/orchestrator.py",
])
def test_both_iron_gate_copies_read_the_routes_evidence(path):
    """The inline orchestrator copy runs when the phase dispatcher is off;
    neither copy may keep a tool list of its own."""
    src = (Path(__file__).resolve().parents[2] / path).read_text()
    assert 'gates_for(getattr(ctx, "provider_route", "")).required_evidence_tools' in src
    assert "_EXPLORATION_TOOLS = frozenset" not in src


def test_validate_records_by_the_ops_own_route(monkeypatch):
    from types import SimpleNamespace
    from backend.core.ouroboros.governance.phase_runners.validate_runner import (
        _exploration_first_record,
    )
    monkeypatch.delenv("JARVIS_MIN_EXPLORATION_CALLS", raising=False)
    s = _shipped()
    s["routes"]["complex"] = dict(s["routes"]["complex"], required_evidence_tools=["git_log"])
    _serve(monkeypatch, s)
    recs = SimpleNamespace(tool_execution_records=tuple(
        SimpleNamespace(tool_name="git_log") for _ in range(2)))
    assert _exploration_first_record(SimpleNamespace(provider_route="complex", op_id="o"), recs) == (True, 2)
    assert _exploration_first_record(SimpleNamespace(provider_route="standard", op_id="o"), recs) == (False, 0)
