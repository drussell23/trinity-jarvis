"""Tests for Exercise 2.6. Run: pytest docs/architecture/paper_assets/exercises/part-ii -k ex_2_6"""
from __future__ import annotations

import json
import random

import pytest

from _exlib import load

m = load("ex_2_6_landing_ledger")

SECRET = "test-secret"
# The golden payloads and values of reactor-core/tests/training/test_landing_ledger.py:18-28,
# computed there with JARVIS' own writer primitives.
P1 = {"label_id": "L1", "subject_event_id": "e1", "landed": True, "surviving": True,
      "commit_sha": "abc123", "op_id": "op-1", "candidate_hash": "h", "note": "café"}
P2 = {"label_id": "L2", "subject_event_id": "e2", "landed": True, "surviving": False, "op_id": "op-2"}
GOLD = {"h1": "14b275d0b0a743e44644aac35a3bc5ad527139f8766017f3d83f24f4898aece9",
        "mac1": "8ffc3a1480f050d9b560478d0afee542e90b7aaa43114b25387e75e1d1862be1",
        "h2": "0a2543e9731d359a6226dcbc1524d0844d297ae0296b092629b3f7329a028fdd",
        "mac2": "36df3a753f6c32a375a42470a1742eb88c6d842bc70e8284a016eba0d40e5e4d"}


def ledger(payloads, secret=SECRET):
    tip, lines = m.GENESIS_HASH, []
    for p in payloads:
        line, tip = m.append(p, tip, secret)
        lines.append(line)
    return lines, tip


def label(i, subject="e1", surviving=True, op="op-1"):
    return {"label_id": f"L{i}", "subject_event_id": subject, "op_id": op, "landed": True,
            "surviving": surviving, "commit_sha": "c" * 8}


def test_golden_values():
    assert m.chain_hash(m.GENESIS_HASH, P1) == GOLD["h1"]
    assert m.chain_hash(GOLD["h1"], P2) == GOLD["h2"]
    assert m.mac(P1, SECRET) == GOLD["mac1"] and m.mac(P2, SECRET) == GOLD["mac2"]
    assert m.chain_hash("", P1) == GOLD["h1"]                       # empty prev means genesis


def test_the_chain_link_covers_only_the_projection():
    base = m.chain_hash(m.GENESIS_HASH, P1)
    assert m.chain_hash(m.GENESIS_HASH, {**P1, "surviving": False, "subject_event_id": "zz"}) == base
    assert m.chain_hash(m.GENESIS_HASH, {**P1, "op_id": "op-9"}) != base
    assert m.chain_hash(m.GENESIS_HASH, dict(reversed(list(P1.items())))) == base
    assert m.mac({**P1, "surviving": False}, SECRET) != m.mac(P1, SECRET)   # the MAC binds everything
    assert m.canonical({"b": 1, "a": "é"}) == '{"a":"é","b":1}'.encode("utf-8")


@pytest.mark.parametrize("received, secret, want", [
    (GOLD["mac1"], SECRET, True),
    ("  " + GOLD["mac1"] + "\n", SECRET, True),
    (GOLD["mac1"], None, False),
    (GOLD["mac1"], "", False),
    (GOLD["mac1"], "other", False),
    ("", SECRET, False), ("   ", SECRET, False), (None, SECRET, False), (12, SECRET, False),
    ("é" * 64, SECRET, False),                                       # must not raise
])
def test_mac_valid(received, secret, want):
    assert m.mac_valid(P1, received, secret) is want


def test_append_and_read_round_trip():
    with pytest.raises(ValueError):
        m.append(P1, m.GENESIS_HASH, None)
    lines, tip = ledger([P1, P2])
    rec = json.loads(lines[0])
    assert set(rec) == {"payload", "prev_hash", "record_hash", "mac"} and rec["record_hash"] == GOLD["h1"]
    assert lines[0] == json.dumps(rec, sort_keys=True, separators=(",", ":"))
    r = m.read_verified(lines, SECRET)
    assert (r.records, r.accepted, r.rejected, r.tip, r.head_missing) == (2, 2, 0, tip, False)
    assert r.labels == {"e1": P1, "e2": P2}


def test_latest_verified_label_per_subject_wins():
    lines, _ = ledger([label(1, surviving=True), label(2, subject="e2"), label(3, surviving=False)])
    assert m.read_verified(lines, SECRET).labels["e1"]["surviving"] is False


