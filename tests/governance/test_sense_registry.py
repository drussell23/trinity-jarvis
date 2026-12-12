"""The one list of JARVIS's senses (governance/sense_registry.py).

Every reader of a sense -- the intake layer that starts its sensor, proof of
effect, /senses -- knows a sense only by ``senses.declared`` in the policy.
These tests pin that the live declarations hold, that no sense class is left
undeclared, that no reader keeps its own spelling, and that each way a
declaration can be wrong is said, never guessed.
"""
from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from pathlib import Path

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import sense_registry as reg
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss

REPO = Path(__file__).resolve().parents[2]
SENSORS = "backend.core.ouroboros.governance.intake.sensors"


# ------------------------------------------------------------------ the live policy
def test_every_live_declaration_holds_and_carries_its_own_name():
    assert reg.problems() == []
    held = reg.entries()
    assert [e.id for e in held] == list(reg.ids()) and len(held) >= 4
    assert {"hearing", "body", "sight", "promise", "hands"} <= set(reg.ids())
    for e in held:
        assert e.sense_class.name == e.id and e.source == e.sense_class.source
        assert e.section in policy_file.sections()
        assert isinstance(e.make(), e.sense_class)


def test_no_sense_class_in_the_sensors_package_is_left_undeclared():
    package = importlib.import_module(SENSORS)
    found = set()
    for info in pkgutil.iter_modules(package.__path__):
        module = importlib.import_module(f"{SENSORS}.{info.name}")
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if issubclass(cls, ss.Sense) and cls is not ss.Sense and cls.__module__ == module.__name__:
                found.add(cls)
    assert found == {e.sense_class for e in reg.entries()}


def test_every_declared_sense_carries_an_intake_source_and_those_that_propose_nothing_say_so():
    from backend.core.ouroboros.governance.intake.intent_envelope import _VALID_SOURCES
    refused = reg.intake_refuses()
    assert refused == {"sight": "it reports findings and proposes nothing yet",
                       "promise": "it reports findings and proposes nothing yet"}
    for e in reg.entries():
        assert e.source in _VALID_SOURCES, e.id


def test_a_sense_is_registered_everywhere_a_source_must_be():
    """A source missing from one of these fails silently and differently in
    each: refused at the envelope, unnamed as a signal, routed as urgent work,
    or not counted against the background spend ceiling. Derived from the
    declared senses, so the next sense cannot be left out of one."""
    from backend.core.ouroboros.governance import session_budget_authority as sba, urgency_router
    from backend.core.ouroboros.governance.intake.intent_envelope import _VALID_SOURCES
    from backend.core.ouroboros.governance.intent.signals import SignalSource
    signals = {member.value for member in SignalSource}
    mirror = next(v for k, v in vars(sba).items() if isinstance(v, frozenset) and "body_sense" in v)
    sources = {e.source for e in reg.entries()}
    assert {"vision_sense", "promise_sense", "body_sense", "hands_sense", "hearing_calibration"} <= sources
    for source in sorted(sources):
        assert source in _VALID_SOURCES, source
        assert source in signals, source
        assert source in urgency_router._BACKGROUND_SOURCES, source
        assert source in mirror, source


def test_a_sense_whose_source_is_unknown_is_said_before_whether_it_proposes(monkeypatch):
    from backend.core.ouroboros.governance.intake import intent_envelope
    monkeypatch.setattr(intent_envelope, "_VALID_SOURCES", frozenset({"body_sense"}))
    refused = reg.intake_refuses()
    assert refused["sight"] == "its source 'vision_sense' is not an intake source"
    assert refused["hands"] == "its source 'hands_sense' is not an intake source" and "body" not in refused


def test_the_base_sense_proposes_and_only_the_two_findings_only_senses_say_otherwise():
    assert ss.Sense.proposes is True
    assert {e.id for e in reg.entries() if not e.sense_class.proposes} == {"sight", "promise"}
    for e in reg.entries():
        if not e.sense_class.proposes:
            assert e.make().proposal(None, {}) is None


def test_every_goal_kind_source_is_an_intake_source_a_producer_sends():
    from backend.core.ouroboros.governance.intake.intent_envelope import _VALID_SOURCES
    kinds = policy_file.section("ouroboros_goal_kinds")
    named = {str(s) for spec in kinds.values() for s in (spec or {}).get("sources") or ()}
    assert named and named <= set(_VALID_SOURCES)
    assert "trace_goal" not in named                             # nothing ever sent it
    assert kinds["runtime_defect"]["sources"] == ["body_sense", "hands_sense"]


def test_a_lookup_by_id_is_exact_and_forgiving_only_of_case_and_spaces():
    assert reg.entry(" Body ").id == "body" and reg.entry("SIGHT").id == "sight"
    assert reg.entry("vision") is None and reg.entry("") is None and reg.entry(None) is None


