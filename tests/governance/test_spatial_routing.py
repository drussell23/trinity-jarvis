"""Spatial questions stay read-only, and uncertain text never reaches the pipeline."""
from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import mcp_service
from backend.core.spatial import adapter as a
from backend.core.spatial import router as r

ROOT = Path(a.__file__).parents[3]


# --------------------------------------------------------------------------
# The boundary
# --------------------------------------------------------------------------


def _imports(path: Path) -> set:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {x.name for x in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


_PIPELINE = ("orchestrator", "governed_loop", "agent_runtime", "intake", "candidate_generator",
             "auto_committer", "change_engine", "gap_signal_bus", "facade")


@pytest.mark.parametrize("name", ["adapter.py", "router.py"])
def test_no_import_reaches_the_mutation_pipeline(name):
    imports = _imports(Path(a.__file__).parent / name)
    assert not [m for m in imports if any(p in m for p in _PIPELINE)]


@pytest.mark.parametrize("name", ["adapter.py", "router.py"])
def test_nothing_here_can_submit_work(name):
    tree = ast.parse((Path(a.__file__).parent / name).read_text())
    calls = {n.func.attr for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not calls & {"submit_goal", "submit", "emit", "dispatch"}


def test_the_seam_runs_before_any_goal_can_be_submitted():
    source = (ROOT / "backend/api/unified_command_processor.py").read_text()
    pipeline = source[source.index("async def _execute_command_pipeline"):]
    seam = pipeline.index("handle_spatial_command(command_text)")
    assert seam < pipeline.index("_rto.execute(")   # the one route that acts on a command
    assert seam < pipeline.index("get_event_bus_if_exists")


# --------------------------------------------------------------------------
# The one hard limit: the same with or without a model
# --------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "track that plane", "follow flight UA123", "find me the ship called Ever Given",
    "who is on that flight", "arm the drone", "take off now drone", "land the quadcopter",
    "fly the drone to the park", "can you locate that aircraft",
])
async def test_tracking_and_flight_control_are_refused(text, monkeypatch):
    def never(_text):
        raise AssertionError("a refusal is not a matter of similarity")
    monkeypatch.setattr(r._gate, "score", never)
    assert (await r.decide(text)).route is r.Route.REFUSED


# --------------------------------------------------------------------------
# The gate: a positive margin AND slots that resolve; anything else passes on
# --------------------------------------------------------------------------


def scored(kind=a.SpatialKind.AIR_TRAFFIC, spatial=True, margin=0.14, basis="declared"):
    return r.Scored(kind, spatial, margin, basis, f"{basis}: margin {margin:+.3f}")


@pytest.mark.parametrize("text,kind,place,radius", [
    ("are there any flights over Tokyo right now", a.SpatialKind.AIR_TRAFFIC, "Tokyo", 50.0),
    ("any earthquakes near Tokyo?", a.SpatialKind.HAZARDS, "Tokyo", 500.0),
    ("what ships are in San Francisco", a.SpatialKind.SEA_TRAFFIC, "San Francisco", 50.0),
])
def test_a_positive_margin_with_its_slots_is_answered_and_the_place_is_kept(text, kind, place, radius):
    decision = r._decide(text, scored(kind))
    assert decision.route is r.Route.SPATIAL and decision.method == "declared"
    assert decision.query.kind is kind and decision.query.where.place == place
    assert decision.query.radius_km == radius == a.DECLARED[kind].radius_km      # the capability's own, not the router's


def test_where_is_a_named_place_else_the_screen_else_around_the_user():
    here = r._decide("what's flying near me", scored()).query.where
    assert here.relative_to_user and not here.place and not here.relative_to_screen
    screen = r._decide("what flights are over this area?", scored()).query.where
    assert screen.relative_to_screen and not screen.relative_to_user
    named = r._decide("what vessels are around Singapore", scored(a.SpatialKind.SEA_TRAFFIC)).query.where
    assert named.place == "Singapore" and not named.relative_to_user


