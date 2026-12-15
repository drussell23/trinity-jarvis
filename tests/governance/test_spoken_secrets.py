"""Secrets as people SAY them: the spoken tier of the one redactor.

``redact_text`` kept a verification code, a password, a PIN, a card number
and a Social Security number exactly as said (measured 2026-11-22): it was
built for code, and nothing said aloud has the shape of an API key. These
tests hold both halves of what the spoken tier owes: what it must take out,
however the recogniser spelled it, and the ordinary numbers it must leave.
"""
from __future__ import annotations

import pytest

from backend.core.ouroboros.governance import egress_redactor as er
from backend.core.ouroboros.governance import spoken_secrets as ss
from tests.support import fake_credentials as fake

R = er.REDACTED
#: The published test card (passes Luhn, begins with a bank's identifier).
CARD = "4111" + " 1111" * 3
CARD_WORDS = "four one one one, " + ", ".join(["one one one one"] * 3)


def said(text: str) -> str:
    out, report = er.redact_text(text, spoken=True)
    assert not report.dropped
    return out


def kinds(text: str):
    return sorted(set(er.redact_text(text, spoken=True)[1].kinds))


# ------------------------------------------------------------------ what must go
@pytest.mark.parametrize("text, expected", [
    # a code, however the digits were written
    ("my verification code is 482913", f"my verification code is {R}"),
    ("the one time code is 0 4 7 7 1 2", f"the one time code is {R}"),
    ("the one-time code is 0-4-7-7-1-2", f"the one-time code is {R}"),
    ("my code is four three nine one eight two", f"my code is {R}"),
    ("your login code: 4, 3, 9, 1, 8, 2", f"your login code: {R}"),
    ("the security code is forty two nineteen", f"the security code is {R}"),
    ("my pin is double four oh one", f"my pin is {R}"),
    ("the passcode is triple seven nine", f"the passcode is {R}"),
    ("my PIN number is four to nine one", f"my PIN number is {R}"),       # "to" between digits is a two
    ("enter the passcode 4391", f"enter the passcode {R}"),
    ("the OTP is 9 9 0 1 2 3", f"the OTP is {R}"),
    ("the garage code is 2468", f"the garage code is {R}"),
    ("the code they just texted me is 439182", f"the code they just texted me is {R}"),
    # the number first
    ("439182 is my verification code", f"{R} is my verification code"),
    ("four three nine one, that's the door code", f"{R}, that's the door code"),
    # a correction is the same secret said again: both halves go
    ("my code is 4 2, wait, 4 3 9 1 8 2", f"my code is {R}, wait, {R}"),
    ("the pin is 43. No, sorry, I mean 4391", f"the pin is {R}. No, sorry, I mean {R}"),
    # numbers a bank or a state issued
    ("my social is 123-45-6789", f"my social is {R}"),
    ("my social security number is one two three, four five, six seven eight nine",
     f"my social security number is {R}"),
    ("the last four of my SSN is 6789", f"the last four of my SSN is {R}"),
    ("the cvv is 123", f"the cvv is {R}"),
    ("routing number 021000021 and account number is 000123456789",
     f"routing number {R} and account number is {R}"),
    ("my bank account number is 0 0 0 1 2 3 4 5 6", f"my bank account number is {R}"),
    ("passcode: 4391", f"passcode: {R}"),
    ("password = tangerine44", f"password = {R}"),
    ("my card number is 5500 0000 0000 0005", f"my card number is {R}"),   # a card that fails Luhn: the cue names it
    # words, not digits
    ("my password is hunter2", f"my password is {R}"),
    ("my wifi password is BlueHorse!42. See you at nine.", f"my wifi password is {R}. See you at nine."),
    ("change my password to correct horse battery staple", f"change my password to {R}"),
    ("the passphrase: open sesame nine", f"the passphrase: {R}"),
    ("the password's tangerine44", f"the password's {R}"),
    ("my pass word is tangerine44", f"my pass word is {R}"),
    ("my password is hunter, no wait, hunter2", f"my password is {R}"),
    # a code the speaker frames as theirs, whatever kind they call it (2026-11-23, live: "my test code is ...")
    ("my test code is four eight one five nine two", f"my test code is {R}"),
    ("jarvis is my test code is four hundred and a one thousand five hundred and ninety nine tip",
     f"jarvis is my test code is {R} tip"),                            # as the recogniser wrote it, live
    ("no drivers my test code is four hundred and eighty one nine two", f"no drivers my test code is {R}"),
    ("The operator's test code is forty eight fifteen ninety two", f"The operator's test code is {R}"),
    ("the cabin code is 2468", f"the cabin code is {R}"),
    ("our new studio code is 4 8 1 5", f"our new studio code is {R}"),
    ("enter lobby code 4815 now", f"enter lobby code {R} now"),
    ("type the boathouse code 4815", f"type the boathouse code {R}"),
    ("4815 is my test code", f"{R} is my test code"),
    ("my test-code is 4815", f"my test-code is {R}"),                 # the kind joined to it, as some recognisers write
    ("my 2024 code is 4815", f"my 2024 code is {R}"),                 # whatever stands before it, it is theirs
    ("four eight one five, that's the shed code", f"{R}, that's the shed code"),
    # a digit the recogniser wrote as the word it sounds like, at the EDGE of the number (2026-11-23, live)
    ("eight drivers remember that my test code is for eight one five nine continuing",
     f"eight drivers remember that my test code is {R} continuing"),
    ("my test code is for eight one five", f"my test code is {R}"),         # four digits only WITH the "for"
    ("my code is to four one nine", f"my code is {R}"),
    ("my pin is won to three for", f"my pin is {R}"),
    ("the door code is oh for eight one", f"the door code is {R}"),
    ("my pin is ate one five for.", f"my pin is {R}."),                    # after the number, at the sentence's end
    ("enter the passcode for eight one five", f"enter the passcode {R}"),
    ("for eight one five nine is my test code", f"{R} is my test code"),
    # a cardinal is one number: nothing of it is left behind
    ("my code is four hundred and eighty one nine two", f"my code is {R}"),
    ("the door code is two thousand twenty four", f"the door code is {R}"),
    ("my pin is nineteen hundred and eighty four", f"my pin is {R}"),
])
def test_a_secret_said_aloud_is_taken_out(text, expected):
    assert said(text) == expected


