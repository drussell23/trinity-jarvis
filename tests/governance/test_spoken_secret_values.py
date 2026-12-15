"""Secrets said in WORDS, under every cue that can name one (spoken_secrets, rules 4).

"The door code is Blue Harbor", "my PIN is Silver Moon", a safe's
combination, a recovery phrase, a security answer: before rules 4 every one
of them was kept whole in memory, the logs and every model call, because a
code cue named only digits (measured 2026-11-25 on main). The cue words, the
benign lists and each class's bound are the policy's (egress.spoken_secrets),
and a policy that cannot be read fails CLOSED.

Every value here is made up.
"""
from __future__ import annotations

import pytest

from backend.core.ouroboros.governance import egress_redactor as er
from backend.core.ouroboros.governance import spoken_secrets as ss
from backend.core.ouroboros.governance.egress_redactor import REDACTED as R


def said(text, known=frozenset()):
    return er.redact_text(text, spoken=True, known=known)[0]


def kinds(text):
    return [s.kind for s in ss.spans(text)]


def with_policy(monkeypatch, **changes):
    from backend.core import policy_file
    real = policy_file.section

    def section(name):
        got = real(name)
        if name == "egress":
            got = dict(got, spoken_secrets=dict(got["spoken_secrets"], **changes))
        return got
    monkeypatch.setattr(policy_file, "section", section)


def without_policy(monkeypatch, value):
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name: ({} if value is None else {"spoken_secrets": value}) if name == "egress"
                        else real(name))


# ------------------------------------------------------------------ what goes
@pytest.mark.parametrize("text, kept, kind", [
    # compact secrets in words
    ("The door code is Blue Harbor.", f"The door code is {R}.", ss.CODE),
    ("My PIN is Silver Moon.", f"My PIN is {R}.", ss.CODE),
    ("The PIN for my card is Silver Moon.", f"The PIN for my card is {R}.", ss.CODE),
    ("The alarm code is Red Fox.", f"The alarm code is {R}.", ss.CODE),
    ("Let me give you the code: Maple Leaf.", f"Let me give you the code: {R}.", ss.CODE),
    ("The code is Red Fox.", f"The code is {R}.", ss.CODE),
    ("The code is red.", f"The code is {R}.", ss.CODE),                        # bare: fail closed
    ("Use passcode Ocean Blue.", f"Use passcode {R}.", ss.CODE),               # an entry verb links it
    ("enter the code Silver Moon", f"enter the code {R}", ss.CODE),
    ("My passkey is Orange River.", f"My passkey is {R}.", ss.CODE),
    ("the pass key is Orange River", f"the pass key is {R}", ss.CODE),
    ("The secret word is Bluebird.", f"The secret word is {R}.", ss.CODE),
    ("Our safe word is pineapple.", f"Our safe word is {R}.", ss.CODE),
    ("the code word is Nightingale", f"the code word is {R}", ss.CODE),
    ("the passkey's Orange River", f"the passkey's {R}", ss.CODE),             # the possessive links it
    # inverted, and corrected
    ("Blue Harbor is my door code.", f"{R} is my door code.", ss.CODE),
    ("Blue Harbor, that's my door code.", f"{R}, that's my door code.", ss.CODE),
    ("The door code is Blue, sorry, Blue Harbor.", f"The door code is {R}.", ss.CODE),
    ("PIN is four Silver.", f"PIN is {R}.", ss.CODE),                           # one digit word, then words
    # combinations
    ("The combination to the safe is 12 34 56.", f"The combination to the safe is {R}.", ss.COMBINATION),
    ("The lock combination is left 12 right 34, then left 56.", f"The lock combination is {R}.", ss.COMBINATION),
    ("the combo is twelve right thirty four", f"the combo is {R}", ss.COMBINATION),
    # recovery phrases: every word, across commas and pauses
    ("My recovery phrase is apple banana cherry delta.", f"My recovery phrase is {R}.", ss.RECOVERY),
    ("the seed phrase is alpha, bravo, charlie. delta echo. foxtrot", f"the seed phrase is {R}", ss.RECOVERY),
    ("my mnemonic is one two three", f"my mnemonic is {R}", ss.RECOVERY),
    # account-recovery answers
    ("The answer to my security question is Rover.", f"The answer to my security question is {R}.", ss.ANSWER),
    ("My mother's maiden name is Smith.", f"My mother's maiden name is {R}.", ss.ANSWER),
    ("my security answer is Elm Street", f"my security answer is {R}", ss.ANSWER),
    ("Smith is my maiden name.", f"{R} is my maiden name.", ss.ANSWER),
    # passwords, as before
    ("My password is Purple Falcon.", f"My password is {R}.", ss.PASSWORD),
    ("The wifi password is Cedar Lane.", f"The wifi password is {R}.", ss.PASSWORD),
])
def test_a_secret_said_in_words_goes(text, kept, kind):
    out, report = er.redact_text(text, spoken=True)
    assert out == kept and kind in report.kinds


