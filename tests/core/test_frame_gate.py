"""The one screen gate: whether a picture may go on, by the caller's policy profile, failing closed.

Ferrari PR2-5a (the operator's design, 2026-11-27). The Mind's vision client
and the O+V vision sensor's observations ask ONE function,
``frame_gate.evaluate_frame_egress``. What each caller is checked for is the
policy's (``vision_egress.mask_gate``): profiles composed from atomic checks,
callers mapped to profiles, an unknown caller to the strictest, a broken
policy refusing everything. A verdict says why in a closed set of reasons,
never a window's title, a label or its text.

No screen, worker or model is touched: the facts are built by hand, and the
policy is the shipped one or a stand-in.
"""
from __future__ import annotations

import ast
import asyncio
import types
from pathlib import Path

import pytest

from backend.core import frame_gate as fg
from backend.core import policy_file
from tests.support.painted_stand_in import recorded

REPO = Path(__file__).resolve().parents[2]
CLEAN_VIEW = {"ok": True, "truncated": False, "elements": [{"id": "e1", "label": "Save", "kind": "button"}]}


def clean(**changes):
    facts = dict(images=None, ax_view=CLEAN_VIEW, secure_input=types.SimpleNamespace(enabled=False),
                 bundle_id="com.apple.TextEdit", mark_before=(1, 5), mark_after=(1, 5))
    facts.update(changes)
    return fg.FrameFacts(**facts)


@pytest.fixture(autouse=True)
def no_taint():
    from backend.core import tainted_fields
    tainted_fields.reset_for_tests()
    yield
    tainted_fields.reset_for_tests()


@pytest.fixture
def gate_policy(monkeypatch):
    """The shipped mask_gate, which each test may change."""
    real = policy_file.section
    shipped = dict(real("vision_egress"))
    declared = {"mask_gate": dict(shipped["mask_gate"])}

    def section(name):
        if name == "vision_egress":
            return {**shipped, "mask_gate": declared["mask_gate"]}
        return real(name)
    monkeypatch.setattr(policy_file, "section", section)
    return declared


# ------------------------------------------------------------------ the shipped policy
def test_the_shipped_policy_gives_the_mind_todays_rule_and_the_sensor_every_check():
    assert fg.profile_of("mind") == ("sent", ("painted_first", "tainted_fields"))
    name, checks = fg.profile_of("vision_sensor")
    assert name == "strict" and set(checks) == set(fg.CHECKS) - {"painted_first"}     # it reads here: nothing is sent
    name, checks = fg.profile_of("a caller nobody declared")
    assert name == "strict_sent" and set(checks) == set(fg.CHECKS) and checks[0] == "painted_first"


def test_a_clean_frame_passes_every_check_and_says_which_ran():
    verdict = fg.evaluate_frame_egress("vision_sensor", clean())
    assert verdict == fg.MaskGateVerdict(True, fg.Reason.ALLOWED, "vision_sensor", "strict",
                                         fg.profile_of("vision_sensor")[1])


# ------------------------------------------------------------------ each check, refusing
@pytest.mark.parametrize("changes, reason", [
    ({"ax_view": None}, fg.Reason.AX_UNAVAILABLE),
    ({"ax_view": {"ok": False, "error": "gone"}}, fg.Reason.AX_UNAVAILABLE),
    ({"ax_view": {**CLEAN_VIEW, "truncated": True}}, fg.Reason.AX_UNAVAILABLE),
    ({"ax_view": {"ok": True, "truncated": False}}, fg.Reason.AX_UNAVAILABLE),
    ({"ax_view": {**CLEAN_VIEW, "elements": [{"id": "e2", "secure": True, "frame": [1, 2, 3, 4]}]}},
     fg.Reason.SECURE_TEXT_FIELD),
    ({"secure_input": types.SimpleNamespace(enabled=True)}, fg.Reason.SECURE_INPUT),
    ({"secure_input": types.SimpleNamespace(enabled=None)}, fg.Reason.SECURE_INPUT),
    ({"secure_input": None}, fg.Reason.SECURE_INPUT),
    ({"bundle_id": "com.1password.1password"}, fg.Reason.SENSITIVE_APP),
    ({"bundle_id": "COM.APPLE.KEYCHAINACCESS"}, fg.Reason.SENSITIVE_APP),
    ({"bundle_id": "com.apple.Passwords"}, fg.Reason.SENSITIVE_APP),
    ({"bundle_id": None}, fg.Reason.SENSITIVE_APP),
    ({"bundle_id": "  "}, fg.Reason.SENSITIVE_APP),
    ({"mark_after": (1, 6)}, fg.Reason.TOCTOU),
    ({"mark_after": (2, 5)}, fg.Reason.TOCTOU),
    ({"mark_before": None, "mark_after": None}, fg.Reason.TOCTOU),
])
def test_each_check_refuses_with_its_own_reason(changes, reason):
    verdict = fg.evaluate_frame_egress("vision_sensor", clean(**changes))
    assert verdict.allowed is False and verdict.reason is reason and verdict.profile == "strict"
    assert verdict.evaluated_checks[-1] in fg.CHECKS and verdict.detail


