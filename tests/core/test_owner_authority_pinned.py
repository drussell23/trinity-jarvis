"""The pinned signer (Item 6, decision 7): no pin, or a bad one, trusts nothing."""
from __future__ import annotations

import json
from pathlib import Path

from backend.core.owner_authority import pinned

H1, H2 = "a" * 40, "0123456789abcdef0123456789abcdef01234567"
GOOD = {"schema": 1, "signer": {"identifier": "jarvis-owner-authority",
                                "requirement": 'identifier "jarvis-owner-authority" and certificate leaf = H"ff"',
                                "cdhashes": [H1, H2]}}


def _with(**signer) -> dict:
    return {"schema": 1, "signer": {**GOOD["signer"], **signer}}


def test_the_shipped_pin_trusts_nothing_until_the_operator_pins_a_release() -> None:
    pin, why = pinned.load()
    assert pin is None and why.startswith("no signer is pinned yet")
    assert not pinned.trusts(pin, "jarvis-owner-authority", H1)


def test_a_pinned_release_is_trusted_only_by_its_identifier_and_a_pinned_hash() -> None:
    pin, why = pinned.parse(GOOD)
    assert why == "" and pin == pinned.Pin("jarvis-owner-authority", GOOD["signer"]["requirement"], frozenset({H1, H2}))
    assert pinned.trusts(pin, "jarvis-owner-authority", H1) and pinned.trusts(pin, "jarvis-owner-authority", H2.upper())
    assert not pinned.trusts(pin, "jarvis-owner-authority", "b" * 40)        # a rebuild has another hash
    assert not pinned.trusts(pin, "jarvis-audiod", H1)                       # the hash of another identifier
    assert not pinned.trusts(None, "jarvis-owner-authority", H1)


def test_every_malformed_pin_is_refused_with_its_reason() -> None:
    cases = {
        "the pin is not a schema-1 document": [None, [], {"schema": 2, "signer": GOOD["signer"]}, {"signer": GOOD["signer"]}],
        "the pinned signer is not a mapping": [{"schema": 1, "signer": "jarvis-owner-authority"}],
        "the pinned signer has no identifier or no designated requirement": [_with(identifier=""), _with(requirement="  "),
                                                                            _with(identifier=7)],
        "the designated requirement does not name the pinned identifier": [_with(requirement='identifier "jarvis-audiod"')],
        "the pinned signer's cdhashes are not a list of 40-hex code hashes": [
            _with(cdhashes=[]), _with(cdhashes=H1), _with(cdhashes=[H1, "a" * 39]), _with(cdhashes=["A" * 40]),
            _with(cdhashes=[H1, 40])],
    }
    for why, docs in cases.items():
        for doc in docs:
            assert pinned.parse(doc) == (None, why), doc


def test_the_requirement_may_name_the_identifier_unquoted() -> None:
    pin, why = pinned.parse(_with(requirement="identifier jarvis-owner-authority and anchor apple generic"))
    assert why == "" and pin is not None


def test_a_pin_that_cannot_be_read_trusts_nothing(tmp_path: Path) -> None:
    assert pinned.load(tmp_path / "absent.json") == (None, "the pin cannot be read (FileNotFoundError)")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    assert pinned.load(broken) == (None, "the pin cannot be read (JSONDecodeError)")
    good = tmp_path / "good.json"
    good.write_text(json.dumps(GOOD))
    assert pinned.load(good)[0] is not None
