"""The voiceprint ledger's hardware-anchored head (``voiceprint_anchor``).

A hash chain cannot see its own end: deleting the newest record, or
rewriting the whole file, leaves a valid chain. The head is signed in the
Secure Enclave and kept in the Keychain by ``jarvis-audiod anchor``; the
ledger is judged against it, and fails closed. Every test here runs on the
memory anchor (tests/conftest.py) except the last, which drives the real
binary against a file vault with a software key -- never the operator's
Keychain."""
from __future__ import annotations

import json
import os
import subprocess

import numpy as np
import pytest

from backend.audio import mac_voice_loop as mvl
from backend.voice_unlock import voiceprint_anchor as va
from backend.voice_unlock import voiceprint_ledger as vl

RAW = mvl.CLIENT
SPEAKER = "Derek J. Russell"
DIM = 192


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "vp"))
    vl.reset_voiceprint_ledger()
    yield
    vl.reset_voiceprint_ledger()


def unit(seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal(DIM).astype(np.float32)
    return (v / np.linalg.norm(v)).astype(np.float32)


def enroll(book, seed=1):
    return book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=RAW, embedding=unit(seed))


def ace(book, seed):
    return book.append(vl.EVENT_ACE, speaker=SPEAKER, channel=RAW, embedding=unit(seed), stats={"score": 0.9})


def lines(book):
    return book.path.read_text().splitlines()


def write_lines(book, ls):
    book.path.write_text("\n".join(ls) + ("\n" if ls else ""))


H = va.Head


def st(seq, h, prev=None, confirmed=True):
    return va.AnchorState(head=H(seq, h), prev=prev, confirmed=confirmed, generation=1, backend="memory")


# ---------------------------------------------------------------- the verdict, pure

@pytest.mark.parametrize("state, hashes, kind, trusted", [
    (None, [], va.FRESH, 0),
    (None, ["a"], va.UNANCHORED, 0),
    (st(1, "a"), ["a"], va.ANCHORED, 1),
    (st(2, "b", H(1, "a"), confirmed=False), ["a", "b"], va.ANCHORED, 2),       # written, not yet confirmed
    (st(2, "b", H(1, "a"), confirmed=False), ["a"], va.INTERRUPTED, 1),         # intended, never written
    (st(1, "a", None, confirmed=False), [], va.INTERRUPTED, 0),                 # the first record, never written
    (st(2, "b", H(1, "a"), confirmed=True), ["a"], va.TRUNCATED, 0),            # confirmed, then deleted
    (st(3, "c", H(2, "b")), ["a"], va.TRUNCATED, 0),
    (st(2, "b", H(1, "a"), confirmed=False), ["x"], va.TRUNCATED, 0),           # prev's record is not the anchored one
    (st(2, "b"), ["a", "x"], va.REWRITTEN, 0),
    (st(1, "a"), ["a", "b", "c"], va.UNANCHORED_TAIL, 1),
])
def test_the_verdict(state, hashes, kind, trusted):
    v = va.judge(state, hashes)
    assert (v.kind, v.trusted) == (kind, trusted)
    assert v.ok == (kind in va.TRUSTED) and v.reason


def test_a_ledger_is_keyed_by_its_resolved_path(tmp_path):
    a = tmp_path / "x" / "ledger.jsonl"
    a.parent.mkdir()
    a.write_text("")
    via = tmp_path / "x" / ".." / "x" / "ledger.jsonl"
    assert va.ledger_id(a) == va.ledger_id(via) != va.ledger_id(tmp_path / "other.jsonl")
    assert str(tmp_path) not in va.ledger_id(a)                    # no path in the Keychain item's name


# ---------------------------------------------------------------- the ledger, judged

def test_every_append_is_signed_before_it_is_written_and_confirmed_after():
    book = vl.VoiceprintLedger()
    enroll(book)
    ace(book, 2)
    state = va.read(va.ledger_id(book.path))
    assert state.head == H(2, vl._line_hash(lines(book)[-1])) and state.confirmed
    assert state.prev == H(1, vl._line_hash(lines(book)[0]))
    assert book.anchor_verdict().kind == va.ANCHORED and book.broken_at() is None


def test_deleting_the_newest_record_is_truncation_and_fails_closed():
    book = vl.VoiceprintLedger()
    enroll(book)
    ace(book, 2)
    write_lines(book, lines(book)[:-1])                             # a valid chain, one record short
    fresh = vl.VoiceprintLedger()
    assert fresh.anchor_verdict().kind == va.TRUNCATED
    assert fresh.active(SPEAKER, RAW) is None and fresh.broken_at() == 1
    with pytest.raises(vl.LedgerIntegrityError, match="truncated"):
        ace(fresh, 3)
    view = vl.VoiceprintProjection(fresh)
    view.refresh()
    assert view.template(SPEAKER, RAW) is None and view.anchor_verdict.kind == va.TRUNCATED


