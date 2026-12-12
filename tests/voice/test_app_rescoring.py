"""An app's name the recogniser was unsure of is recovered where a command names an app -- and nowhere else.

2026-11-30 (live): "move the Finder window to your display" came out as "finest", "finance" and "binder".
The contracts, the app list and the dictionary are stand-ins.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import pytest

from backend.voice import app_rescoring as ar
from tests.voice.bias_support import bias_policy  # noqa: F401 -- fixture

APPS = ["finder", "notes", "safari", "xcode"]
ANCHORS = frozenset({"move", "open", "window", "app"})
FUNCTION = frozenset({"the", "to", "your", "a", "me"})


def turn(text: str, unsure: Dict[str, float], alternatives: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
    words = [{"text": t, "confidence": unsure.get(t, 0.95), "mean_confidence": 0.9,
              "alternatives": [{"text": a, "delta_log_prob": -1.0} for a in (alternatives or {}).get(t, [])]}
             for t in text.split()]
    return {"text": text, "utterance_id": "u1",
            "recognition": {"words": words, "confidence": 0.8, "min_word_confidence": min(w["confidence"] for w in words)}}


def apply(payload: Dict[str, Any], apps: List[str] = APPS) -> Dict[str, Any]:
    return ar.apply(payload, names=lambda: apps, anchor_words=lambda arguments: ANCHORS)


@pytest.fixture(autouse=True)
def function_words(monkeypatch):
    from backend.core import spoken_names
    monkeypatch.setattr(spoken_names, "function_words", lambda: FUNCTION)


def test_the_live_mishearings_after_a_command_word_are_read_as_the_app(caplog):
    caplog.set_level(logging.INFO, logger="JARVIS.AppRescoring")
    for heard in ("finest", "finance", "binder"):
        out = apply(turn(f"move {heard} to your display", {heard: 0.3}))
        assert out["text"] == "move finder to your display", heard
        word = out["recognition"]["words"][1]
        assert word["text"] == "finder" and word["alternatives"][0] == {"text": heard, "delta_log_prob": 0.0}
        assert out["rescored"][0] == {**out["rescored"][0], "index": 1, "heard": heard, "as": "finder", "anchor": "move"}
    assert caplog.text.count("read as the app 'finder'") == 3


def test_the_same_words_with_no_command_beside_them_are_left_alone():
    payload = turn("that's the finest finance report", {"finest": 0.2, "finance": 0.2})
    assert apply(payload) is payload


def test_a_word_the_recogniser_was_sure_of_is_never_changed(bias_policy):
    payload = turn("move finest to your display", {})
    assert apply(payload) is payload
    at_bound = turn("move finest to your display", {"finest": bias_policy["rescoring"]["max_confidence"]})
    assert apply(at_bound)["text"] == "move finder to your display"          # at the bound is unsure
    above = turn("move finest to your display", {"finest": bias_policy["rescoring"]["max_confidence"] + 0.01})
    assert apply(above) is above


def test_the_window_is_counted_in_words_on_both_sides(bias_policy):
    bias_policy["rescoring"]["window_words"] = 2
    assert apply(turn("bring back the finest window", {"finest": 0.3}))["text"] == "bring back the finder window"
    assert apply(turn("finest is what i want to open", {"finest": 0.3}))["text"].startswith("finest")   # six away
    two = turn("open the finest", {"finest": 0.3})
    assert apply(two)["text"] == "open the finder"
    bias_policy["rescoring"]["window_words"] = 1
    assert apply(two) is two                                                 # two words away is past one


def test_an_anchor_a_function_word_and_an_apps_own_name_are_never_rescored():
    assert apply(turn("open window", {"window": 0.1}))["text"] == "open window"
    assert apply(turn("open the", {"the": 0.1}))["text"] == "open the"
    assert apply(turn("open notes", {"notes": 0.1})) .get("rescored") is None
    unsure_anchor = turn("moves finder", {"moves": 0.1})                    # no anchor left beside it
    assert apply(unsure_anchor) is unsure_anchor


def test_an_anchor_or_a_function_word_that_sounds_like_an_app_is_still_not_one():
    assert apply(turn("open window", {"open": 0.1}), ["opener"])["text"] == "open window"
    assert apply(turn("open the", {"the": 0.1}), ["then"])["text"] == "open the"


def test_a_word_with_no_command_beside_it_is_never_judged(bias_policy):
    from backend.voice.recognition import Word
    words = [Word("that's", 0.9, 0.9), Word("finest", 0.1, 0.1), Word("report", 0.9, 0.9)]
    assert ar.rescored(words, names=APPS, anchor_words=ANCHORS, function=FUNCTION, found=ar.policy()) == []


def test_an_anchor_at_the_far_edge_of_the_window_counts(bias_policy):
    bias_policy["rescoring"]["window_words"] = 2
    assert apply(turn("finest is window", {"finest": 0.3}))["text"] == "finder is window"


def test_words_that_do_not_line_up_with_the_text_are_not_guessed_at():
    payload = turn("open finest", {"finest": 0.2})
    payload["text"] = "please open finest now"
    assert apply(payload) is payload


def test_only_one_app_may_sound_like_it(bias_policy):
    apps = ["finder", "binder"]                                            # "kinder" is as near to both
    payload = turn("open kinder", {"kinder": 0.2})
    assert apply(payload, apps) is payload
    assert apply(turn("open kinder", {"kinder": 0.2}), ["finder"])["text"] == "open finder"
    bias_policy["rescoring"]["min_margin"] = 0.0
    assert apply(turn("open kinder", {"kinder": 0.2}), apps)["text"] in ("open finder", "open binder")


def test_it_must_sound_enough_like_the_app(bias_policy):
    far = turn("open tomorrow", {"tomorrow": 0.2})
    assert apply(far) is far
    bias_policy["rescoring"]["min_alike"] = 0.99
    near = turn("move finest to your display", {"finest": 0.2})
    assert apply(near) is near
    assert apply(turn("open nodes", {"nodes": 0.2}))["text"] == "open notes"   # the same sound: 1.0


def test_the_recognisers_own_runner_up_naming_the_app_settles_it():
    payload = turn("open tomorrow", {"tomorrow": 0.2}, {"tomorrow": ["Safari"]})
    out = apply(payload)
    assert out["text"] == "open safari" and out["rescored"][0]["alike"] == 1.0
    assert payload["text"] == "open tomorrow" and payload["recognition"]["words"][1]["text"] == "tomorrow"   # not modified


def test_several_words_of_one_turn_are_each_judged():
    out = apply(turn("open nodes and move finest", {"nodes": 0.2, "finest": 0.2}))
    assert out["text"] == "open notes and move finder" and [c["index"] for c in out["rescored"]] == [1, 4]


@pytest.mark.parametrize("payload", [
    {"text": "open finest"},                                                # no word evidence
    {"text": "open the finest", "recognition": {"words": [{"text": "open", "confidence": 0.9, "mean_confidence": 0.9}],
                                                "confidence": 0.9, "min_word_confidence": 0.9}},   # does not line up
    None, "open finest", {"text": "", "recognition": {"words": [], "confidence": 1, "min_word_confidence": 1}},
])
def test_a_turn_that_cannot_be_read_is_returned_as_it_came(payload):
    assert apply(payload) is payload


def test_with_no_apps_or_no_policy_nothing_is_rescored(bias_policy, caplog):
    payload = turn("open finest", {"finest": 0.2})
    assert apply(payload, []) is payload
    bias_policy["rescoring"]["window_words"] = 0
    ar._said.clear()
    caplog.set_level(logging.WARNING, logger="JARVIS.AppRescoring")
    assert apply(payload) is payload and apply(payload) is payload
    assert caplog.text.count("no word is rescored") == 1


def test_a_fault_inside_never_breaks_the_turn():
    def boom() -> List[str]:
        raise RuntimeError("no registry")
    payload = turn("open finest", {"finest": 0.2})
    assert ar.apply(payload, names=boom, anchor_words=lambda a: ANCHORS) is payload


@pytest.mark.parametrize("change", [
    {"max_confidence": 1.5}, {"min_alike": -0.1}, {"min_margin": "x"}, {"window_words": 1.5}, {"window_words": True},
    {"arguments": []}, {"min_anchor_letters": 0}, {"min_anchor_letters": 2.0},
])
def test_a_rescoring_policy_that_does_not_hold_is_refused(bias_policy, change):
    bias_policy["rescoring"].update(change)
    with pytest.raises(ValueError):
        ar.policy()


# ------------------------------------------------------------------ the anchors come from the live contracts

DECLARED = (("check_app", ("app_name",), "Whether an application is installed."),
            ("is_running", ("app_name",), "Whether it runs."),
            ("move_window", ("app_name", "display"), "Move a window."),
            ("read_mail", ("account",), "Read the newest mail."),
            ("switch_to_app", ("app",), "Bring an app forward."))


def test_anchors_are_the_words_of_the_actions_that_take_an_app(monkeypatch):
    monkeypatch.setattr(ar, "declared_actions", lambda: DECLARED)
    words = ar.anchors(frozenset({"app_name", "app"}), 3)
    assert words == frozenset({"check", "app", "running", "move", "window", "switch"})   # "is" and "to": too short
    assert "is" in ar.anchors(frozenset({"app_name", "app"}), 2)             # two letters, when the policy allows them
    assert "to" not in ar.anchors(frozenset({"app_name", "app"}), 1)         # a function word, at any length
    assert ar.anchors(frozenset({"account"}), 3) == frozenset({"read", "mail"})
    assert ar.anchors(frozenset({"nothing"}), 1) == frozenset()


def test_a_function_word_is_never_an_anchor(monkeypatch):
    monkeypatch.setattr(ar, "declared_actions", lambda: (("show_me_the_app", ("app",), ""),))
    assert ar.anchors(frozenset({"app"}), 1) == frozenset({"show", "app"})   # "me" and "the" hold a sentence together


def test_the_live_contracts_declare_actions_that_take_an_app():
    declared = ar.declared_actions()
    names = [name for name, _takes, _summary in declared]
    assert names == sorted(names) and len(set(names)) == len(names)
    taking = {name for name, takes, _ in declared if "app_name" in takes}
    assert {"open_app", "move_window"} <= taking
    found = ar.policy()
    assert {"open", "move", "window"} <= ar.anchors(found["arguments"], found["min_anchor_letters"])


def test_the_apps_are_the_recognisers_whole_vocabulary_of_single_words(monkeypatch):
    from backend.voice import asr_context
    monkeypatch.setattr(asr_context, "current_phrases", lambda: ["jarvis", "google chrome", "finder"])
    assert ar.app_names() == ["jarvis", "finder"]