@pytest.mark.parametrize("text", [
    f"pay with {CARD}", f"pay with {CARD_WORDS}", f"it's {CARD} expiring 12 27",
    f"read it back: {CARD} 12 27",                                    # the expiry said straight after
    "the number is 3782 822463 10005",                                 # fifteen digits
])
def test_a_payment_card_needs_no_cue(text):
    out = said(text)
    assert "1111" not in out and "822463" not in out and R in out
    assert kinds(text) == [ss.CARD]


def test_a_card_read_with_its_expiry_loses_only_the_card():
    assert said(f"read it back: {CARD} 12 27") == f"read it back: {R} 12 27"


def _luhn_completed(prefix: str) -> str:
    """*prefix* and the one digit that makes the whole pass the Luhn check."""
    return next(prefix + d for d in "0123456789" if ss._luhn(prefix + d))


def test_digits_that_pass_the_card_check_but_are_not_written_as_a_card_are_left():
    """Both shapes were taken for cards in a real memory file (2026-11-22): a
    duration with a long fraction, and a number in groups no card is in."""
    number = _luhn_completed("412345678901234")                        # sixteen digits, a bank's identifier, Luhn-valid
    assert ss._is_card(number)
    assert said(f"the number {number}") == f"the number {R}"           # unbroken: a card
    assert said(".".join(number[i:i + 4] for i in range(0, 16, 4))) == R   # in fours, written with dots: a card
    for not_a_card in (f'"duration_s": 0.{number}, "ok": true',                             # the fraction of a decimal
                       f'"duration_s": 12.{number}',
                       f"it is {number}.5 exactly", f"at 10.0.0.1:{number}", f"on 11/{number}",
                       f'"execution_time_ms": {number[:4]}.{number[4:]}, "ok": true',
                       f"took {number[:4]}.{number[4:]} ms",
                       f"{number[:3]} {number[3:6]} {number[6:10]} {number[10:]}",        # 3-3-4-6
                       f"at {number[:2]}:{number[2:4]}:{number[4:]}",
                       f"{number[:8]}/{number[8:]}"):
        out, report = er.redact_text(not_a_card, spoken=True)
        assert out == not_a_card and report.clean, not_a_card
    for first in "1789":                                               # no bank card begins with these
        other = _luhn_completed(first + "12345678901234")
        assert ss._luhn(other) and er.redact_text(f"the number {other}", spoken=True)[1].clean
    fourteen = _luhn_completed("3056930902590")                        # a fourteen-digit card, in its own groups
    assert said(f"{fourteen[:4]} {fourteen[4:10]} {fourteen[10:]}") == R
    assert said(f"{fourteen[:3]} {fourteen[3:6]} {fourteen[6:10]} {fourteen[10:]}") != R   # 3-3-4-4: a phone number and a year