def test_a_whole_file_rewritten_as_a_valid_chain_is_refused():
    book = vl.VoiceprintLedger()
    enroll(book)
    ace(book, 2)
    lid = va.ledger_id(book.path)
    signed = va.read(lid)
    # Another ledger, same path, a perfectly valid chain of its own...
    book.path.unlink()
    va.reset_memory_anchor()
    other = vl.VoiceprintLedger()
    enroll(other, seed=99)
    ace(other, 98)
    forged = lines(other)
    # ...presented against the head the enclave really signed.
    va.reset_memory_anchor()
    va.adopt(lid, signed.head.seq, signed.head.hash)
    write_lines(other, forged)
    judged = vl.VoiceprintLedger()
    assert judged.anchor_verdict().kind == va.REWRITTEN and judged.active(SPEAKER, RAW) is None


def test_records_past_the_signed_head_are_not_used():
    book = vl.VoiceprintLedger()
    a = enroll(book)
    ace(book, 2)
    lid = va.ledger_id(book.path)
    va.adopt(lid, 1, vl._line_hash(lines(book)[0]))               # as if record 2 had never been signed
    fresh = vl.VoiceprintLedger()
    assert fresh.anchor_verdict().kind == va.UNANCHORED_TAIL
    assert fresh.active(SPEAKER, RAW).seq == a.seq and fresh.broken_at() == 2
    with pytest.raises(vl.LedgerIntegrityError):
        ace(fresh, 3)


def test_a_crash_between_intent_and_write_is_not_mistaken_for_a_deletion():
    book = vl.VoiceprintLedger()
    enroll(book)
    lid = va.ledger_id(book.path)
    va.intend(lid, 2, "the record that was never written")        # the writer died here
    fresh = vl.VoiceprintLedger()
    assert fresh.anchor_verdict().kind == va.INTERRUPTED and fresh.broken_at() is None
    assert fresh.active(SPEAKER, RAW) is not None
    ace(fresh, 2)                                                   # the next writer carries on
    assert vl.VoiceprintLedger().anchor_verdict().kind == va.ANCHORED


def test_a_ledger_that_predates_anchoring_is_held_until_the_operator_adopts_it():
    book = vl.VoiceprintLedger()
    enroll(book)
    ace(book, 2)
    va.reset_memory_anchor()                                        # the anchor never existed
    view = vl.VoiceprintProjection(vl.VoiceprintLedger())
    view.refresh()
    assert view.anchor_verdict.kind == va.UNANCHORED and view.template(SPEAKER, RAW) is None
    with pytest.raises(vl.LedgerIntegrityError, match="unanchored"):
        ace(vl.VoiceprintLedger(), 3)
    # The operator adopts the head (another process: the file does not change).
    va.adopt(va.ledger_id(book.path), 2, vl._line_hash(lines(book)[-1]))
    assert view.refresh() is True
    assert view.anchor_verdict.kind == va.ANCHORED and view.template(SPEAKER, RAW) is not None


def test_a_ledger_waiting_for_the_operator_says_so_once_not_every_refresh(caplog):
    import logging

    book = vl.VoiceprintLedger()
    enroll(book)
    va.reset_memory_anchor()
    view = vl.VoiceprintProjection(vl.VoiceprintLedger())
    with caplog.at_level(logging.INFO, logger="JARVIS.VoiceprintLedger"):
        for _ in range(5):
            view.refresh()                                          # re-judged each look, said once
        unanchored = [r for r in caplog.records if "anchor: unanchored" in r.getMessage()]
        built = [r for r in caplog.records if "projection built" in r.getMessage()]
        assert len(unanchored) == 1 and unanchored[0].levelno == logging.ERROR
        assert len(built) == 1
        va.adopt(va.ledger_id(book.path), 1, vl._line_hash(lines(book)[0]))
        view.refresh()
        view.refresh()
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("anchor: anchored" in m for m in msgs) == 1          # the recovery is said, once
    assert sum("projection built" in m for m in msgs) == 2


def test_no_readable_anchor_means_nothing_is_trusted(monkeypatch):
    book = vl.VoiceprintLedger()
    enroll(book)
    monkeypatch.setenv(va.ANCHOR_ENV, "nonsense")
    fresh = vl.VoiceprintLedger()
    assert fresh.anchor_verdict().kind == va.UNAVAILABLE and fresh.active(SPEAKER, RAW) is None
    with pytest.raises(vl.LedgerIntegrityError):
        ace(fresh, 2)
    # And an empty ledger cannot be started without one.
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(book.path.parent.parent / "empty"))
    with pytest.raises(vl.LedgerIntegrityError, match="not anchored"):
        enroll(vl.VoiceprintLedger())


def test_a_mid_chain_edit_under_an_anchor_keeps_nothing():
    book = vl.VoiceprintLedger()
    enroll(book)
    ace(book, 2)
    ace(book, 3)
    ls = lines(book)
    rec = json.loads(ls[1])
    rec["stats"]["score"] = 0.1
    ls[1] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    write_lines(book, ls)
    fresh = vl.VoiceprintLedger()
    assert fresh.active(SPEAKER, RAW) is None and fresh.broken_at() == 1