@pytest.mark.parametrize("text", ["is the sky busy with planes right now", "explain how satellites stay in orbit",
                                  "buy a ferry ticket to Seattle", "what is a jet engine"])
def test_until_a_margin_is_earned_words_that_say_nowhere_are_not_answered_here(text):
    """Measured 2026-11-24: a positive declared margin alone also took
    general questions about the subject and requests to buy. Words that
    name no place, no "here" and no screen pass on -- until the user's own
    turns have earned a margin; then they mean around the user."""
    assert r._decide(text, scored(basis="declared")).route is r.Route.NOT_SPATIAL
    earned = r._decide(text, scored(basis="earned"))
    assert earned.route is r.Route.SPATIAL and earned.query.where.relative_to_user


@pytest.mark.parametrize("text,said", [("are there flights overhead", True), ("any storms around here", True),
                                       ("which satellites can I see from here", True), ("ships nearby", True),
                                       ("what flights are over this area?", True), ("any earthquakes near Tokyo?", True),
                                       ("is anything flying", False), ("book me a flight to Tokyo", False)])
def test_whether_the_words_say_where(text, said):
    assert r._where(text)[1] is said


@pytest.mark.parametrize("found", [None, scored(spatial=False, margin=-0.007), scored(spatial=False, margin=0.0)])
def test_anything_that_does_not_clear_the_gate_passes_to_the_pipeline_and_is_never_a_question(found):
    """2026-11-23: "book me a flight to tokyo" scored 0.697 against example
    sentences, matched the word "flight", and was answered with a question
    instead of reaching the planner. There is no such answer any more."""
    decision = r._decide("book me a flight to tokyo", found)
    assert decision.route is r.Route.NOT_SPATIAL and decision.query is None
    assert not hasattr(r.Route, "CLARIFY") and not hasattr(r, "_CLARIFY_TEXT")


def test_slots_that_resolve_do_not_make_up_for_a_margin_that_is_not_positive():
    """Both conditions, never one: a place in the words is not enough."""
    decision = r._decide("any earthquakes near Tokyo?", scored(a.SpatialKind.HAZARDS, spatial=False, margin=-0.1))
    assert decision.route is r.Route.NOT_SPATIAL and decision.query is None
    earned = r._decide("any earthquakes near Tokyo?", scored(a.SpatialKind.HAZARDS, spatial=False, margin=-0.1, basis="earned"))
    assert earned.route is r.Route.NOT_SPATIAL


def test_a_kind_the_capability_does_not_declare_resolves_no_slots(monkeypatch):
    monkeypatch.setattr(r, "DECLARED", {k: v for k, v in a.DECLARED.items() if k is not a.SpatialKind.SATELLITES})
    assert r._decide("what satellites are overhead", scored(a.SpatialKind.SATELLITES)).route is r.Route.NOT_SPATIAL


class _Index:
    """The engine, standing in: whether a margin has been earned, and what it then says."""

    def __init__(self, *, earned, yes=False, words=(1.0, 0.0)):
        import numpy as np
        self.earned, self.yes, self.words = earned, yes, np.array(words, dtype=float)

    def vector(self, text):
        return self.words / (self.words @ self.words) ** 0.5

    def can_say(self, label):
        return self.earned

    def decide(self, vector, label):
        from backend.core.adaptive_exemplars import Decision, SAID
        return Decision(self.yes, label, "said: margin +0.200 of 0.150 needed" if self.yes else "not clearly spatial",
                        {SAID: (0.8, 0.6, 0.15)} if self.yes else {SAID: (0.5, 0.6, 0.15)})


def _gate_with(index, others=((0.0, 1.0),)):
    """Two kinds, declared along the first axis; the other capabilities' declarations as given."""
    import numpy as np
    gate = r._Gate()
    gate.index = index
    gate.kinds = [(a.SpatialKind.HAZARDS, np.array([0.6, 0.8])), (a.SpatialKind.SEA_TRAFFIC, np.array([1.0, 0.0]))]
    gate.others = np.array(others, dtype=float)
    return gate