def test_a_recovery_phrase_of_twenty_four_words_loses_every_one_of_them():
    words = ("abandon ability able about above absent absorb abstract absurd abuse access accident account "
             "accuse achieve acid acoustic acquire across act action actor actress actual").split()
    assert len(words) == 24
    spoken = "my recovery phrase is " + ", ".join(words[:12]) + ". " + " ".join(words[12:]) + "."
    out = said(spoken)
    assert out == f"my recovery phrase is {R}." and not any(w in out for w in words)


def test_a_phrase_stops_at_a_line_break_and_its_class_bound():
    assert said("seed phrase: alpha bravo\nnext line stays") == f"seed phrase: {R}\nnext line stays"
    long = "my recovery phrase is " + " ".join(f"w{i}" for i in range(40))
    out = said(long)
    bound = ss._lexicon().max_words[ss.MNEMONIC]
    assert out.startswith(f"my recovery phrase is {R}") and out.split(R)[1].split() == [f"w{i}" for i in range(bound, 40)]


def test_every_class_is_bounded_by_the_policy(monkeypatch):
    classes = {name: {"max_words": 2} for name in ss.CLASSES}
    with_policy(monkeypatch, classes=classes)
    assert said("the door code is one two three four five six") != said("the door code is Blue Harbor Red")
    assert said("the door code is Blue Harbor Red Fox") == f"the door code is {R} Red Fox"
    assert said("my maiden name is Ada Byron King") == f"my maiden name is {R} King"
    assert said("my password is a b c") == f"my password is {R} c"
    assert said("the combination is left 12 right 34") == f"the combination is {R} right 34"   # two words: left, 12


def test_a_number_under_a_code_cue_is_still_read_as_a_number():
    assert said("The code is 4391 for the door.") == f"The code is {R} for the door."
    assert said("Your verification code is 482913.") == f"Your verification code is {R}."
    assert said("the gate code is four eight one five") == f"the gate code is {R}"


# ------------------------------------------------------------------ what stays
@pytest.mark.parametrize("text", [
    # a bare "the code is ..." about software (benign_code_predicates)
    "the code is broken",
    "the code is still failing tests",
    "the code is not compiling",
    "my code is running now",
    "the code is in main.py",
    "the code is clean and merged",
    "the code is for the garage",
    # no value, or no secret
    "Error code is timeout.",
    "the zip code is downtown",
    "The key is under the mat.",
    "code review is done",
    "the combination of factors matters",
    "the combination is unknown to me",                                # a combination has numbers
    "my plan is for tomorrow",
    "Typed your code into the bank's form.",                           # entered straight after: not a value
    "enter the code in the box",
    "the code is 200 and the request still failed",                   # written as a number: judged as one
    "pin it to the board",
    "the security team answered quickly",
    "his name is Smith",
])
def test_words_that_are_no_secret_are_kept(text):
    out, report = er.redact_text(text, spoken=True)
    assert out == text and report.clean


def test_only_the_bare_code_is_carved_out_for_software():
    assert said("the door code is broken") == f"the door code is {R}"
    assert said("my PIN is broken") == f"my PIN is {R}"
    assert said("the passcode is failing") == f"the passcode is {R}"


def test_the_software_carve_out_is_the_policys(monkeypatch):
    from backend.core import policy_file
    predicates = list(policy_file.section("egress")["spoken_secrets"]["benign_code_predicates"])
    assert said("the code is wobbly") == f"the code is {R}"
    with_policy(monkeypatch, benign_code_predicates=predicates + ["wobbly"])
    assert said("the code is wobbly") == "the code is wobbly"
    assert said("the code is really wobbly") == "the code is really wobbly"     # past an adverb


def test_a_value_straight_after_an_entry_verb_never_begins_with_a_function_word(monkeypatch):
    from backend.core import policy_file
    stops = list(policy_file.section("egress")["spoken_secrets"]["value_never_starts_with"])
    assert said("type the code Maple Leaf") == f"type the code {R}"
    with_policy(monkeypatch, value_never_starts_with=stops + ["maple"])
    assert said("type the code Maple Leaf") == "type the code Maple Leaf"