# ------------------------------------------------------------------ what must stay
@pytest.mark.parametrize("text", [
    "my flight number is 4391 and it leaves at 9:30",
    "zip code 94103 and area code 415",
    "the gate code changed on 11/22",
    "my verification code expired, call 555 0123",
    "the code is on the fridge at 4391 Elm Street",
    "it cost $1,234.56 on 11/22/2026",
    "the score was 110 to 98 after four quarters",
    "I live at 1600 Pennsylvania Avenue, apartment 4391",
    "error code 40401 on line 220",
    "promo code 2024 saves ten dollars",
    "use color code 4391 for the trim",
    # a kind of code that is never a credential, however it is framed
    "my zip code is 94103",
    "the area code is 4155",
    "our postal code is 90210 and the country code is 0044",
    "the error code is 40401",
    "the status code was 5003 and the exit code is 1377",
    "my promo code is 2024",
    "the coupon code is 123456 and the discount code is 654321",
    "my referral code is 778899",
    "the airport code is 1234 and the IATA code is 5678",
    "the hex code is 336699 and the colour code is 4391",
    "the dress code is 1920s formal",
    "the source code 2024 edition",
    # a <word> code nobody frames as theirs, and a field's name
    "test code 4815 passed",
    "cabin code 2468 is the model number",
    "ran with sample code 12345 in the loop",
    '{"sample_code": 12345, "the_test_code": 67890}',
    "press enter\nlobby code 4815 is on the sign",                    # a verb on the line before frames nothing
    # a word that sounds like a digit is a word unless a number stands directly against it, under a cue
    "my plan is for tomorrow",
    "my code is for the garage",
    "my code is for my eyes only 4391",
    "I ate one pie for lunch and won two games",
    "it is for eight people at four",                                 # no cue: nothing is a secret here
    # a cardinal that is only a number
    "I have four hundred and five people and a one bedroom flat",
    "two thousand twenty four was the year",
    "it holds one thousand five hundred and ninety nine songs",
    "I forgot my password",
    "what is my password",
    "reset the password for the router",
    "pin it to the board at 2024",
    "connect pin 13 to ground",
    "tracking number 9400111899223344556677",
    "my phone number is 415 555 0123",
    "order 1234567890123 shipped",                                    # thirteen digits, not a card
    "the population is 4539000000000000",                             # sixteen digits, fails Luhn
    "there are 9111111111111111 of them",                             # passes no bank's identifier
    "I ran 26.2 miles in 3:45:10",
    "call me at four one five, five five five, oh one two three",
    "the meeting is at two for four people",
    "I won one game and ate two pies",
    "set a timer for 45 minutes",
    "the bearer of bad news arrived",
    "the code review found three bugs in 2 files",
    "the code is 200 and the request still failed",                  # three digits: no code is that short
    "my pin has 4 digits and the door code has 6",
    "4391 people entered the passcode",                               # a number before a cue, and no "is" between
    "2024 was the year I changed my pin",
    # what a tool says, kept as an action's outcome: found in real logs before these were rules
    "handed into routing layer at http://10.128.0.14:8000",
    "GCP readiness signalled for routing: 10.128.0.14:8000",
    "the bank account was opened in 2019",
    '{"message": "loaded the password from the keychain", "pid": 43915}',
    '{"message": "passcode accepted", "elapsed_ms": 43915}',
    "password rotation policy, days: 90",
    "numpy 2.1.3, soxr, webrtcvad, Pillow 11.0.0, cv2 4.10.0",        # OpenCV and its version (a real boot line)
])
def test_an_ordinary_number_is_left_as_it_was_said(text):
    out, report = er.redact_text(text, spoken=True)
    assert out == text and report.clean