def test_no_reader_keeps_its_own_spelling_of_a_sense():
    for rel in ("backend/core/ouroboros/governance/proof_of_effect.py",
                "backend/core/ouroboros/governance/senses_repl.py",
                "backend/core/ouroboros/ui/cockpit_live.py", "backend/core/ouroboros/ui/cockpit_mode.py",
                "backend/core/ouroboros/ui/cockpit_snake.py",
                "backend/core/ouroboros/governance/intake/intake_layer_service.py"):
        text = (REPO / rel).read_text(encoding="utf-8")
        for spelled in ('"vision"', '"hearing"', '"hands"', '"identity"', "HearingSense", "BodySense",
                        "VisionSense", "PromiseSense", "Hearing", "Promise"):
            assert spelled not in text, (rel, spelled)
    cockpit = policy_file.section("cockpit") or {}
    assert "senses" not in (cockpit.get("motion") or {})              # the snake's body is senses.declared
    layer = (REPO / "backend/core/ouroboros/governance/intake/intake_layer_service.py").read_text(encoding="utf-8")
    assert "sense_registry.entries()" in layer and "sense_registry.problems()" in layer


def test_the_declared_ids_are_the_policy_order_and_are_read_without_importing_a_sense(declared, monkeypatch):
    declared({"Good": {"declaration": f"{HERE}:_Good", "section": "good_section"},
              "missing": {"declaration": "no.such:X", "section": "good_section"},
              " Other ": {"declaration": f"{HERE}:_Named", "section": "good_section"}})
    monkeypatch.setattr(reg.importlib, "import_module", lambda *_a: pytest.fail("naming a sense imported it"))
    assert reg.declared_ids() == ("good", "missing", "other")


def test_the_declared_ids_never_raise(monkeypatch):
    def broken(*_a):
        raise FileNotFoundError("gone")
    monkeypatch.setattr(policy_file, "section", broken)
    assert reg.declared_ids() == ()
    monkeypatch.setattr(reg, "_declared", lambda: 1 / 0)
    assert reg.declared_ids() == ()


@pytest.mark.parametrize("name, found", [
    ("sight", "sight"), (" SIGHT ", "sight"), ("Body", "body"), ("vision", None), ("sigh", None), ("", None),
    (None, None), (7, None), ("O+V", None), ("JARVIS", None),
])
def test_a_speaker_is_a_sense_only_by_its_declared_id(name, found):
    assert reg.canonical(name, ("hearing", "sight", "body")) == found


def test_the_live_declared_ids_are_the_ids_whose_declarations_hold():
    assert reg.declared_ids() == reg.ids()


# ------------------------------------------------------------------ each way a declaration is wrong
class _NotASense:
    name, source = "x", "x"


class _Named(ss.Sense):
    name, source = "other", "named_source"


class _Nameless(ss.Sense):
    name, source = "nameless", ""


class _Good(ss.Sense):
    name, source = "good", "good_source"


class _Twin(ss.Sense):
    name, source = "twin", "good_source"


@pytest.fixture
def declared(monkeypatch):
    """Stand the policy's ``senses.declared`` in with *spec* (the other sections stay)."""
    real = policy_file.sections()

    def stand_in(spec, sections=("good_section",)):
        whole = dict(real)
        whole.update({name: {"enabled": True} for name in sections})
        whole["senses"] = {**(real.get("senses") or {}), "declared": spec}
        monkeypatch.setattr(policy_file, "section", lambda name: dict(whole.get(name) or {}))
        monkeypatch.setattr(policy_file, "sections", lambda: dict(whole))
    return stand_in


HERE = __name__


@pytest.mark.parametrize("spec, said", [
    (None, "senses.declared is not in the policy: no sense is declared"),
    ({}, "senses.declared is not in the policy: no sense is declared"),
    ({"good": "x"}, "senses.declared.good is not a mapping"),
    ({"good": {"declaration": f"{HERE}._Good"}},
     "sense 'good': 'declaration' (module:Class) and 'section' are both required"),
    ({"good": {"declaration": f"{HERE}:_Good"}},
     "sense 'good': 'declaration' (module:Class) and 'section' are both required"),
    ({"good": {"declaration": f"{HERE}._Good", "section": "good_section"}},
     "sense 'good': 'declaration' (module:Class) and 'section' are both required"),
    ({"good": {"declaration": f"{HERE}:_Missing", "section": "good_section"}},
     f"sense 'good': {HERE}:_Missing does not import (AttributeError"),
    ({"good": {"declaration": "no.such.module:X", "section": "good_section"}},
     "sense 'good': no.such.module:X does not import (ModuleNotFoundError"),
    ({"x": {"declaration": f"{HERE}:_NotASense", "section": "good_section"}},
     f"sense 'x': {HERE}:_NotASense is not a Sense"),
    ({"good": {"declaration": f"{HERE}:_Named", "section": "good_section"}},
     f"sense 'good': {HERE}:_Named calls itself 'other'"),
    ({"nameless": {"declaration": f"{HERE}:_Nameless", "section": "good_section"}},
     f"sense 'nameless': {HERE}:_Nameless names no source"),
    ({"good": {"declaration": f"{HERE}:_Good", "section": "absent_section"}},
     "sense 'good': its policy section 'absent_section' is not in the policy"),
])
def test_a_declaration_that_does_not_hold_is_said_and_never_started(declared, spec, said):
    declared(spec)
    assert reg.entries() == [] and reg.ids() == ()
    assert len(reg.problems()) == 1 and reg.problems()[0].startswith(said)


