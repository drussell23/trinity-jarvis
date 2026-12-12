"""The lines read aloud to calibrate are composed from live authorities: nobody writes them.

2026-11-30: the operator stopped a hand-written prompts file ("is this hardcoded? ... this is not what i want").
Every line now comes from the wake phrases, the declared actions, this Mac's apps and the dictionary.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from backend.voice import asr_bias_tiers as tiers
from backend.voice import calibration_prompts as cp
from tests.voice.bias_support import LEXICON, bias_policy, lexicon  # noqa: F401 -- fixtures

ROOT = Path(__file__).resolve().parents[2]
DECLARED = (("add_event", ("title",), "Add an event to the user's calendar."),
            ("check_app", ("app_name",), "Whether an application is installed on this Mac, and whether it runs"),
            ("find_window", ("app_name",), "Which Space(s) an application's windows are on"),
            ("move_window", ("app_name",), "Move an app's window to another display: one of the user's screens"),
            ("open_app", ("app_name",), "Open something on the user's screen, at once"),
            ("read_page", ("url",), "Read one web page and return its text"),
            ("say", ("text",), "Say it"),
            ("switch_to_app", ("app_name",), "Bring an application to the front (launching it if needed)"),
            ("watch", ("app_name",), "Watch a window on JARVIS's OWN display until it shows what was asked"),
            ("zz_long", (), "one two three four five six seven eight nine ten eleven twelve"))
ARGS = frozenset({"app_name", "app"})


def app(name: str, depth: int = 2, nesting: int = 0) -> Any:
    return SimpleNamespace(name=name, depth=depth, nesting=nesting)


def found(**change: Any) -> Dict[str, Any]:
    return {**cp.policy(), **change}


# ------------------------------------------------------------------ nothing is written by hand

def test_no_file_of_prompts_ships_and_the_modules_hold_no_sentence():
    assert not (ROOT / "backend/voice/wake_calibration_prompts.json").exists()
    for module in ("calibration_prompts.py", "wake_calibration.py"):
        assert "{wake}" not in (ROOT / "backend/voice" / module).read_text()


# ------------------------------------------------------------------ the parts

def test_a_command_is_the_name_of_an_action_that_ends_with_its_app_argument():
    assert cp.slot_words(ARGS) == frozenset({"app"})
    assert cp.command_phrases(DECLARED, ARGS) == ["check", "open", "switch to"]     # shortest first, then by name
    assert cp.command_phrases(DECLARED, frozenset({"url"})) == []                   # no action is named "..._url"
    assert cp.command_phrases((("bring_to_app", ("app",), ""), ("open_app", ("app",), "")), ARGS) == ["open", "bring to"]
    assert cp.command_phrases((("app", ("app",), ""), ("open_app", ("title",), "")), ARGS) == []


def test_ordinary_sentences_are_the_declared_actions_own_summaries():
    got = cp.ordinary_sentences(DECLARED, least=3, most=10, avoid=["jarvis", "calendar"])
    assert got == ["move an app's window to another display",                       # cut at its first clause
                   "open something on the user's screen, at once",
                   "read one web page and return its text",
                   "bring an application to the front"]
    # Left out: those that name what must be avoided ("calendar", "jarvis"); one too short ("say it", and
    # "which space", cut at its bracket); two too long (twelve words).
    assert "whether an application is installed on this mac, and whether it runs" in cp.ordinary_sentences(
        DECLARED, least=3, most=12, avoid=["jarvis", "calendar"])
    assert cp.ordinary_sentences(DECLARED, least=2, most=3, avoid=[]) == ["which space", "say it"]
    assert cp.ordinary_sentences(DECLARED, least=2, most=3, avoid=["space"]) == ["say it"]
    assert cp.ordinary_sentences((("x", (), "Take 2 of them now"),), least=1, most=9, avoid=[]) == []   # not plain words
    twice = (("a", (), "The same thing here"), ("b", (), "the same thing here"))
    assert cp.ordinary_sentences(twice, least=1, most=9, avoid=[]) == ["the same thing here"]


def test_neighbours_are_the_dictionary_words_that_sound_most_like_the_app():
    f = tiers.policy()
    near = cp.neighbours_of("Finder", LEXICON, f, count=3, least_alike=0.6, avoid=[])
    assert len(near) == 3 and set(near) <= {"binder", "kinder", "finer", "funder", "fonder", "minder", "winder",
                                              "hinder", "tinder"}
    assert near == sorted(near, key=lambda w: (-__import__("backend.core.spoken_names", fromlist=["alike"]).alike("finder", w), w))
    assert "note" in cp.neighbours_of("Notes", LEXICON, f, count=20, least_alike=0.0, avoid=[])   # the word it inflects
    assert "note" not in cp.neighbours_of("Note", LEXICON, f, count=20, least_alike=0.0, avoid=[])
    assert cp.neighbours_of("Xcode", LEXICON, f, count=3, least_alike=0.0, avoid=[]) == []         # no ordinary word
    assert cp.neighbours_of("Sublime Text", LEXICON, f, count=3, least_alike=0.0, avoid=[]) == []
    assert cp.neighbours_of("Finder", LEXICON, f, count=0, least_alike=0.0, avoid=[]) == []
    assert cp.neighbours_of("Finder", LEXICON, f, count=9, least_alike=1.01, avoid=[]) == []
    assert "binder" not in cp.neighbours_of("Finder", LEXICON, f, count=9, least_alike=0.0, avoid=["binder"])
    assert cp.neighbours_of("Finder", LEXICON, f, count=9, least_alike=0.0, avoid=[],
                            familiar=lambda w: w in ("finer", "kinder")) == sorted(
        ["finer", "kinder"], key=lambda w: (-__import__("backend.core.spoken_names", fromlist=["alike"]).alike("finder", w), w))


def test_an_app_whose_name_is_no_ordinary_word_has_no_lookalikes():
    words = LEXICON | {"code"}                                           # "xcode" less its x is a word
    assert cp.neighbours_of("Xcode", words, tiers.policy(), count=5, least_alike=0.0, avoid=[]) == []


def test_a_short_neighbour_is_not_a_word_to_read_alone(bias_policy):
    f = tiers.policy()
    words = frozenset({"pale", "pal", "pole", "male"})
    assert "pal" not in cp.neighbours_of("pale", words, f, count=9, least_alike=0.0, avoid=[])


def test_the_apps_in_use_are_calibrated_first_then_the_most_colliding():
    f = tiers.policy()
    installed = [app("Notes"), app("Finder", depth=5), app("Slack"), app("Xcode"), app("Safari"),
                 app("Sublime Text"), app("Helper", nesting=1), app("Pal")]
    want = {"damped": 2, "distinct": 2}
    assert cp.pick_apps(installed, ["Finder", "Xcode"], want, LEXICON, f) == ["Finder", "Notes", "Xcode", "Safari"]
    assert cp.pick_apps(installed, [], want, LEXICON, f) == ["Notes", "Pal", "Safari", "Slack"]
    # Open now though the inventory does not list it; measured by a bench though the rule scores it low.
    assert cp.pick_apps(installed, ["Preview"], {"damped": 1, "distinct": 1}, LEXICON, f,
                        measured=["preview"]) == ["Preview", "Safari"]
    assert cp.pick_apps(installed, [], {"damped": 0, "distinct": 0}, LEXICON, f) == []
    assert "Sublime Text" not in cp.pick_apps(installed, ["Sublime Text"], {"damped": 9, "distinct": 9}, LEXICON, f)
    assert "Helper" not in cp.pick_apps(installed, [], {"damped": 9, "distinct": 9}, LEXICON, f)


# ------------------------------------------------------------------ the lines

def lines(**kw: Any) -> List[cp.Prompt]:
    base = dict(name="JARVIS", wake=["jarvis", "hey jarvis"], apps=["Finder", "Xcode"], damped_apps=["Finder"],
                commands=["check", "open", "switch to"],
                sentences=["one two three four", "five six seven", "eight nine ten eleven twelve"],
                neighbours={"Finder": ["binder", "finer"]}, found=found(carriers_per_position=1))
    return cp.compose(**{**base, **kw})


def test_the_wake_phrases_are_said_at_the_start_at_a_pause_and_at_the_end():
    wake = [p.text for p in lines(sentences=["one two three four", "five six, seven", "eight nine ten, eleven twelve"])
            if p.stratum == cp.STRATUM_WAKE]
    assert wake == ["JARVIS, one two three four", "hey JARVIS, five six, seven",
                    "five six, JARVIS, seven", "eight nine ten, hey JARVIS, eleven twelve",
                    "five six, seven, JARVIS", "eight nine ten, eleven twelve, hey JARVIS"]
    only_end = [p.text for p in lines(found=found(wake_positions=("end",), carriers_per_position=2), wake=["jarvis"])
                if p.stratum == cp.STRATUM_WAKE]
    assert only_end == ["one two three four, JARVIS", "five six seven, JARVIS"]


def test_the_name_is_never_split_into_a_phrase():
    """2026-12-01: "the user's events in a JARVIS span" -- unsayable. Without a pause, no middle line."""
    made = lines(found=found(wake_positions=("middle",)), sentences=["one two three four", "five six seven"])
    assert [p for p in made if p.stratum == cp.STRATUM_WAKE] == []
    assert cp._pause(["a,", "b"]) == 0 and cp._pause(["a", "b,"]) is None and cp._pause([]) is None
    assert cp._pause(["a", "b,", "c,", "d"]) == 1


def test_punctuation_does_not_change_a_lines_id():
    assert cp._id("w", "JARVIS, open it") == cp._id("w", "JARVIS open it")


def test_each_app_is_commanded_and_each_colliding_apps_neighbours_must_come_out_unchanged():
    made = lines(found=found(carriers_per_position=1, commands_per_app=2))
    commands = [(p.text, p.apps, p.role) for p in made if p.stratum == cp.STRATUM_APP]
    assert commands == [("JARVIS check Finder", ("finder",), cp.POSITIVE), ("JARVIS open Finder", ("finder",), cp.POSITIVE),
                        ("JARVIS open Xcode", ("xcode",), cp.POSITIVE), ("JARVIS switch to Xcode", ("xcode",), cp.POSITIVE)]
    hard = [(p.text, p.role) for p in made if p.stratum == cp.STRATUM_ADVERSARIAL]
    assert hard == [("check binder", cp.NEGATIVE), ("open finer", cp.NEGATIVE)]
    ordinary = [p.text for p in made if p.stratum == cp.STRATUM_ORDINARY]
    assert ordinary == ["one two three four", "five six seven", "eight nine ten eleven twelve"]
    assert [p.text for p in lines(found=found(ordinary_sentences=1)) if p.stratum == cp.STRATUM_ORDINARY] == ["one two three four"]
    assert not [p for p in lines(found=found(commands_per_app=0)) if p.stratum == cp.STRATUM_APP]
    assert [p.text for p in lines(commands=[]) if p.stratum == cp.STRATUM_ADVERSARIAL] == ["binder", "finer"]


def test_positives_and_negatives_are_interleaved_and_a_line_is_found_again_by_its_text():
    made = lines()
    assert [p.role for p in made[:4]] == [cp.POSITIVE, cp.NEGATIVE, cp.POSITIVE, cp.NEGATIVE]
    assert len({p.id for p in made}) == len(made)
    again = lines(apps=["Xcode", "Finder"])                                # another order, the same lines
    assert {p.id: p.text for p in made if p.stratum != cp.STRATUM_APP} == {
        p.id: p.text for p in again if p.stratum != cp.STRATUM_APP}
    assert made[0].id.startswith("w-") and len(made[0].id) == 12
    assert all(p.id[0] == {"wake": "w", "app_command": "a", "adversarial": "h", "ordinary": "n"}[p.stratum] for p in made)
    twice = lines(sentences=["one two three four", "One, two three four!"])  # the same words: one line
    assert len([p for p in twice if p.stratum == cp.STRATUM_ORDINARY]) == 1


def test_no_negative_names_an_assistant_or_a_picked_app_and_every_positive_names_the_assistant(lexicon, monkeypatch):
    from backend.voice import app_rescoring
    monkeypatch.setattr(app_rescoring, "declared_actions", lambda: DECLARED)
    made = cp.build(name="JARVIS", wake=["jarvis", "hey jarvis", "karen"], in_use=["Finder"],
                    installed=[app("Finder"), app("Notes"), app("Xcode"), app("Safari")])
    assert {p.stratum for p in made} == {cp.STRATUM_WAKE, cp.STRATUM_APP, cp.STRATUM_ADVERSARIAL, cp.STRATUM_ORDINARY}
    for p in made:
        said = f" {cp._key(p.text)} "
        if p.role == cp.POSITIVE:
            assert " jarvis " in said, p.text
        else:
            assert not any(f" {w} " in said for w in ("jarvis", "karen", "finder", "notes", "xcode", "safari")), p.text
    assert not any("karen" in p.text.lower() for p in made)                # another assistant's phrase is not said
    assert any(p.text == "JARVIS check Finder" for p in made)


def test_only_colliding_apps_get_sentences_that_sound_like_them_and_no_ordinary_line_names_a_picked_one(
        lexicon, monkeypatch):
    from backend.voice import app_rescoring
    declared = DECLARED + (("x1", (), "Bring the finder window forward"), ("x2", (), "Ask jarvis something now"),
                           ("x3", (), "Paint the black fence today"))
    monkeypatch.setattr(app_rescoring, "declared_actions", lambda: declared)
    made = cp.build(name="JARVIS", wake=["jarvis"], in_use=["Finder", "Slack"],
                    installed=[app("Finder"), app("Slack"), app("Xcode")])
    texts = [p.text.lower() for p in made if p.role == cp.NEGATIVE]
    assert not any(t.endswith(" black") for t in texts)                   # Slack does not collide: no "check black"
    assert any(p.stratum == cp.STRATUM_ADVERSARIAL for p in made)         # Finder does
    assert not any("finder window" in t or "ask jarvis" in t for t in texts)
    assert "paint the black fence today" in texts


def test_nothing_to_say_is_refused_not_recorded(lexicon, monkeypatch, bias_policy):
    from backend.voice import app_rescoring
    monkeypatch.setattr(app_rescoring, "declared_actions", lambda: DECLARED)
    with pytest.raises(ValueError, match="no wake phrase names"):
        cp.build(name="JARVIS", wake=["karen"], installed=[], in_use=[])
    monkeypatch.setattr(app_rescoring, "declared_actions", lambda: (("say", ("text",), "Say it"),))
    with pytest.raises(ValueError, match="ordinary sentence"):
        cp.build(name="JARVIS", wake=["jarvis"], installed=[], in_use=[])
    bias_policy.pop("calibration_prompts")
    with pytest.raises(KeyError):
        cp.build(name="JARVIS", wake=["jarvis"], installed=[], in_use=[])


# ------------------------------------------------------------------ the policy, and the system's speller

def test_the_shipped_recipe_holds():
    f = cp.policy()
    assert set(f["wake_positions"]) <= set(cp.POSITIONS) and f["sentence_words"][0] <= f["sentence_words"][1]
    assert f["apps"]["damped"] >= 1 and f["ordinary_sentences"] >= 1


@pytest.mark.parametrize("change", [
    {"wake_positions": []}, {"wake_positions": ["sideways"]}, {"carriers_per_position": 0},
    {"commands_per_app": -1}, {"neighbours_per_app": 1.5}, {"min_neighbour_alike": 1.2}, {"min_neighbour_alike": True},
    {"ordinary_sentences": 0}, {"sentence_words": {"min": 5, "max": 3}}, {"sentence_words": {"min": 0, "max": 3}},
    {"apps": {"damped": -1, "distinct": 1}}, {"apps": {"damped": 1}},
])
def test_a_recipe_that_does_not_hold_is_refused(bias_policy, change):
    bias_policy["calibration_prompts"].update(change)
    with pytest.raises((ValueError, KeyError)):
        cp.policy()


def test_the_systems_speller_says_which_words_are_written_today(monkeypatch):
    import sys
    asked: List[str] = []

    class Checker:
        def checkSpellingOfString_startingAt_(self, word: str, start: int) -> Any:
            asked.append(word)
            return SimpleNamespace(length=0 if word == "black" else len(word))
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(
        NSSpellChecker=SimpleNamespace(sharedSpellChecker=lambda: Checker())))
    written = cp.system_speller()
    assert written is not None and written("black") is True and written("sleck") is False and asked == ["black", "sleck"]
    monkeypatch.setitem(sys.modules, "AppKit", None)                       # no AppKit here
    assert cp.system_speller() is None