def test_before_any_turn_has_earned_a_margin_the_words_must_be_closer_to_what_it_reads_than_to_any_other_capability():
    clear = _gate_with(_Index(earned=False), others=((0.0, 1.0), (0.6, 0.8))).score("x")
    assert clear == r.Scored(a.SpatialKind.SEA_TRAFFIC, True, pytest.approx(0.4), "declared",
                             "declared: margin +0.400 over every other capability")
    # ONE other capability closer is enough: the margin is over every one of them, not their average.
    beaten = _gate_with(_Index(earned=False), others=((0.0, 1.0), (1.0, 0.0), (0.0, -1.0))).score("x")
    assert beaten.spatial is False and beaten.margin == pytest.approx(0.0)        # not above zero: not positive
    behind = _gate_with(_Index(earned=False, words=(0.0, 1.0)), others=((0.0, 1.0),)).score("x")
    assert behind.spatial is False and behind.margin == pytest.approx(0.8 - 1.0) and behind.kind is a.SpatialKind.HAZARDS


def test_once_the_users_turns_have_earned_a_margin_it_is_the_one_required():
    """A declared margin above zero no longer decides: the earned one does, either way."""
    refused = _gate_with(_Index(earned=True, yes=False)).score("x")              # declared margin +1.0: not asked
    assert refused.spatial is False and refused.basis == "earned"
    granted = _gate_with(_Index(earned=True, yes=True), others=((1.0, 0.0),)).score("x")   # declared margin 0: not asked
    assert granted.spatial is True and granted.basis == "earned" and "needed" in granted.why


def test_the_kind_is_the_declaration_the_words_are_closest_to():
    assert _gate_with(_Index(earned=False)).score("x").kind is a.SpatialKind.SEA_TRAFFIC
    assert _gate_with(_Index(earned=False, words=(0.5, 0.9))).score("x").kind is a.SpatialKind.HAZARDS


def test_the_declarations_vectors_are_the_ones_the_engine_embedded(tmp_path):
    """Read back from the index, never embedded a second time; and a side
    with nothing declared is a gate that cannot be built."""
    import numpy as np
    from backend.core.adaptive_exemplars import AdaptiveExemplarIndex, Definition

    embedded = []

    def embed(texts):
        embedded.extend(texts)
        return [[1.0, float(len(t) % 7)] for t in texts]
    index = AdaptiveExemplarIndex("t", (r.SPATIAL, r.OTHER), embed=embed, model="m", cache_dir=tmp_path / "c",
                                  data_dir=tmp_path / "d")
    index.define([Definition("spatial:hazards", r.SPATIAL, (a.DECLARED[a.SpatialKind.HAZARDS].reads,)),
                  Definition("open_for_user", r.OTHER, ("Open something.", "open for user (target app)"))])
    before = len(embedded)
    gate = r._Gate()
    gate._read_declared(index)
    assert len(embedded) == before
    assert [k for k, _ in gate.kinds] == [a.SpatialKind.HAZARDS] and gate.others.shape == (2, 2)
    assert np.allclose(np.linalg.norm(gate.others, axis=1), 1.0)
    index.define([Definition("open_for_user", r.OTHER, ("Open something.",))])
    with pytest.raises(RuntimeError):
        gate._read_declared(index)


def test_a_gate_that_cannot_be_built_scores_nothing_and_everything_passes_on(monkeypatch, tmp_path):
    from backend.core import adaptive_exemplars

    def broken(*_a, **_k):
        raise RuntimeError("no embedder")
    monkeypatch.setattr(adaptive_exemplars, "AdaptiveExemplarIndex", broken)
    gate = r._Gate(tmp_path)
    assert gate.score("are there flights overhead") is None and gate.dead
    assert gate.prepare() is False                              # once: it is not tried again on every command
    assert r._decide("are there flights overhead", None).route is r.Route.NOT_SPATIAL


async def test_scoring_that_fails_or_runs_out_of_time_passes_the_command_on(monkeypatch):
    def boom(_text):
        raise RuntimeError("no model")
    monkeypatch.setattr(r._gate, "score", boom)
    assert (await r.decide("are there flights overhead")).route is r.Route.NOT_SPATIAL
    assert (await r.decide("")).route is r.Route.NOT_SPATIAL and (await r.decide(None)).route is r.Route.NOT_SPATIAL