def test_no_secret_verifies_nothing():
    lines, _ = ledger([P1, P2])
    for s in (None, "", "wrong"):
        r = m.read_verified(lines, s)
        assert r.accepted == 0 and r.labels == {} and r.rejected_mac == 1 and r.rejected_chain == 1


def test_unreadable_lines_blank_lines_and_the_head():
    lines, tip = ledger([P1, P2])
    junk = ["not json", "[1, 2]", '{"payload": [1]}', '{"payload": {"op_id": "x"}}', '{"nopayload": 1}']
    r = m.read_verified(["", "   "] + lines[:1] + junk + lines[1:], SECRET)
    assert (r.records, r.unreadable, r.accepted, r.tip) == (7, 5, 2, tip)
    r = m.read_verified(lines[1:], SECRET)                           # lost head: everything rejected
    assert r.head_missing and r.accepted == 0 and r.rejected_chain == 1
    r = m.read_verified(["garbage"] + lines[1:], SECRET)             # an unreadable first line hides it
    assert not r.head_missing and r.accepted == 0


def test_a_tampered_record_rejects_itself_and_everything_chained_after_it():
    n, k = 6, 2
    lines, _ = ledger([label(i, subject=f"e{i}") for i in range(n)])
    rec = json.loads(lines[k])
    rec["payload"]["surviving"] = False                              # the chain still links ...
    lines[k] = json.dumps(rec)
    r = m.read_verified(lines, SECRET)
    assert (r.accepted, r.rejected_mac, r.rejected_chain) == (k, 1, n - k - 1)   # ... the MAC does not
    assert sorted(r.labels) == [f"e{i}" for i in range(k)]


def test_a_fork_keeps_the_first_branch():
    lines, tip = ledger([label(0)])
    a, tip_a = m.append(label(1, subject="a"), tip, SECRET)
    b, _ = m.append(label(2, subject="b"), tip, SECRET)              # a concurrent pass, same tip
    c, _ = m.append(label(3, subject="c"), tip_a, SECRET)            # the writer re-reads: chains to a
    r = m.read_verified(lines + [a, b, c], SECRET)
    assert (r.accepted, r.rejected_chain) == (3, 1) and "b" not in r.labels and "c" in r.labels


def _rec(line):
    """A well-formed record (a dict with a dict payload) from a line, else None."""
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    return rec if isinstance(rec, dict) and isinstance(rec.get("payload"), dict) else None


def _mutate(rng, lines, allow_non_dict=True):
    lines = list(lines)
    for _ in range(rng.randint(0, 3)):
        if not lines:
            break
        i = rng.randrange(len(lines))
        kind = rng.randrange(10 if allow_non_dict else 9)
        rec = _rec(lines[i])
        if kind in (0, 1, 6, 7, 8) and rec is None:
            continue
        if kind == 0:
            rec["payload"]["surviving"] = not rec["payload"].get("surviving")
            lines[i] = json.dumps(rec)
        elif kind == 1:
            rec["payload"]["op_id"] = "forged"
            lines[i] = json.dumps(rec)
        elif kind == 2:
            del lines[i]
        elif kind == 3:
            lines.insert(i, lines[i])
        elif kind == 4 and i + 1 < len(lines):
            lines[i], lines[i + 1] = lines[i + 1], lines[i]
        elif kind == 5:
            lines.insert(i, rng.choice(["{oops", "", "  ", "42", '{"payload": {"x": 1}}']))
        elif kind == 6:
            rec["mac"] = m.mac(rec["payload"], "other-secret")
            lines[i] = json.dumps(rec)
        elif kind == 7:
            # an adversary without the key re-chains a signed payload onto the current tip
            tip = m.read_verified(lines, SECRET).tip
            lines.append(json.dumps({"payload": rec["payload"], "mac": rec.get("mac"), "prev_hash": tip,
                                     "record_hash": m.chain_hash(tip, rec["payload"])}))
        elif kind == 8:
            rec.pop("mac", None)
            lines[i] = json.dumps(rec)
        elif kind == 9:
            lines.insert(i, json.dumps({"payload": ["x"], "prev_hash": m.GENESIS_HASH}))
    return lines


def _random_ledger(rng):
    subjects = [f"e{j}" for j in range(rng.randint(1, 4))]
    payloads = [label(i, subject=rng.choice(subjects), surviving=rng.random() < 0.6, op=f"op-{rng.randint(0, 3)}")
                for i in range(rng.randint(0, 8))]
    return ledger(payloads)[0], payloads