# ------------------------------------------------------------------ said again
def test_a_word_secret_named_once_goes_however_it_is_cased_or_joined():
    named = ss.values("The door code is Blue-Harbor.")
    assert named == frozenset({"blue harbor"})
    out = said("I typed blue harbor, BLUE_HARBOR and Blue Harbor; the harbor stays blue.", named)
    assert out == f"I typed {R}, {R} and {R}; the harbor stays blue."


def test_a_short_secret_word_goes_only_as_a_whole_word():
    named = ss.values("the code is red")
    assert named == frozenset({"red"})
    out = said("Red light. credit, prepared, bored, red.", named)
    assert out == f"{R} light. credit, prepared, bored, {R}."


def test_spoken_digits_and_written_digits_are_one_secret():
    assert ss.values("my code is four two nine one") == frozenset({"4291"})
    assert said("Entered 4291 and 4 2 9 1.", ss.values("my code is four two nine one")) == f"Entered {R} and {R}."
    # Digits said inside a word value are looked for as digits too.
    named = ss.values("my passkey is Tango four two nine one")
    assert named == frozenset({"tango four two nine one", "4291"})
    assert said("Done: 4291.", named) == f"Done: {R}."


def test_values_shorter_than_the_policy_says_are_not_looked_for_again(monkeypatch):
    assert ss.values("the code is ox") == frozenset()                   # two letters
    with_policy(monkeypatch, repeat_min_word_chars=2)
    assert ss.values("the code is ox") == frozenset({"ox"})
    with_policy(monkeypatch, repeat_min_digits=7)
    assert ss.values("my code is 4 2 9 1 8 2") == frozenset()


# ------------------------------------------------------------------ once is enough
@pytest.mark.parametrize("text", [
    "The door code is Blue, sorry, Blue Harbor.",
    "my bank verification code is 7 7 4 1 9 3, type it in",
    "my code is 4 2, wait, 4 3 9 1 8 2",
    "Blue Harbor is my door code. Smith is my maiden name.",
    "the seed phrase is alpha, bravo, charlie. delta echo. foxtrot",
    "The combination is left 12 right 34.",
    "my PIN is Silver Moon and the code is Red Fox",
])
def test_scrubbed_text_is_found_clean(text):
    once = said(text)
    again, report = er.redact_text(once, spoken=True)
    assert again == once and report.clean


# ------------------------------------------------------------------ the policy
def test_the_words_come_from_the_policy_section():
    from backend.core import policy_file
    raw = policy_file.section("egress")["spoken_secrets"]
    lex = ss._lexicon()
    assert lex.code_qualifiers == frozenset(raw["code_qualifiers"])
    assert lex.cue_window == raw["cue_window_words"] == ss.cue_window_words()
    assert ss.spoken_value_words() == raw["classes"]["password"]["max_words"]
    assert {c[2] for c in lex.cues} >= {ss.PASSWORD, ss.CODE, ss.COMBINATION, ss.ANSWER, ss.RECOVERY}
    assert [len(c[0]) for c in lex.cues] == sorted((len(c[0]) for c in lex.cues), reverse=True)  # longest first


def test_the_policy_is_compiled_once_per_change(monkeypatch):
    first = ss._lexicon()
    assert ss._lexicon() is first
    with_policy(monkeypatch, cue_window_words=9)
    second = ss._lexicon()
    assert second is not first and second.cue_window == 9 and ss._lexicon() is second


def test_the_retired_env_knobs_are_gone():
    import inspect
    source = inspect.getsource(ss)
    for name in ("JARVIS_SECRET_CODE_QUALIFIERS", "JARVIS_SECRET_CODE_BENIGN_QUALIFIERS",
                 "JARVIS_SECRET_CUE_WINDOW_WORDS", "JARVIS_SECRET_SPOKEN_VALUE_WORDS", "os.environ"):
        assert name not in source


@pytest.mark.parametrize("broken, why", [
    (None, "not in the policy"),
    ({}, "not in the policy"),
    ("words", "not in the policy"),
])
def test_a_missing_section_fails_closed(monkeypatch, broken, why):
    without_policy(monkeypatch, broken)
    with pytest.raises(ss.SpokenPolicyError, match=why):
        ss.spans("my PIN is Silver Moon")
    out, report = er.redact_text("my PIN is Silver Moon", spoken=True)
    assert out == "" and report.dropped and "SpokenPolicyError" in report.reason


def _broken(**changes):
    from backend.core import policy_file
    raw = dict(policy_file.section("egress")["spoken_secrets"])
    raw.update(changes)
    return raw