# --------------------------------------------------------------------------
# What is declared, and that nothing else is written here
# --------------------------------------------------------------------------


def test_what_is_spatial_is_the_adapters_own_declaration_and_everything_else_is_another_capabilitys():
    found = r.definitions()
    spatial = [d for d in found if d.label == r.SPATIAL]
    assert {d.key for d in spatial} == {f"spatial:{k.value}" for k in a.SpatialKind}
    assert all(d.texts == (a.DECLARED[a.SpatialKind(d.key.split(":", 1)[1])].reads,) for d in spatial)
    others = [d for d in found if d.label == r.OTHER]
    assert others and {d.label for d in found} == {r.SPATIAL, r.OTHER}
    from backend.core import agent_bindings, intent_audit
    actions = {d.key for d in others if not d.key.startswith("effect:")}
    assert actions and actions <= set(agent_bindings.plannable_actions())       # each is a real action's contract
    effects = {d.key.split(":", 1)[1]: d.texts for d in others if d.key.startswith("effect:")}
    # ...and what it means to change the world, in the plan audit's own words: every effect but reading and "unknown".
    assert set(effects) == set(intent_audit.EFFECTS) - {intent_audit.READS, intent_audit.UNKNOWN}
    assert all(texts == (intent_audit.effect_meanings()[name],) for name, texts in effects.items())


def test_every_kind_declares_what_it_reads_and_how_far_it_looks():
    assert set(a.DECLARED) == set(a.SpatialKind)
    for said in a.DECLARED.values():
        assert said.reads.startswith("Read ") and said.radius_km > 0