def test_a_field_a_turn_typed_a_secret_into_refuses_for_the_mind_and_the_sensor_alike():
    from backend.core import tainted_fields
    from backend.core.secret_vault import frames_leave_unmasked
    tainted_fields.taint("p1", 812, 4411)
    for caller, ran in (("mind", ("painted_first", "tainted_fields")), ("vision_sensor", ("tainted_fields",))):
        verdict = fg.evaluate_frame_egress(caller, clean(images=[recorded(b"a picture")]))
        assert verdict.reason is fg.Reason.TAINTED_FIELD and verdict.evaluated_checks == ran
        assert verdict.detail == frames_leave_unmasked([b"a picture"])    # the Mind's words, unchanged


def test_the_mind_is_never_checked_for_what_its_profile_does_not_name():
    """A login screen in a task JARVIS was asked to do stays visible to it."""
    login = clean(ax_view={**CLEAN_VIEW, "elements": [{"id": "e2", "secure": True}]},
                  secure_input=types.SimpleNamespace(enabled=True), bundle_id=None, mark_before=None,
                  images=[recorded(b"a login screen")])
    assert fg.evaluate_frame_egress("mind", login).allowed is True
    assert fg.evaluate_frame_egress("vision_sensor", login).allowed is False


def test_the_first_check_that_refuses_is_the_verdict_and_the_rest_are_not_run(gate_policy, monkeypatch):
    ran = []
    for name in fg.CHECKS:
        monkeypatch.setitem(fg.CHECKS, name, (lambda n: lambda facts, gate: ran.append(n))(name))
    monkeypatch.setitem(fg.CHECKS, "secure_input_active",
                        lambda facts, gate: (ran.append("secure_input_active"), (fg.Reason.SECURE_INPUT, "x"))[1])
    verdict = fg.evaluate_frame_egress("vision_sensor", clean())
    order = list(fg.profile_of("vision_sensor")[1])
    stop = order.index("secure_input_active")
    assert ran == order[: stop + 1] and verdict.evaluated_checks == tuple(order[: stop + 1])


def test_a_check_that_cannot_be_made_refuses_under_its_own_name(monkeypatch):
    def broken(facts, gate):
        raise RuntimeError("no answer")
    for name, reason in fg._FAILED_AS.items():
        monkeypatch.setitem(fg.CHECKS, name, broken)
        profile = {"only": [name]}
        monkeypatch.setattr(fg, "_gate", lambda p=profile: fg._Gate(p, {"c": "only"}, "only"))
        assert fg.evaluate_frame_egress("c", clean()).reason is reason
        monkeypatch.undo()
    assert set(fg._FAILED_AS) == set(fg.CHECKS)


# ------------------------------------------------------------------ the policy, unknown or broken
def test_an_unknown_caller_gets_the_default_profile_never_a_weaker_one(gate_policy):
    gate_policy["mask_gate"] = {**gate_policy["mask_gate"], "callers": {"mind": "tainted_fields"}}
    login = clean(images=[recorded(b"a login")], ax_view={**CLEAN_VIEW, "elements": [{"id": "e2", "secure": True}]})
    for caller in ("vision_sensor", "Vision_Sensor", "", "visionsensor"):
        verdict = fg.evaluate_frame_egress(caller, login)
        assert verdict.profile == "strict_sent" and verdict.reason is fg.Reason.SECURE_TEXT_FIELD