def test_two_senses_may_not_carry_one_source_and_the_first_declared_keeps_it(declared):
    declared({"good": {"declaration": f"{HERE}:_Good", "section": "good_section"},
              "twin": {"declaration": f"{HERE}:_Twin", "section": "good_section"}})
    assert reg.ids() == ("good",)
    assert reg.problems() == ["sense 'twin' carries the source 'good_source' that 'good' carries"]


def test_a_bad_declaration_does_not_take_the_good_ones_with_it(declared):
    declared({"bad": {"declaration": "no.such:X", "section": "good_section"},
              "good": {"declaration": f"{HERE}:_Good", "section": "good_section"}})
    assert reg.ids() == ("good",) and len(reg.problems()) == 1


def test_an_unreadable_policy_is_said_and_nothing_is_declared(monkeypatch):
    def broken(*_a):
        raise FileNotFoundError("gone")
    monkeypatch.setattr(policy_file, "section", broken)
    assert reg.entries() == [] and reg.problems() == ["the policy file could not be read (FileNotFoundError: gone)"]


def test_intake_refuses_is_said_for_every_sense_when_the_intake_sources_cannot_be_read(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def refusing(name, *a, **k):
        if name.endswith("intent_envelope"):
            raise ImportError("x")
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", refusing)
    said = reg.intake_refuses()
    assert set(said) == set(reg.ids()) and set(said.values()) == {"intake sources unreadable (ImportError)"}


# ------------------------------------------------------------------ the readers
def test_slash_senses_lists_every_declared_sense_even_with_no_sensor_running(monkeypatch):
    from backend.core.ouroboros.governance import senses_repl
    monkeypatch.setattr(ss, "live", lambda: [])
    text = senses_repl.dispatch_senses_command("/senses").text
    for sid in reg.ids():
        assert f"  {sid}: declared; its sensor is not running in this process" in text
    assert "sight: declared; its sensor is not running in this process; findings only " \
           "(it reports findings and proposes nothing yet)" in text
    assert "NOT declared" not in text and "not declared as written" not in text


def test_slash_senses_says_a_running_sensor_the_registry_does_not_declare_and_a_bad_declaration():
    from backend.core.ouroboros.governance import senses_repl
    stray = {"sense": "stray", "declared": True, "enabled": True, "last_pass": None, "findings": [], "proposed": {}}
    text = senses_repl.render([stray], "observe", findings=False, now=0.0, declared=("body",),
                              refused={}, problems=("sense 'x': bad",))
    assert text.splitlines()[1:] == [
        "  body: declared; its sensor is not running in this process",
        "  stray: enabled; no pass yet; 0 finding(s); 0 proposed; NOT declared (senses.declared)",
        "  not declared as written: sense 'x': bad"]
    assert senses_repl.render([], "observe", findings=False, now=0.0).splitlines()[1] == (
        "  no sense is declared and no sense sensor is running in this process")


def test_proof_of_effect_opens_cohorts_only_for_declared_senses_under_their_declared_id(tmp_path, caplog):
    from backend.core.ouroboros.governance import proof_of_effect as poe
    poe.reset_for_tests()
    caplog.set_level(logging.WARNING, logger="Ouroboros.ProofOfEffect")
    assert poe.register_landing(sha="a" * 40, sense="vision", override_dir=tmp_path) is False
    assert "names the sense 'vision', which is not declared (senses.declared): no cohort" in caplog.text
    assert poe.register_landing(sha="", sense="vision", override_dir=tmp_path) is False
    assert poe.register_landing(sha="b" * 40, sense="", override_dir=tmp_path) is False
    assert caplog.text.count("not declared") == 1                 # nothing named: nothing to say
    assert poe.register_landing(sha="c" * 40, sense=" Sight ", override_dir=tmp_path) is True
    assert {c.sha: c.sense for c in poe.cohorts(override_dir=tmp_path).values()} == {"c" * 40: "sight"}