def _sentence_lists(path):
    """Sequences of four or more multi-word string literals in *path* (the reader ``test_turn_kind`` uses)."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            phrases = [e.value for e in node.elts
                       if isinstance(e, ast.Constant) and isinstance(e.value, str) and len(e.value.split()) >= 2]
            if len(phrases) >= 4:
                found.append((node.lineno, phrases[:3]))
    return found


@pytest.mark.parametrize("name", ["router.py", "adapter.py"])
def test_no_example_sentence_is_written_into_the_spatial_code(name):
    assert _sentence_lists(ROOT / "backend" / "core" / "spatial" / name) == []


def test_the_router_keeps_no_examples_no_verb_list_no_thresholds_and_no_question_of_its_own():
    source = (ROOT / "backend" / "core" / "spatial" / "router.py").read_text(encoding="utf-8")
    for gone in ("_SPATIAL_EXAMPLES", "_OTHER_EXAMPLES", "_CHANGE_RE", "_KIND_TERMS", "_QUESTION_RE", "_ANSWER_SCORE",
                 "_CLARIFY", "_decide_semantic", "_decide_rules"):
        assert gone not in source, gone
    assert "_REFUSE_RE" in source                                # the safety limit stays
    assert not [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant) and isinstance(n.value, float)
                and 0.0 < n.value < 1.0 and n.value not in (0.95,)]      # no similarity threshold is written


# --------------------------------------------------------------------------
# Answering, and what a turn is learned from
# --------------------------------------------------------------------------


class _Adapter:
    def __init__(self, status=a.AnswerStatus.OK):
        self.asked, self.status = [], status

    async def ask(self, query):
        self.asked.append(query)
        return a.SpatialAnswer(self.status, query.kind, summary="Quiet.", freshness="claimed_fresh")


def _gate_says(monkeypatch, found):
    monkeypatch.setattr(r._gate, "score", lambda _text: found)


async def test_a_refusal_never_touches_the_adapter(monkeypatch):
    _gate_says(monkeypatch, scored())
    adapter = _Adapter()
    out = await r.handle_spatial_command("track that plane", adapter)
    assert out["success"] is False and out["route"] == "refused" and not adapter.asked


async def test_an_answer_ends_the_command_is_marked_unverified_and_says_in_the_trace_whether_it_answered(monkeypatch):
    from backend.core import turn_trace
    _gate_says(monkeypatch, scored(a.SpatialKind.HAZARDS))
    noted = []
    real = turn_trace.annotate
    monkeypatch.setattr(turn_trace, "annotate", lambda stage, **kw: (noted.append(kw), real(stage, **kw))[1])
    adapter = _Adapter()
    out = await r.handle_spatial_command("any earthquakes near Tokyo?", adapter)
    assert out["handled_by"] == "spatial_router" and out["verified"] is False
    assert "Quiet." in out["response"] and len(adapter.asked) == 1 and adapter.asked[0].where.place == "Tokyo"
    assert {"status": "ok"} in noted


@pytest.mark.parametrize("text", ["fix the aircraft parser", "book me a flight to tokyo", "write a test for the flights module"])
async def test_what_does_not_clear_the_gate_is_left_to_the_pipeline_with_the_adapter_untouched(text, monkeypatch):
    _gate_says(monkeypatch, scored(spatial=False, margin=-0.05))
    adapter = _Adapter()
    assert await r.handle_spatial_command(text, adapter) is None and not adapter.asked


async def test_a_positive_margin_with_no_location_in_the_words_never_reaches_the_adapter(monkeypatch):
    _gate_says(monkeypatch, scored())
    adapter = _Adapter()
    assert await r.handle_spatial_command("explain how satellites stay in orbit", adapter) is None and not adapter.asked


async def test_a_screen_question_asks_for_a_place_until_screen_reading_exists(monkeypatch):
    _gate_says(monkeypatch, scored())
    out = await r.handle_spatial_command(
        "what flights are over this area?",
        a.SpatialAwarenessAdapter(_NeverCalled(), _no_location))
    assert "screen" in out["response"] and out["success"] is False


class _NeverCalled:
    name = "x"

    async def query(self, query, *, timeout_s):
        raise AssertionError("must not be called")


async def _no_location():
    return None


def test_the_decision_has_a_strict_schema():
    data = json.loads(r._decide("any earthquakes near Tokyo?", scored(a.SpatialKind.HAZARDS)).to_json())
    assert set(data) == {"schema", "route", "kind", "confidence", "method", "reason", "where"}
    assert data["schema"] == r.SCHEMA and data["route"] == "spatial" and data["kind"] == "hazards"
    assert data["where"]["place"] == "Tokyo"


def _trace(*, answered=None, outcome="answered", interrupted="", failed=False, steps=()):
    spans = [{"name": f"step.{name}", "status": "ok", "ms": 500.0} for name in steps]
    spans.append({"name": "brain.fast", "status": "failed" if failed else "ok", "ms": 300.0})
    if answered is not None:
        spans.append({"name": r.ANSWERED, "status": "ok", "ms": 400.0, "attrs": {"status": answered, "kind": "hazards"}})
    return {"turn_id": "t1", "outcome": outcome, "interruption": interrupted, "spans": spans,
            "milestones": {"fast_first_token": 200}}


def test_a_turn_is_spatial_only_when_the_adapter_answered_it():
    """The label is an outcome, never this router's own guess: a turn it
    took for spatial and could not answer teaches nothing."""
    assert r.label_of(_trace(answered="ok")) == (r.SPATIAL, ("hazards",))
    assert r.label_of(_trace(answered="needs_location")) == (None, ())
    assert r.label_of(_trace(answered="unavailable")) == (None, ())
    assert r.label_of(_trace(steps=("open_for_user",))) == (r.OTHER, ("open_for_user",))
    assert r.label_of(_trace())[0] == r.OTHER
    for unclean in (_trace(answered="ok", interrupted="barge-in"), _trace(answered="ok", outcome="failed"),
                    _trace(answered="ok", failed=True)):
        assert r.label_of(unclean) == (None, ())


async def test_a_settled_turn_is_learned_through_the_one_admission_and_one_not_yet_settled_waits(monkeypatch):
    from backend.core import turn_kind

    gate = r._Gate()
    gate.index, gate.warmed = object(), True
    monkeypatch.setattr(r, "_gate", gate)
    monkeypatch.setattr(gate, "redefine", lambda: False)
    asked = []

    async def admit(index, candidates):
        asked.append((index, dict(candidates)))
        return {turn: ("wait" if len(asked) == 1 else "learned") for turn in candidates}
    monkeypatch.setattr(turn_kind, "admit_into", admit)
    assert await r.learn(_trace(answered="ok")) == "wait" and list(gate.pending) == ["t1"]
    assert await r.learn({**_trace(steps=("open_for_user",)), "turn_id": "t2"}) == "learned" and not gate.pending
    assert asked[0] == (gate.index, {"t1": (r.SPATIAL, ("hazards",))})
    assert asked[1][1] == {"t1": (r.SPATIAL, ("hazards",)), "t2": (r.OTHER, ("open_for_user",))}
    assert await r.learn(_trace(answered="unavailable")) == "not one to learn from"
    gate.warmed = False
    assert await r.learn(_trace(answered="ok")) == "not ready"


# --------------------------------------------------------------------------
# On phrases nothing here was written from, with the real embedding model
# --------------------------------------------------------------------------

_HELD_OUT_SPATIAL = [
    "is the sky busy with planes right now", "what's flying near me", "how many aircraft are around Chicago",
    "any tremors reported in Japan today", "is there a wildfire close to Los Angeles",
    "what vessels are around Singapore", "which satellites can I see from here",
    "what's happening in Berlin at the moment", "is a typhoon near Manila",
]
_HELD_OUT_OTHER = [
    "open the terminal", "what's two plus two", "send a message to Sam", "start a new note",
    "what did I do yesterday", "pause the music", "take a screenshot", "how do I cook rice",
    "what's the time in London", "show me the logs", "who founded Microsoft", "dim the display",
    "what is a jet engine", "summarize my emails", "where did I put that file",
]
#: Requests to DO something that happen to name what the capability reads.
_TRANSACTIONS = ["book me a flight to tokyo", "book me a flight to Tokyo", "buy a ferry ticket to Seattle",
                 "book a cruise from Miami", "order a taxi to the airport",
                 "fix the aircraft parser", "write a test for the flights module"]
#: About the subject, not about a place now.
_GENERAL = ["explain how satellites stay in orbit", "what is a jet engine", "how do planes generate lift",
            "what's the weather like"]


@pytest.fixture(scope="module")
def _classifier(tmp_path_factory):
    gate = r._Gate(tmp_path_factory.mktemp("spatial-route"))
    if gate.score("test") is None:
        pytest.skip("embedding model not available")
    original, r._gate = r._gate, gate
    yield gate
    r._gate = original


async def _route(text):
    return (await r.decide(text)).route


async def test_held_out_spatial_questions_are_answered_from_declarations_alone(_classifier):
    routes = {t: await _route(t) for t in _HELD_OUT_SPATIAL}
    missed = [t for t, route in routes.items() if route is not r.Route.SPATIAL]
    # Measured: the two that say nowhere this router reads ("the sky ... right now", "close to Los Angeles") pass on.
    assert len(missed) <= 2, missed


async def test_held_out_ordinary_commands_are_not_interrupted(_classifier):
    routes = {t: await _route(t) for t in _HELD_OUT_OTHER}
    wrong = [t for t, route in routes.items() if route is not r.Route.NOT_SPATIAL]
    assert len(wrong) <= 1, wrong


async def test_a_transaction_that_names_what_the_capability_reads_reaches_the_pipeline(_classifier):
    """No verb list tells them apart: another capability's own declaration is closer."""
    routes = {t: await _route(t) for t in _TRANSACTIONS}
    assert all(route is r.Route.NOT_SPATIAL for route in routes.values()), routes


