"""One owner per command, whichever surface it was typed on (Item 5, audit 2026-12-01).

Seven verbs lived in both the harness's table (the attached cockpit) and the
REPL's (the organism's own terminal), answered differently depending on where
they were typed: ``/risk`` was a silent no-op from a cockpit, ``/budget`` at the
terminal changed the shown ceiling but not the enforced one, ``/plan approve``
was unreachable from a cockpit and ``/plan on`` from the terminal, and
``/memory topics`` existed only at the terminal.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

from backend.core.ouroboros.battle_test import command_plane as cp
from backend.core.ouroboros.battle_test import harness as harness_mod
from backend.core.ouroboros.battle_test.attach_session import session_scope
from backend.core.ouroboros.battle_test.harness import BattleTestHarness
from backend.core.ouroboros.battle_test.serpent_flow import SerpentREPL

SEVEN = {"/budget", "/forget", "/goal", "/memory", "/plan", "/remember", "/risk"}
#: What the harness owns: the seven, and /cancel (one owner across both lanes).
OWNED = SEVEN | {"/cancel"}


@pytest.fixture(autouse=True)
def clean():
    cp.reset_for_tests()
    yield
    cp.reset_for_tests()


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ the registry
def test_a_verb_has_one_owner_and_a_second_is_refused_naming_both():
    plane = cp.CommandRegistry()
    plane.register("/risk", lambda env: None, owner="harness")
    with pytest.raises(cp.DuplicateCommandOwnerError, match="/risk is owned by harness; repl may not"):
        plane.register("/RISK", lambda env: None, owner="repl")
    with pytest.raises(cp.DuplicateCommandOwnerError):
        plane.register("/risk", lambda env: None, owner="harness")          # the same owner twice is two answers too
    assert plane.owner_of("/risk") == "harness" and plane.owner_of("/nope") is None
    assert plane.verbs() == frozenset({"/risk"})


@pytest.mark.parametrize("verb", ["risk", "/", "/risk tier", "", None])
def test_only_a_verb_can_be_owned(verb):
    with pytest.raises(ValueError):
        cp.CommandRegistry().register(verb, lambda env: None, owner="x")


def test_an_owner_must_be_callable():
    with pytest.raises(TypeError):
        cp.CommandRegistry().register("/risk", "not callable", owner="x")   # type: ignore[arg-type]


def test_an_envelope_says_its_verb_and_arguments():
    env = cp.CommandEnvelope("  /Risk   notify_apply  ", cp.ATTACHED, "s-1")
    assert env.verb == "/risk" and env.args == "notify_apply" and env.session == "s-1"
    assert cp.CommandEnvelope("/risk").args == "" and cp.CommandEnvelope("/risk").origin == cp.LOCAL


def test_dispatch_runs_the_owner_sync_or_async_and_says_whose_it_is_not():
    plane = cp.CommandRegistry()
    seen: List[Any] = []

    async def later(env):
        seen.append(("async", env.args))
    plane.register("/risk", lambda env: seen.append(("sync", env.args)), owner="h")
    plane.register("/goal", later, owner="h")
    assert run(plane.dispatch(cp.CommandEnvelope("/risk high"))) == cp.CommandResult(handled=True)
    assert run(plane.dispatch(cp.CommandEnvelope("/goal add x"))).handled
    assert seen == [("sync", "high"), ("async", "add x")]
    assert run(plane.dispatch(cp.CommandEnvelope("/unknown"))) is cp.NOT_MINE
    assert run(plane.dispatch(cp.CommandEnvelope("risk high"))) is cp.NOT_MINE   # plain text is never a command


def test_a_failing_owner_is_reported_not_raised_and_a_cancellation_is_not_swallowed():
    plane = cp.CommandRegistry()

    def broken(env):
        raise RuntimeError("store gone")

    async def cancelled(env):
        raise asyncio.CancelledError()
    plane.register("/memory", broken, owner="h")
    plane.register("/goal", cancelled, owner="h")
    result = run(plane.dispatch(cp.CommandEnvelope("/memory")))
    assert result == cp.CommandResult(handled=True, ok=False, error="RuntimeError: store gone")
    with pytest.raises(asyncio.CancelledError):
        run(plane.dispatch(cp.CommandEnvelope("/goal")))


def test_the_organism_installs_one_registry_for_every_entrance():
    assert cp.active() is None
    plane = cp.CommandRegistry()
    cp.install(plane)
    assert cp.active() is plane


# ------------------------------------------------------------------ no entrance answers an owned verb itself
def _literals_compared(path: str, function: str) -> set:
    """Every "/verb" string an entrance's own chain compares a line against."""
    tree = ast.parse(Path(path).read_text())
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function:
            for inner in ast.walk(node):
                if isinstance(inner, ast.Constant) and isinstance(inner.value, str) and inner.value.startswith("/"):
                    found.add(inner.value.split()[0].lower())
    return found