def with_policy(monkeypatch, **changes):
    """The policy's egress.spoken_secrets with *changes* (the file untouched)."""
    from backend.core import policy_file
    real = policy_file.section

    def section(name):
        got = real(name)
        if name == "egress":
            got = dict(got, spoken_secrets=dict(got["spoken_secrets"], **changes))
        return got
    monkeypatch.setattr(policy_file, "section", section)


def policy_list(key):
    from backend.core import policy_file
    return list(policy_file.section("egress")["spoken_secrets"][key])


@pytest.mark.parametrize("text", [
    # Named as a secret, and what follows is not one -- redacted anyway: a PIN, a passcode or a
    # qualified code is FAIL CLOSED (operator decision 2026-11-25); only the bare "the code is
    # <software state or place>" is carved out (benign_code_predicates).
    "the passcode is too long",
    "my pin is to be changed at 4391 Elm",
    "my pin number is on the card in my wallet",
    "Room 4391, the door code is on the frame",
])
def test_a_named_secret_is_fail_closed_even_when_what_follows_is_no_value(text):
    out, report = er.redact_text(text, spoken=True)
    assert out != text and not report.clean and R in out


def test_a_word_before_code_that_names_nothing_secret_can_be_taught(monkeypatch):
    # Nobody frames it as theirs: an unknown kind of code is left alone...
    assert said("cabin code 2468") == "cabin code 2468"
    with_policy(monkeypatch, code_qualifiers=policy_list("code_qualifiers") + ["cabin", "boathouse"])
    assert said("cabin code 2468") == f"cabin code {R}"            # ...until the policy names it a secret one


def test_a_framed_code_is_a_secret_unless_its_kind_is_taught_as_one_that_never_is(monkeypatch):
    assert said("my shelf code is 2468") == f"my shelf code is {R}"   # fail closed: the open class is the secret one
    with_policy(monkeypatch, benign_code_qualifiers=policy_list("benign_code_qualifiers") + ["shelf", "aisle"])
    assert said("my shelf code is 2468") == "my shelf code is 2468"
    assert said("the aisle code is 1234 and my test code is 4815") == f"the aisle code is 1234 and my test code is {R}"
    # A kind named on the line before frames nothing on this one: "code is ..." there is the bare cue it always was.
    assert said("enter the shelf\ncode is 2468") == f"enter the shelf\ncode is {R}"
    # A word on both lists is a secret: naming "gate" benign does not open the gate.
    with_policy(monkeypatch, benign_code_qualifiers=policy_list("benign_code_qualifiers") + ["gate"])
    assert said("the gate code is 2468") == f"the gate code is {R}"


def test_a_framed_code_named_once_is_a_secret_wherever_it_is_said_again():
    named = ss.values("my test code is four hundred and eighty one nine two")
    assert named == frozenset({"48192"})
    out, _ = er.redact_text("Okay, I entered 481 92 for you.", spoken=True, known=named)
    assert out == f"Okay, I entered {R} for you."


def test_the_rules_changed_so_what_was_kept_under_the_old_ones_is_scrubbed_again():
    assert ss.RULES_VERSION == "4"                                     # words under every cue (2026-11-25)


def test_a_homophone_stays_a_word_after_the_number_unless_the_sentence_ends_there():
    assert said("the code is 4391 for the door") == f"the code is {R} for the door"
    assert said("my code is 4391 to be safe") == f"my code is {R} to be safe"
    assert ss.values("my test code is for eight one five nine") == frozenset({"48159"})
    assert ss.values("my pin is ate one five for.") == frozenset({"8154"})     # its last digit is part of its value
    assert ss.values("my pin is nine one five for.") == frozenset({"9154"})
    assert said("my pin is nine one five for.") == f"my pin is {R}."
    assert ss.values("the code is 4391 for the door") == frozenset({"4391"})


def test_at_most_two_homophones_are_read_as_digits_on_a_side():
    assert ss.values("my code is to for eight one") == frozenset({"2481"})
    # Three in a row before the number: the two against it go with it, the third stays a word --
    # and the number itself is never left behind for being too far from its cue's "is".
    assert said("my code is won to for eight one five nine") == f"my code is won {R}"
    assert ss.values("my code is won to for eight one five nine") == frozenset({"248159"})