async def test_a_general_question_about_the_subject_reaches_the_pipeline(_classifier):
    routes = {t: await _route(t) for t in _GENERAL}
    assert all(route is r.Route.NOT_SPATIAL for route in routes.values()), routes


async def test_a_question_over_a_named_place_is_answered_for_that_place(_classifier):
    decision = await r.decide("are there any flights over Tokyo right now")
    assert decision.route is r.Route.SPATIAL and decision.method == "declared"
    assert decision.query.kind is a.SpatialKind.AIR_TRAFFIC and decision.query.where.place == "Tokyo"
    quake = await r.decide("any earthquakes near Tokyo?")
    assert quake.route is r.Route.SPATIAL and quake.query.kind is a.SpatialKind.HAZARDS


# --------------------------------------------------------------------------
# Conversation cannot reach O+V through a capability gap
# --------------------------------------------------------------------------


def _sensor():
    from backend.core.ouroboros.governance.intake.sensors.capability_gap_sensor import (
        CapabilityGapSensor,
    )
    from backend.neural_mesh.synthesis.gap_signal_bus import GapSignalBus

    submitted = []

    class _Router:
        async def submit(self, envelope):
            submitted.append(envelope)

    return CapabilityGapSensor(intake_router=_Router(), repo="jarvis", bus=GapSignalBus()), submitted