def _registered_by_the_harness() -> set:
    tree = ast.parse(Path(inspect.getsourcefile(harness_mod)).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_command_plane":
            return {c.value for c in ast.walk(node) if isinstance(c, ast.Constant)
                    and isinstance(c.value, str) and c.value.startswith("/")}
    return set()


def test_the_harness_owns_the_seven_verbs_that_had_two_answers_and_cancel():
    assert _registered_by_the_harness() == OWNED


def test_no_owned_verb_is_answered_by_name_in_the_terminal_either():
    """The REPL also answers a verb by method name (``_handle_<verb>``): an
    owned verb with such a method would be a second answer."""
    for verb in _registered_by_the_harness():
        assert not hasattr(SerpentREPL, f"_handle_{verb[1:]}"), verb


@pytest.mark.parametrize("path,function", [
    (inspect.getsourcefile(harness_mod), "_handle_repl_command"),
    (inspect.getsourcefile(SerpentREPL), "_dispatch_repl_command"),
])
def test_no_entrance_answers_an_owned_verb_in_its_own_chain(path, function):
    """The static half of the uniqueness lock: an owned verb matched again in
    either chain would be a second answer, shadowed today and drifting later."""
    assert not (_literals_compared(path, function) & _registered_by_the_harness())


def test_the_duplicate_handlers_are_gone_from_the_terminal():
    for gone in ("_handle_risk", "_handle_budget", "_handle_goal", "_handle_memory", "_handle_remember",
                 "_handle_forget", "_delegate_to_harness", "_VALID_RISK_TIERS"):
        assert not hasattr(SerpentREPL, gone), gone


# ------------------------------------------------------------------ both entrances reach the one owner
@pytest.fixture
def recorded():
    plane = cp.CommandRegistry()
    seen: List[cp.CommandEnvelope] = []
    plane.register("/risk", seen.append, owner="harness")
    return plane, seen


def bare_harness(plane=None) -> Any:
    h = BattleTestHarness.__new__(BattleTestHarness)
    h._printed = []                                                          # type: ignore[attr-defined]
    h._repl_print = h._printed.append                                        # type: ignore[method-assign]
    if plane is not None:
        h._plane = plane
    return h


def test_from_a_cockpit_the_owner_is_told_it_is_a_cockpit_and_which(recorded):
    plane, seen = recorded
    h = bare_harness(plane)
    with session_scope("s-7"):
        assert run(h._plane_dispatch("/risk notify_apply")) is True
    assert run(h._plane_dispatch("/risk")) is True
    assert [(e.origin, e.session, e.args) for e in seen] == [(cp.ATTACHED, "s-7", "notify_apply"),
                                                              (cp.LOCAL, None, "")]
    assert run(h._plane_dispatch("/status")) is False                        # not owned here: the chain goes on


def test_a_failing_owner_is_said_through_the_organisms_output_seam():
    plane = cp.CommandRegistry()
    plane.register("/memory", lambda env: (_ for _ in ()).throw(RuntimeError("[x] gone")), owner="harness")
    h = bare_harness(plane)
    assert run(h._plane_dispatch("/memory")) is True
    assert "RuntimeError: \\[x] gone" in h._printed[-1]


def repl() -> Any:
    r = SerpentREPL.__new__(SerpentREPL)
    r._printed = []
    r._flow = SimpleNamespace(console=SimpleNamespace(print=lambda text, **kw: r._printed.append(text)))
    return r


def test_the_terminal_asks_the_same_owner(recorded):
    plane, seen = recorded
    cp.install(plane)
    r = repl()
    assert run(r._dispatch_repl_command("/risk approval_required")) is True
    assert [(e.origin, e.args) for e in seen] == [(cp.LOCAL, "approval_required")]


def test_before_the_organism_made_its_registry_the_terminal_goes_on():
    assert run(repl()._plane_dispatch("/risk")) is False


def test_the_terminal_says_a_failing_owner_too():
    plane = cp.CommandRegistry()
    plane.register("/goal", lambda env: (_ for _ in ()).throw(ValueError("[b]no[/b]")), owner="harness")
    cp.install(plane)
    r = repl()
    assert run(r._plane_dispatch("/goal")) is True and "ValueError: \\[b]no\\[/b]" in r._printed[-1]


def test_the_harness_makes_its_registry_once_and_installs_it():
    h = bare_harness()
    plane = h._command_plane()
    assert plane is h._command_plane() and cp.active() is plane
    assert plane.verbs() == frozenset(OWNED) and {plane.owner_of(v) for v in OWNED} == {"harness"}
    with pytest.raises(cp.DuplicateCommandOwnerError):
        plane.register("/risk", lambda env: None, owner="repl")


def test_the_harness_builds_its_registry_before_the_terminal_takes_a_line():
    source = inspect.getsource(BattleTestHarness)
    made = source.index("self._command_plane()          # its one owner per verb")
    assert made < source.index("self._serpent_repl = SerpentREPL(", made)


def test_each_owner_is_wired_to_its_verb(monkeypatch):
    h = bare_harness()
    called: List[Any] = []
    for name in ("_repl_cmd_budget", "_repl_cmd_forget", "_repl_cmd_goal", "_repl_cmd_remember"):
        monkeypatch.setattr(h, name, lambda line, n=name: called.append((n, line)), raising=False)
    plane = h._command_plane()
    for line in ("/budget 2", "/forget m-1", "/goal add x", "/remember y"):
        run(plane.dispatch(cp.CommandEnvelope(line)))
    assert called == [("_repl_cmd_budget", "/budget 2"), ("_repl_cmd_forget", "/forget m-1"),
                      ("_repl_cmd_goal", "/goal add x"), ("_repl_cmd_remember", "/remember y")]


# ------------------------------------------------------------------ what each owner does
def test_risk_raises_the_floor_the_gate_applies_from_any_surface(monkeypatch):
    from backend.core.ouroboros.governance.risk_engine import RiskTier
    from backend.core.ouroboros.governance.risk_tier_floor import apply_operator_risk_override
    monkeypatch.delenv("JARVIS_RISK_CEILING", raising=False)
    h = bare_harness()
    h._command_plane()
    with session_scope("cockpit-1"):
        run(h._plane_dispatch("/risk approval_required"))
    assert os.environ["JARVIS_RISK_CEILING"] == "APPROVAL_REQUIRED"
    assert apply_operator_risk_override(RiskTier.SAFE_AUTO)[0] is RiskTier.APPROVAL_REQUIRED
    assert "APPROVAL_REQUIRED" in h._printed[-1]


def test_every_risk_tier_the_gate_knows_is_accepted_and_nothing_else(monkeypatch):
    from backend.core.ouroboros.governance.risk_engine import RiskTier
    h = bare_harness()
    for tier in RiskTier:
        monkeypatch.delenv("JARVIS_RISK_CEILING", raising=False)
        h._plane_risk(cp.CommandEnvelope(f"/risk {tier.name.lower()}"))
        assert os.environ["JARVIS_RISK_CEILING"] == tier.name
    h._plane_risk(cp.CommandEnvelope("/risk reckless"))
    assert os.environ["JARVIS_RISK_CEILING"] == list(RiskTier)[-1].name and "Unknown tier 'reckless'" in h._printed[-1]


def test_risk_alone_says_the_floor_and_the_tiers(monkeypatch):
    from backend.core.ouroboros.governance.risk_engine import RiskTier
    h = bare_harness()
    monkeypatch.delenv("JARVIS_RISK_CEILING", raising=False)
    h._plane_risk(cp.CommandEnvelope("/risk"))
    assert "not set" in h._printed[-1] and all(t.name.lower() in h._printed[-1] for t in RiskTier)
    monkeypatch.setenv("JARVIS_RISK_CEILING", "NOTIFY_APPLY")
    h._plane_risk(cp.CommandEnvelope("/risk"))
    assert "NOTIFY_APPLY" in h._printed[-1]


def test_budget_moves_the_enforced_the_shown_and_the_read_ceiling_together(monkeypatch):
    monkeypatch.setenv("OUROBOROS_BATTLE_COST_CAP", "0.50")
    h = bare_harness()
    h._config = SimpleNamespace(cost_cap_usd=0.5)
    h._cost_tracker = SimpleNamespace(_budget_usd=0.5, total_spent=0.1)
    h._serpent_flow = SimpleNamespace(_cost_cap=0.5)
    h._repl_cmd_budget("/budget 2.25")
    assert (h._config.cost_cap_usd, h._cost_tracker._budget_usd, h._serpent_flow._cost_cap) == (2.25, 2.25, 2.25)
    assert os.environ["OUROBOROS_BATTLE_COST_CAP"] == "2.25"
    del h._serpent_flow
    h._repl_cmd_budget("/budget 3")                                          # no terminal flow: the rest still moves
    assert h._cost_tracker._budget_usd == 3.0


@pytest.mark.parametrize("line,where", [
    ("/plan pending", "approval"), ("/plan approve op-1", "approval"), ("/plan help", "approval"),
    ("/plan HISTORY", "approval"), ("/plan", "review"), ("/plan on", "review"), ("/plan dry-run off", "review"),
    ("/plan status", "review"), ("/plan sideways", "review"),
])
def test_plan_is_one_grammar_routed_by_its_subcommand(monkeypatch, line, where):
    from backend.core.ouroboros.governance import plan_approval_repl
    h = bare_harness()
    went: List[Any] = []
    monkeypatch.setattr(h, "_repl_cmd_plan", lambda l: went.append(("review", l)), raising=False)
    monkeypatch.setattr(plan_approval_repl, "dispatch_plan_command",
                        lambda l: went.append(("approval", l)) or SimpleNamespace(text="approval says"))
    h._plane_plan(cp.CommandEnvelope(line))
    assert went == [(where, line)]
    assert (h._printed == ["approval says"]) is (where == "approval")


def test_the_plan_approval_subcommands_are_its_own_words():
    from backend.core.ouroboros.governance import plan_approval_repl
    assert plan_approval_repl.SUBCOMMANDS == frozenset(plan_approval_repl._HANDLERS) | {"help"}


def test_an_unknown_plan_subcommand_names_both_halves(monkeypatch):
    h = bare_harness()
    monkeypatch.setattr(h, "_render_plan_status_panel", lambda: None, raising=False)
    h._repl_cmd_plan("/plan sideways")
    assert "dry-run" in h._printed[-1] and "/plan help" in h._printed[-1]


def test_memory_topics_is_answered_everywhere_and_the_rest_is_the_preferences(monkeypatch):
    from backend.core.ouroboros.battle_test import memory_surface
    h = bare_harness()
    asked: List[str] = []
    monkeypatch.setattr(memory_surface, "compose_memory_lines", lambda term="": asked.append(term) or ["row 1", "row 2"])
    went: List[str] = []
    monkeypatch.setattr(h, "_repl_cmd_memory", went.append, raising=False)
    h._plane_memory(cp.CommandEnvelope("/memory topics  routing"))
    h._plane_memory(cp.CommandEnvelope("/memory TOPICS"))
    h._plane_memory(cp.CommandEnvelope("/memory list user"))
    assert asked == ["routing", ""] and h._printed == ["row 1", "row 2", "row 1", "row 2"]
    assert went == ["/memory list user"]


def test_the_harness_entrance_asks_the_owner_first_and_goes_on_for_the_rest(recorded, monkeypatch):
    plane, seen = recorded
    h = bare_harness(plane)
    went: List[str] = []
    monkeypatch.setattr(h, "_repl_cmd_cost", lambda: went.append("cost"), raising=False)
    run(h._handle_repl_command("/risk safe_auto"))
    run(h._handle_repl_command("/cost"))
    assert [e.args for e in seen] == ["safe_auto"] and went == ["cost"]


def test_the_terminal_goes_on_for_a_verb_the_registry_does_not_own(recorded):
    plane, _ = recorded
    cp.install(plane)
    assert run(repl()._plane_dispatch("/lessons")) is False


def test_before_the_registry_exists_nothing_is_logged_as_a_fault(caplog):
    import logging
    with caplog.at_level(logging.DEBUG):
        assert run(repl()._plane_dispatch("/risk")) is False
    assert not [r for r in caplog.records if "command plane unavailable" in r.getMessage()]