@pytest.mark.parametrize("changes, why", [
    ({"classes": {"password": {"max_words": 12}}}, "classes must declare exactly"),
    ({"classes": "x"}, "classes must declare exactly"),
    ({"classes": {**{c: {"max_words": 3} for c in ss.CLASSES}, "extra": {"max_words": 1}}}, "classes must declare"),
    ({"classes": {c: {"max_words": 0} for c in ss.CLASSES}}, "max_words"),
    ({"classes": {c: {"max_words": True} for c in ss.CLASSES}}, "max_words"),
    ({"classes": {c: 3 for c in ss.CLASSES}}, "max_words"),
    ({"cues": []}, "cues must be a non-empty list"),
    ({"cues": "password"}, "cues must be a non-empty list"),
    ({"cues": [{"words": ["password"], "class": "nonsense", "kind": "k"}]}, "needs words, a class and a kind"),
    ({"cues": [{"words": [], "class": "password", "kind": "k"}]}, "needs words"),
    ({"cues": [{"words": ["  "], "class": "password", "kind": "k"}]}, "needs words"),
    ({"cues": [{"words": ["password"], "class": "password", "kind": ""}]}, "needs words"),
    ({"cues": [{"words": ["password"], "class": "password", "kind": 3}]}, "needs words"),
    ({"cues": ["password"]}, "needs words"),
    ({"cue_window_words": -1}, "cue_window_words"),
    ({"cue_window_words": "six"}, "cue_window_words"),
    ({"repeat_min_digits": 0}, "repeat_min_digits"),
    ({"repeat_min_word_chars": 0}, "repeat_min_word_chars"),
    ({"code_qualifiers": []}, "code_qualifiers"),
    ({"code_qualifiers": ["door", True]}, "code_qualifiers"),            # YAML read an unquoted "on" as True
    ({"code_qualifiers": ["door", " "]}, "code_qualifiers"),
    ({"benign_code_qualifiers": None}, "benign_code_qualifiers"),
    ({"benign_code_predicates": "broken"}, "benign_code_predicates"),
    ({"benign_code_adverbs": []}, "benign_code_adverbs"),
    ({"directions": []}, "directions"),
    ({"value_never_starts_with": []}, "value_never_starts_with"),
])
def test_a_malformed_section_fails_closed_everywhere(monkeypatch, changes, why):
    without_policy(monkeypatch, _broken(**changes))
    with pytest.raises(ss.SpokenPolicyError, match=why):
        ss.check_policy()
    with pytest.raises(ss.SpokenPolicyError):
        ss.values("my PIN is Silver Moon")
    assert er.redact_text("my PIN is Silver Moon", spoken=True)[1].dropped
    from backend.core import secret_vault
    with pytest.raises(secret_vault.Unsanitized):
        secret_vault.tokenized("my PIN is Silver Moon")
    from backend.core import voice_memory
    assert voice_memory.scrub("my PIN is Silver Moon") == ("", 1)


def test_a_section_with_an_exact_minimum_is_read(monkeypatch):
    without_policy(monkeypatch, _broken(cue_window_words=0, repeat_min_digits=1, repeat_min_word_chars=1,
                                        classes={c: {"max_words": 1} for c in ss.CLASSES}))
    ss.check_policy()
    assert said("my password is Purple Falcon") == f"my password is {R} Falcon"


# ------------------------------------------------------------------ the seams
def test_screen_text_goes_through_the_same_spoken_tier():
    for text in ("Password: hunter2", "Your code is 482913", "Recovery phrase: apple banana cherry"):
        assert er.redact_shown(text) == er.redact_text(text, spoken=True)
    assert er.redact_shown("Password: hunter2")[0] == f"Password: {R}"
    assert er.redact_shown("Entered 4291", known=frozenset({"4291"}))[0] == f"Entered {R}"
    assert er.redact_shown("x", marker=lambda kind: "[REDACTED:x]") == er.redact_text("x", spoken=True)


def test_the_marker_contract_is_public_and_one():
    assert er.REDACTION_MARKER is er._MARKER
    assert {"REDACTION_MARKER", "redact_shown"} <= set(er.__all__)
    for marker in ("[REDACTED]", "[REDACTED:openai-key]", "[REDACTED_SECRET]"):
        assert er.REDACTION_MARKER.fullmatch(marker)
    assert not er.REDACTION_MARKER.search("[redacted]") and not er.REDACTION_MARKER.search("[REDACTED x]")
    import inspect
    from backend.voice import asr_context
    assert "REDACTION_MARKER" in inspect.getsource(asr_context._clean)
    assert "_MARKER =" not in inspect.getsource(ss)                    # the spoken tier reads the one marker


def test_what_a_marker_holds_is_never_read_as_a_value():
    assert said("my PIN is [REDACTED:pin] and the code is [REDACTED]") == \
        "my PIN is [REDACTED:pin] and the code is [REDACTED]"