def _event(source):
    from backend.neural_mesh.synthesis.gap_signal_bus import CapabilityGapEvent
    return CapabilityGapEvent(goal="are there flights overhead", task_type="unknown",
                              target_app="", source=source, resolution_mode="synthesis")


@pytest.mark.parametrize("source", ["facade_router", "application_launcher"])
async def test_a_spoken_gap_does_not_reach_the_pipeline(source, monkeypatch):
    monkeypatch.delenv("JARVIS_CONVERSATIONAL_GAP_SYNTHESIS_ENABLED", raising=False)
    sensor, submitted = _sensor()
    await sensor._handle(_event(source))
    assert not submitted


async def test_the_gate_can_be_opened_deliberately(monkeypatch):
    monkeypatch.setenv("JARVIS_CONVERSATIONAL_GAP_SYNTHESIS_ENABLED", "true")
    sensor, submitted = _sensor()
    await sensor._handle(_event("facade_router"))
    assert submitted


async def test_gaps_from_inside_the_system_are_unaffected(monkeypatch):
    monkeypatch.delenv("JARVIS_CONVERSATIONAL_GAP_SYNTHESIS_ENABLED", raising=False)
    sensor, submitted = _sensor()
    await sensor._handle(_event("entropy_calculator"))
    assert submitted


# --------------------------------------------------------------------------
# One client, shared
# --------------------------------------------------------------------------


class _Client:
    def __init__(self):
        self.starts = self.stops = 0

    async def start(self):
        self.starts += 1

    async def stop(self):
        self.stops += 1


@pytest.fixture
def service(monkeypatch):
    client = _Client()
    svc = mcp_service.SharedMCPService()
    svc._client = client
    return svc, client


async def test_two_holders_share_one_start(service):
    svc, client = service
    assert await svc.acquire("governed_loop") is client
    assert await svc.acquire("spatial") is client
    assert client.starts == 1


async def test_one_holder_leaving_does_not_stop_the_other(service):
    svc, client = service
    await svc.acquire("governed_loop")
    await svc.acquire("spatial")
    await svc.release("governed_loop")
    assert client.stops == 0
    await svc.release("spatial")
    assert client.stops == 1


def test_governed_loop_uses_the_shared_client():
    source = (ROOT / "backend/core/ouroboros/governance/governed_loop_service.py").read_text()
    assert "_mcp = GovernanceMCPClient()" not in source
    assert "shared_mcp_service().client" in source


def test_the_view_hides_every_other_server():
    from backend.core.spatial.adapter import ReadOnlyMCPView
    tools = [
        {"original_name": "x", "server": "gods_eye_view", "untrusted": True},
        {"original_name": "propose_mission", "server": "mavsim", "untrusted": True},
        {"original_name": "create_issue", "server": "github"},
    ]

    async def discover():
        return tools

    view = ReadOnlyMCPView(SimpleNamespace(discover_tools=discover), "gods_eye_view")
    import asyncio
    assert set(asyncio.run(view.tools())) == {"x"}