# ---------------------------------------------------------------- the operator's command

def test_status_and_anchor_show_the_verdict(capsys):
    from backend.voice_unlock import enroll_voiceprint as cli

    book = vl.VoiceprintLedger()
    enroll(book)
    assert cli.main(["anchor"]) == 0
    out = capsys.readouterr().out
    assert "anchor: ANCHORED" in out and "the hash chain verifies 1 record(s)" in out and "enroll" in out
    assert cli.main(["status"]) == 0
    assert "anchor: ANCHORED" in capsys.readouterr().out


def test_adopt_needs_the_operator_at_a_terminal_and_their_typed_word(monkeypatch, capsys):
    from backend.voice_unlock import enroll_voiceprint as cli

    book = vl.VoiceprintLedger()
    enroll(book)
    ace(book, 2)
    va.reset_memory_anchor()                                        # a ledger from before anchoring
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cli.main(["anchor", "adopt"]) == 2                       # not at a terminal
    assert vl.VoiceprintLedger().anchor_verdict().kind == va.UNANCHORED
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    assert cli.main(["anchor", "adopt"]) == 1                       # not the word asked for
    assert vl.VoiceprintLedger().anchor_verdict().kind == va.UNANCHORED
    monkeypatch.setattr("builtins.input", lambda prompt="": "adopt 2")
    assert cli.main(["anchor", "adopt"]) == 0
    assert vl.VoiceprintLedger().anchor_verdict().kind == va.ANCHORED
    assert "Adopted: head record 2" in capsys.readouterr().out


def test_adopting_a_truncated_ledger_warns_that_the_head_moves_back(monkeypatch, capsys):
    from backend.voice_unlock import enroll_voiceprint as cli

    book = vl.VoiceprintLedger()
    enroll(book)
    ace(book, 2)
    write_lines(book, lines(book)[:-1])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "no")
    assert cli.main(["anchor", "adopt"]) == 1
    out = capsys.readouterr().out
    assert "TRUNCATED" in out and "moves it BACK to 1" in out


def test_adopt_reviews_only_what_the_chain_verifies(monkeypatch):
    book = vl.VoiceprintLedger()
    enroll(book)
    ace(book, 2)
    ls = lines(book)
    write_lines(book, ls + ['{"schema": "voiceprint_ledger.1", "seq": 3, "prev": "junk"}'])
    assert [r["seq"] for r in vl.VoiceprintLedger().chain_records()] == [1, 2]
    assert vl.VoiceprintLedger().chain_head() == (2, vl._line_hash(ls[-1]))


# ---------------------------------------------------------------- the real binary

def test_the_daemon_binary_anchors_the_ledger_end_to_end(tmp_path, monkeypatch):
    """jarvis-audiod's own protocol, Secure Enclave swapped for a software key
    and the Keychain for a file (JARVIS_VOICEPRINT_ANCHOR_FILE)."""
    from backend.audio.mac_audio_daemon import daemon_binary

    exe = daemon_binary()
    if exe is None:
        pytest.skip("jarvis-audiod is not built")
    vault = tmp_path / "anchor-vault.json"
    monkeypatch.setenv("JARVIS_VOICEPRINT_ANCHOR_FILE", str(vault))
    monkeypatch.setenv(va.ANCHOR_ENV, va.BACKEND_KEYCHAIN)
    assert os.environ["JARVIS_VOICEPRINT_ANCHOR_FILE"] == str(vault)  # never the real Keychain
    book = vl.VoiceprintLedger()
    enroll(book)
    ace(book, 2)
    assert vault.exists()
    st2 = va.read(va.ledger_id(book.path))
    assert st2.head.seq == 2 and st2.confirmed and st2.backend == va.BACKEND_KEYCHAIN
    assert vl.VoiceprintLedger().anchor_verdict().kind == va.ANCHORED
    # The binary refuses an append that skips the head.
    with pytest.raises(va.AnchorRefused):
        va.intend(va.ledger_id(book.path), 9, "x")
    # Truncate: refused, through the real anchor.
    write_lines(book, lines(book)[:-1])
    assert vl.VoiceprintLedger().anchor_verdict().kind == va.TRUNCATED
    # A tampered vault fails verification: nothing trusted.
    data = json.loads(vault.read_text())
    item = next(iter(data.values()))
    item["state"]["head"]["seq"] = 1
    vault.write_text(json.dumps(data))
    v = vl.VoiceprintLedger().anchor_verdict()
    assert v.kind == va.UNAVAILABLE and "signature" in v.reason
    out = subprocess.run([str(exe), "anchor", "read"], capture_output=True, text=True)
    assert out.returncode == 3 and json.loads(out.stdout)["ok"] is False