def test_an_untampered_ledger_verifies_completely_and_keeps_the_latest_label():
    rng = random.Random(4)
    for _ in range(300):
        lines, payloads = _random_ledger(rng)
        r = m.read_verified(lines, SECRET)
        assert r.accepted == r.records == len(payloads) and r.rejected == 0
        want = {}
        for p in payloads:
            want[p["subject_event_id"]] = p
        assert r.labels == want


def test_accepted_records_always_form_a_chain_from_genesis():
    rng = random.Random(8)
    for _ in range(500):
        lines = _mutate(rng, _random_ledger(rng)[0])
        r = m.read_verified(lines, SECRET)
        tip, count = m.GENESIS_HASH, 0
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and isinstance(rec.get("payload"), dict) and rec.get("prev_hash") == tip \
                    and rec.get("record_hash") == m.chain_hash(tip, rec["payload"]) \
                    and "subject_event_id" in rec["payload"] and m.mac_valid(rec["payload"], rec.get("mac"), SECRET):
                tip, count = rec["record_hash"], count + 1
        assert (r.tip, r.accepted) == (tip, count)
        assert r.records == r.accepted + r.rejected == sum(1 for x in lines if x.strip())


# ------------------------------------------------------------------ oracle: Reactor's reader, JARVIS' writer
@pytest.mark.oracle
def test_constants_and_primitives_match_reactor():
    ll = pytest.importorskip("reactor_core.training.landing_ledger")
    assert (m.GENESIS_HASH, m.CHAIN_FIELDS, m.ENV_SECRET) == (ll.GENESIS_HASH, ll.CHAIN_FIELDS, ll.ENV_SECRET)
    rng = random.Random(1)
    for _ in range(100):
        p = {**label(rng.randint(0, 99), op=rng.choice(["op-1", "ø", None])), "note": rng.choice(["é", "x", 3])}
        prev = rng.choice(["", m.GENESIS_HASH, "ab" * 32])
        assert m.chain_hash(prev, p) == ll.chain_hash(prev, p) and m.mac(p, SECRET) == ll.mac(p, SECRET)
        assert m.canonical(p) == ll.canonical(p)


@pytest.mark.oracle
def test_primitives_match_the_jarvis_writer():
    pl = pytest.importorskip("backend.core.ouroboros.governance.provenance_ledger")
    rr = pytest.importorskip("backend.core.ouroboros.governance.roadmap_reader")
    for p in (P1, P2, label(7, op="é")):
        assert m.chain_hash(GOLD["h1"], p) == pl.compute_provenance_hash(GOLD["h1"], p)
        assert m.mac(p, SECRET) == rr.compute_signature(p, SECRET)


@pytest.mark.oracle
def test_walk_matches_reactors_read_verified_labels(tmp_path):
    ll = pytest.importorskip("reactor_core.training.landing_ledger")
    rng = random.Random(12)
    path = tmp_path / "landing_labels.jsonl"
    for _ in range(400):
        lines = _mutate(rng, _random_ledger(rng)[0])
        path.write_text("".join(x + "\n" for x in lines), encoding="utf-8")
        secret = rng.choice([SECRET, SECRET, None, "wrong"])
        real = ll.read_verified_labels(path, secret=secret, use_env=False)
        mine = m.read_verified(lines, secret)
        assert (mine.labels, mine.tip, mine.records, mine.accepted, mine.rejected_chain, mine.rejected_mac,
                mine.unreadable, mine.head_missing) == \
               (real.labels, real.tip, real.records, real.accepted, real.rejected_chain, real.rejected_mac,
                real.unreadable, real.head_missing)


@pytest.mark.oracle
def test_walk_agrees_with_the_jarvis_reader_on_well_typed_lines(tmp_path, monkeypatch):
    lp = pytest.importorskip("backend.core.ouroboros.governance.observability.landing_provenance")
    monkeypatch.setenv(m.ENV_SECRET, SECRET)
    rng = random.Random(13)
    path = tmp_path / "landing_labels.jsonl"
    for _ in range(200):
        lines = _mutate(rng, _random_ledger(rng)[0], allow_non_dict=False)
        path.write_text("".join(x + "\n" for x in lines), encoding="utf-8")
        labels, tip, rejected = lp.read_labels(path)
        mine = m.read_verified(lines, SECRET)
        assert (mine.labels, mine.tip, mine.rejected) == (labels, tip, rejected)