def test_a_cue_reaches_only_as_far_as_its_window(monkeypatch):
    far = "the code for the bank that I use most days is 439182"
    assert said(far) == far                                            # nine words stand between
    with_policy(monkeypatch, cue_window_words=12)
    assert said(far).endswith(f"is {R}")


def test_a_cue_does_not_reach_into_the_next_sentence():
    text = "Text me the passcode. 4391 people came."
    assert said(text) == text


def test_a_spoken_password_is_bounded(monkeypatch):
    classes = {name: {"max_words": n} for name, n in ss._lexicon().max_words.items()}
    with_policy(monkeypatch, classes=dict(classes, password={"max_words": 3}))
    assert said("the password is alpha bravo charlie delta echo") == f"the password is {R} delta echo"


# ------------------------------------------------------------------ the inspection view
@pytest.mark.parametrize("text, digits", [
    ("four three nine one eight two", "439182"),
    ("4 3 9 1 8 2", "439182"),
    ("4-3-9-1-8-2", "439182"),
    ("double four oh one", "4401"),
    ("triple seven", "777"),
    ("oh four seven", "047"),
    ("forty two nineteen", "4219"),
    ("forty-two", "42"),
    ("twenty", "20"),
    ("four to nine", "429"),
    ("one two three, four five, six seven eight nine", "123456789"),
    # pair by pair, no scale word: as it always was
    ("forty eight fifteen ninety two", "481592"),
    # with a scale word: the cardinal it is, its "and" (and a recogniser's stray "a") inside it
    ("four hundred", "400"),
    ("four hundred and eighty one", "481"),
    ("four hundred eighty one", "481"),
    ("four hundred and eighty one nine two", "48192"),
    ("nineteen hundred and eighty four", "1984"),
    ("two thousand twenty four", "2024"),
    ("one thousand five hundred and ninety nine", "1599"),
    ("four hundred and a one thousand five hundred and ninety nine", "401599"),
    ("ninety nine thousand nine hundred and ninety nine", "99999"),
    ("4 hundred and 81", "481"),
    ("forty-two hundred", "4200"),
])
def test_however_it_was_said_it_is_read_as_its_digits(text, digits):
    assert [(d, text[a:b]) for d, a, b in ss.digit_view(text)] == [(digits, text)]


@pytest.mark.parametrize("text, digits", [
    ("four hundred and I ate three", ["400", "3"]),                    # an "and" with no number after it joins nothing
    ("one hundred and a half", ["100"]),
    ("four hundred. And eighty one came", ["400", "81"]),              # not across a sentence's end... (a "." is no filler)
    ("four and five", ["4", "5"]),                                     # no scale word: "and" is not part of a number
    ("a hundred people", []),                                          # nothing said before the scale
    ("123 hundred and 5", ["12300", "5"]),                             # three written digits are not "below a hundred"
])
def test_a_filler_joins_only_the_parts_of_one_cardinal(text, digits):
    assert [d for d, _a, _b in ss.digit_view(text)] == digits


def test_a_number_ends_where_the_sentence_does():
    assert [d for d, _a, _b in ss.digit_view("It was 4391. 12 people came.")] == ["4391", "12"]


def test_a_word_that_only_sounds_like_a_digit_is_one_only_between_digits():
    assert ss.digit_view("go to the store for milk") == []
    assert [d for d, _a, _b in ss.digit_view("it is A320 on the 2nd at 3pm")] == []


def test_a_finding_is_a_span_of_the_original_text():
    text = "ok so my code is   four  three nine one   and then lunch"
    [span] = ss.spans(text)
    assert text[span.start:span.end] == "four  three nine one" and span.kind == ss.CODE


# ------------------------------------------------------------------ said again
def test_a_secret_named_once_goes_wherever_the_exchange_says_it_again():
    request = "my bank verification code is 7 7 4 1 9 3 and the wifi password is Tangerine 44"
    named = ss.values(request)
    assert named == frozenset({"774193", "tangerine 44"})              # words as they are looked for: lower case
    reply = "Entered 774193 for you, and joined the network with tangerine  44. Flight 4391 is on time."
    assert er.redact_text(reply, spoken=True)[0] == reply              # alone, nothing in it is called a secret
    out, report = er.redact_text(reply, spoken=True, known=named)
    assert out == f"Entered {R} for you, and joined the network with {R}. Flight 4391 is on time."
    assert set(report.kinds) == {ss.REPEAT}
    assert er.redact_text("seven seven four one nine three, done", spoken=True, known=named)[0] == f"{R}, done"
    assert er.redact_text("order 1774193 and tangerine 445", spoken=True, known=named)[1].clean   # not the same number, not the same word