@pytest.mark.parametrize("broken", [
    None, {}, "strict",
    {"profiles": {}},
    {"profiles": {"strict": ["tainted_fields"]}, "callers": {"mind": "strict"}},              # no default
    {"profiles": {"strict": ["no_such_check"]}, "callers": {}, "default_unknown_caller": "strict",
     "sensitive_app_classes": []},
    {"profiles": {"strict": []}, "callers": {}, "default_unknown_caller": "strict", "sensitive_app_classes": []},
    {"profiles": {"strict": ["tainted_fields"]}, "callers": {"mind": "missing"},
     "default_unknown_caller": "strict", "sensitive_app_classes": []},
    {"profiles": {"strict": ["tainted_fields"]}, "callers": {}, "default_unknown_caller": "missing",
     "sensitive_app_classes": []},
    {"profiles": {"strict": ["tainted_fields"]}, "callers": {}, "default_unknown_caller": "strict"},
    {"profiles": {"strict": ["tainted_fields"]}, "callers": {}, "default_unknown_caller": "strict",
     "sensitive_app_classes": ["", "x"]},
    {"profiles": {"strict": "tainted_fields"}, "callers": {}, "default_unknown_caller": "strict",
     "sensitive_app_classes": []},
    {"profiles": ["strict"], "callers": {}, "default_unknown_caller": "strict", "sensitive_app_classes": []},
    {"profiles": {"strict": ["tainted_fields"]}, "callers": ["mind"], "default_unknown_caller": "strict",
     "sensitive_app_classes": []},
])
def test_a_missing_or_broken_policy_refuses_every_picture_for_every_caller(gate_policy, broken):
    gate_policy["mask_gate"] = broken
    for caller in ("mind", "vision_sensor", "anyone"):
        verdict = fg.evaluate_frame_egress(caller, clean())
        assert (verdict.allowed, verdict.reason, verdict.profile) == (False, fg.Reason.POLICY, "")
    with pytest.raises(fg._Unreadable):
        fg.profile_of("mind")


def test_a_policy_that_cannot_even_be_read_refuses_too(monkeypatch):
    def unreadable(name):
        raise OSError("policy file gone")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert fg.evaluate_frame_egress("mind", clean()).reason is fg.Reason.POLICY


def test_a_profile_composed_in_the_policy_needs_no_code(gate_policy):
    gate_policy["mask_gate"] = {**gate_policy["mask_gate"],
                                "profiles": {**gate_policy["mask_gate"]["profiles"],
                                             "secure_only": ["any_secure_field"]},
                                "callers": {**gate_policy["mask_gate"]["callers"], "mind": "secure_only"}}
    login = clean(ax_view={**CLEAN_VIEW, "elements": [{"id": "e2", "secure": True}]})
    verdict = fg.evaluate_frame_egress("mind", login)
    assert (verdict.profile, verdict.reason, verdict.evaluated_checks) == (
        "secure_only", fg.Reason.SECURE_TEXT_FIELD, ("any_secure_field",))


# ------------------------------------------------------------------ what a verdict may say
def test_a_verdict_never_carries_a_title_a_label_or_a_value():
    view = {"ok": True, "truncated": False, "window": "Bank - Statement 4411",
            "elements": [{"id": "e1", "label": "Card 4111 1111 1111 1111", "value": "hunter2", "secure": True}]}
    verdict = fg.evaluate_frame_egress("vision_sensor", clean(ax_view=view, bundle_id="com.bank.app"))
    said = repr(verdict) + verdict.detail
    for private in ("Bank", "4411", "4111", "hunter2", "com.bank.app"):
        assert private not in said
    assert verdict.reason in set(fg.Reason) and {r.value for r in fg.Reason} == {
        "allowed", "tainted_field_visible", "ax_unavailable", "secure_text_field", "secure_input_active",
        "sensitive_app_class", "toctou_frame_changed", "ocr_secret_detected", "window_not_shown", "window_covered",
        "not_painted_first", "policy_unreadable"}


def test_its_public_names_are_exactly_what_it_exports():
    assert set(fg.__all__) == {"CHECKS", "FrameFacts", "MaskGateVerdict", "PicturesWithheld", "Reason",
                               "evaluate_frame_egress", "evaluate_payload_egress", "profile_of",
                               "require_payload_egress"}
    assert all(hasattr(fg, name) for name in fg.__all__)


# ------------------------------------------------------------------ both callers, one function
def _calls(path: str, name: str):
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and getattr(n.func, "id", getattr(n.func, "attr", None)) == name]