def test_the_rules_version_moved_so_kept_files_are_scrubbed_again():
    assert ss.RULES_VERSION == "4"


def test_every_exported_name_is_there():
    assert all(hasattr(ss, name) for name in ss.__all__)
    assert {"COMBINATION", "ANSWER", "RECOVERY", "CLASSES", "SpokenPolicyError", "check_policy"} <= set(ss.__all__)
    assert (ss.COMBINATION, ss.ANSWER, ss.RECOVERY) == ("spoken_combination", "spoken_secret_answer",
                                                         "spoken_recovery_phrase")
    assert ss.CLASSES == ("compact_secret", "directional_sequence", "mnemonic_sequence", "short_answer", "password")


# ------------------------------------------------------------------ edges (pinned by mutation testing)
def test_each_built_in_cue_says_its_own_kind():
    assert kinds("my security code is 123") == [ss.CVV]
    assert kinds("my social security number is 123 45 6789") == [ss.SSN]
    assert kinds("the card number is 4111 1111 1111") == [ss.CARD_SAID]
    assert kinds("my door code is 4815") == [ss.CODE]
    assert said("my social security number is 123 45 6789") == f"my social security number is {R}"


def test_the_compiled_lexicon_and_a_cue_are_fixed():
    import dataclasses
    with pytest.raises(dataclasses.FrozenInstanceError):
        ss._lexicon().cue_window = 99  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        ss._Cue(0, 0, ss.CODE).kind = "x"  # type: ignore[misc]


@pytest.mark.parametrize("text", [
    "Blue [REDACTED], is my door code",                                # answered before the cue
    "my door code is, [REDACTED] Blue",                                # answered after it
    "the door code is sorry.",                                         # a correction alone is no value
    "the combination is left then right.",                             # a combination has numbers
    "the combination is left",
    "enter the code",                                                  # nothing after it
    "enter the code, then press return",                               # not straight after it
])
def test_no_value_where_none_was_said_or_it_was_already_taken(text):
    assert said(text) == text


def test_punctuation_after_the_cue_is_not_part_of_the_secret():
    assert said("The door code is, Blue Harbor.") == f"The door code is, {R}."


def test_an_entry_verb_links_only_within_the_window(monkeypatch):
    with_policy(monkeypatch, cue_window_words=1)
    assert said("enter the code Maple Leaf") == f"enter the code {R}"
    assert said("enter it later, after lunch, the code Maple Leaf") == "enter it later, after lunch, the code Maple Leaf"


def test_the_inverted_reading_stops_at_the_sentence_and_names_by_possessive():
    assert said("Hello there. Blue Harbor is my door code.") == f"Hello there. {R} is my door code."
    assert said("Blue Harbor is the operator's door code") == f"{R} is the operator's door code"


def test_the_inverted_reading_is_bounded_by_its_own_class(monkeypatch):
    classes = {name: {"max_words": 3} for name in ss.CLASSES}
    classes[ss.SHORT_ANSWER] = {"max_words": 1}
    classes[ss.COMPACT] = {"max_words": 2}
    with_policy(monkeypatch, classes=classes)
    assert said("Ada Byron is my maiden name") == f"Ada {R} is my maiden name"
    assert said("Cedar Blue Harbor is my door code") == f"Cedar {R} is my door code"


def test_known_values_shorter_than_the_minimums_are_never_looked_for():
    assert ss.spans("sent 12 and ox", frozenset({"12", "ox"})) == []
    assert [s.kind for s in ss.spans("sent 4291 and oxen", frozenset({"4291", "oxen"}))] == [ss.REPEAT, ss.REPEAT]


def test_a_phrase_stops_at_a_line_break_with_one_word_after_it():
    assert said("seed phrase: alpha bravo\nok") == f"seed phrase: {R}\nok"


def test_a_security_code_in_words_goes_too():
    assert said("my security code is Red Fox") == f"my security code is {R}"
    assert kinds("my security code is Red Fox") == [ss.CVV]


def test_the_ssn_cue_is_both_of_its_words(monkeypatch):
    with_policy(monkeypatch, cue_window_words=1)                       # "number" is the one word between
    assert said("my social security number is 123 45 6789") == f"my social security number is {R}"


def test_an_entry_verb_counts_only_within_the_window_before_the_cue(monkeypatch):
    with_policy(monkeypatch, cue_window_words=1)
    assert said("enter my code Maple") == f"enter my code {R}"
    assert said("enter now my code Maple") == "enter now my code Maple"


def test_one_word_straight_after_an_entry_verbs_cue_is_its_value():
    assert said("enter the code Maple") == f"enter the code {R}"