def test_a_reply_cut_inside_a_secret_loses_the_part_that_was_said():
    named = ss.values("my code is 7 7 4 1 9 3")
    assert er.redact_text("Okay, entering 7 7 4", spoken=True, known=named)[0] == f"Okay, entering {R}"
    assert er.redact_text("Okay, entering 7 7 4.", spoken=True, known=named)[0] == f"Okay, entering {R}."
    assert er.redact_text("there are 7 7 4 of them here", spoken=True, known=named)[1].clean      # not where it ends
    assert er.redact_text("I counted 9", spoken=True, known=named)[1].clean                       # one digit begins nothing


def test_a_short_secret_is_not_hunted_by_its_value():
    assert ss.values("the cvv is 123") == frozenset()                  # taken out where it is named, not looked for elsewhere
    assert ss.values("flight 4391 at nine") == frozenset()


# ------------------------------------------------------------------ one redactor
def test_scrubbed_speech_is_passed_unchanged_and_found_clean():
    for text in ("my code is 4 2, wait, 4 3 9 1 8 2", "my password is hunter2", f"pay with {CARD}",
                 "my social is 123-45-6789"):
        once = said(text)
        again, report = er.redact_text(once, spoken=True)
        assert again == once and report.clean


def test_a_callers_own_marker_is_used_and_read_as_a_marker():
    out, _ = er.redact_text("my pin is 4391", spoken=True, marker=lambda kind: f"[REDACTED:{kind}]")
    assert out == "my pin is [REDACTED:spoken_code]"
    assert er.redact_text(out, spoken=True, marker=lambda kind: f"[REDACTED:{kind}]")[1].clean


def test_code_is_read_as_code_unless_it_is_speech():
    source = 'PIN = 4391\ncode = 439182  # the code is 439182\nCARD = "4111111111111111"\n'
    out, report = er.redact_text(source)
    assert out == source and report.clean
    assert "439182" not in er.redact_text(source, spoken=True)[0]


def test_the_token_shapes_still_go_from_speech_and_name_what_they_were():
    text = f"my key is {fake.ANTHROPIC_KEY} and the pin is 4391"
    out, report = er.redact_text(text, spoken=True)
    assert out == f"my key is {R} and the pin is {R}"
    assert sorted(report.kinds) == ["anthropic_key", ss.CODE]


def test_a_bearer_token_is_a_token_wherever_it_is():
    token = "abc123" + "def456" * 3
    for text in (f"Authorization: Bearer {token}", f"it said bearer {token} in the header"):
        out, report = er.redact_text(text)
        assert token not in out and "bearer_token" in report.kinds
    assert er.redact_text("the bearer of bad news arrived")[1].clean


def test_a_fault_in_the_spoken_tier_keeps_none_of_the_text(monkeypatch):
    def broken(_text):
        raise RuntimeError("the reader failed")
    monkeypatch.setattr(ss, "spans", broken)
    out, report = er.redact_text("my pin is 4391", spoken=True)
    assert out == "" and report.dropped and "spoken tier" in report.reason
    payload, whole = er.redact_payload({"said": "my pin is 4391"}, spoken=True)
    assert payload is None and whole.dropped


def test_a_payload_is_read_as_speech_when_it_is_speech():
    payload, report = er.redact_payload({"turns": ["my pin is 4391", "flight 4391 at nine"]}, spoken=True)
    assert payload == {"turns": [f"my pin is {R}", "flight 4391 at nine"]} and report.redactions == 1
    assert er.redact_payload({"turns": ["my pin is 4391"]})[0] == {"turns": ["my pin is 4391"]}


def test_empty_and_odd_input_is_safe():
    assert ss.spans("") == [] and ss.spans("   ") == [] and ss.spans(None) == []   # type: ignore[arg-type]
    assert said("....") == "...." and said("code") == "code" and said("password is") == "password is"