def test_the_mind_and_the_sensor_ask_the_same_function_each_as_itself():
    from backend.vision import ghost_observation, local_vision_client
    mind = _calls("backend/vision/local_vision_client.py", "evaluate_frame_egress")
    sensor = _calls("backend/vision/ghost_observation.py", "evaluate_frame_egress")
    assert len(mind) == 1 and ast.unparse(mind[0].args[0]) == "MIND_CALLER"
    assert len(sensor) == 1 and ast.unparse(sensor[0].args[0]) == "CALLER"
    assert local_vision_client.MIND_CALLER == "mind" and ghost_observation.CALLER == "vision_sensor"
    for path in ("backend/vision/local_vision_client.py", "backend/vision/ghost_observation.py"):
        assert not _calls(path, "frames_leave_unmasked"), f"{path} asks the vault around the gate"


def test_the_mind_withholds_through_the_gate_with_its_words_unchanged(monkeypatch):
    from backend.core import tainted_fields
    from backend.core.secret_vault import frames_leave_unmasked
    from backend.vision.local_vision_client import LocalVisionClient
    monkeypatch.setattr(LocalVisionClient, "enabled", property(lambda self: True))
    monkeypatch.setattr(LocalVisionClient, "model", property(lambda self: "m"))
    client = LocalVisionClient.__new__(LocalVisionClient)
    tainted_fields.taint("p1", 812, 4411)
    answer = asyncio.run(client.chat([{"role": "user", "content": "look"}]))
    assert answer.ok is False and answer.error == f"withheld: {frames_leave_unmasked(None)}"
    monkeypatch.setattr(policy_file, "section", lambda name: {} if name == "vision_egress" else {})
    answer = asyncio.run(client.chat([{"role": "user", "content": "look"}]))
    assert answer.ok is False and answer.error == "withheld: the screen policy cannot be read"


# ------------------------------------------------------------------ the records and the words
def test_the_facts_the_verdict_and_the_gate_cannot_be_changed_once_made():
    import dataclasses
    verdict = fg.evaluate_frame_egress("vision_sensor", clean())
    gate = fg._gate()
    for record, name in ((clean(), "bundle_id"), (verdict, "allowed"), (gate, "default_profile")):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(record, name, None)


def test_two_verdicts_are_the_same_whatever_their_sentence():
    a = fg.MaskGateVerdict(False, fg.Reason.TOCTOU, "c", "strict", ("t",), "one way of saying it")
    b = fg.MaskGateVerdict(False, fg.Reason.TOCTOU, "c", "strict", ("t",), "another")
    assert a == b


@pytest.mark.parametrize("changes, detail", [
    ({"ax_view": None}, "the window's controls could not be read in full"),
    ({"ax_view": {**CLEAN_VIEW, "elements": [{"id": "e2", "secure": True}]}}, "a password field is on screen"),
    ({"secure_input": types.SimpleNamespace(enabled=True)}, "the keyboard is in secure entry"),
    ({"secure_input": types.SimpleNamespace(enabled=None)}, "whether the keyboard is in secure entry cannot be told"),
    ({"bundle_id": None}, "the window's app cannot be told"),
    ({"bundle_id": "com.1password.x"}, "the window belongs to a protected app"),
    ({"mark_after": (9, 9)}, "the picture changed while it was being checked"),
])
def test_each_refusal_says_it_in_one_plain_sentence(changes, detail):
    assert fg.evaluate_frame_egress("vision_sensor", clean(**changes)).detail == detail


def test_a_check_that_cannot_be_made_says_so(monkeypatch):
    monkeypatch.setitem(fg.CHECKS, "tainted_fields", lambda facts, gate: 1 / 0)
    assert fg.evaluate_frame_egress("mind", clean(images=[])).detail == "the picture could not be checked"


@pytest.mark.parametrize("broken, said", [
    (None, "vision_egress.mask_gate is not in the policy"),
    ({"profiles": {}}, "mask_gate.profiles is missing"),
    ({"profiles": {"s": ["tainted_fields"]}, "callers": {"mind": "x"}},
     "mask_gate.callers names a profile that is not declared"),
    ({"profiles": {"s": ["tainted_fields"]}, "callers": {}, "default_unknown_caller": "x"},
     "mask_gate.default_unknown_caller is not a declared profile"),
    ({"profiles": {"s": ["tainted_fields"]}, "callers": {}, "default_unknown_caller": "s"},
     "sensitive_app_classes is not a list of names"),
])
def test_a_broken_policy_says_what_is_wrong_with_it(gate_policy, broken, said):
    gate_policy["mask_gate"] = broken
    with pytest.raises(fg._Unreadable, match=f"^{said}$"):
        fg._gate()
