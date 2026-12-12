"""Tests for Exercise 14.6. Run: pytest docs/architecture/paper_assets/exercises/part-xiv -k ex_14_6"""
from __future__ import annotations

import hashlib
import json
import random
import sys
import types

import pytest

from _exlib import load

m = load("ex_14_6_grpo_corpus")


def row(eid, prompt="## Task\nfix x\n", out="diff", *, op="op-1", h="", kind="primary", status="",
        train=True, schema="2b.1-diff", etype="interaction"):
    meta = {"op_id": op, "candidate_hash": h, "draw_kind": kind, "candidate_status": status,
            "should_train": train, "output_schema": schema}
    return {"event_type": etype, "event_id": eid, "user_input": prompt, "assistant_output": out,
            "outcome": "failure", "confidence": 0.3, "metadata": meta}


def jl(*rows):
    return "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n"


def test_draw_kind_predicate():
    assert m.is_genuine_row({"draw_kind": "sibling"}) and m.is_genuine_row(None) and m.is_genuine_row({"draw_kind": None})
    assert not m.is_genuine_row({"draw_kind": "repair", "candidate_status": "noop"})
    assert m.is_genuine_row({"draw_kind": "retry", "candidate_status": "noop"})
    assert not m.is_genuine_row({"draw_kind": "retry", "candidate_status": "parse_error"})
    assert not m.is_genuine_row({"draw_kind": "retry", "candidate_status": "noop"}, admit_categorical_retries=False)


def test_schema_filter_excludes_untagged_only_when_set():
    assert m.schema_admits({}, None)
    assert not m.schema_admits({}, frozenset({"2b.1-diff"}))
    assert m.schema_admits({"output_schema": "2b.1"}, frozenset({"2b.1-diff", "2b.1"}))


def test_landing_label_promotes_and_is_pure():
    r = row("e1", train=False)
    out = m.apply_landing_label(r, {"landed": True, "surviving": True, "commit_sha": "abc"})
    assert out["outcome"] == "success" and out["confidence"] == 1.0
    assert out["metadata"]["should_train"] and out["metadata"]["verdict_source"] == "landing_provenance"
    assert out["metadata"]["landed_commit"] == "abc" and out["metadata"]["landing_surviving"] is True
    assert r["metadata"]["should_train"] is False and "landed" not in r["metadata"]      # input untouched
    reverted = m.apply_landing_label(r, {"landed": True, "surviving": False})
    assert reverted["outcome"] == "failure" and reverted["metadata"]["landed"] is True
    assert not reverted["metadata"]["should_train"]
    assert m.apply_landing_label(r, None) is r and m.apply_landing_label(r, {"landed": False}) is r


def test_filter_order_label_before_trainable_and_counted_exclusions():
    files = {
        "b.jsonl": jl(row("e3", op="op-3", h="h3"), "{torn", row("e4", op="op-4", schema="")),
        "a.jsonl": jl(row("e1", op="op-1", h="h1", train=False),                # promoted by its label
                      row("e2", op="op-2", h="h2", kind="repair"),
                      {"event_type": "bus", "event_id": "x"},
                      row("e5", op="op-1", h="h1", train=True)),                # duplicate key of e1
        "notes.txt": jl(row("e9", op="op-9")),
    }
    labels = {"e1": {"landed": True, "surviving": True, "commit_sha": "c1"}}
    rows, st = m.read_corpus(files, labels=labels, accepted=frozenset({"2b.1-diff"}))
    assert [r["event_id"] for r in rows] == ["e1", "e3"]                   # sorted files: a before b
    assert rows[0]["metadata"]["landed_commit"] == "c1"
    assert st.malformed == 1 and st.off_contract == {"untagged": 1} and st.held_out == 0


def test_holdout_by_op_and_by_prompt_hash_and_empty_hash_never_dedupes():
    p_held = "## Task\nheld\n"
    files = {"c.jsonl": jl(row("e1", op="op-v"), row("e2", op="op-v", kind="sibling"),
                           row("e3", prompt=p_held, op="op-7"),
                           row("e4", op="op-8"), row("e5", op="op-8"))}
    sha = hashlib.sha256(p_held.encode("utf-8")).hexdigest()
    rows, st = m.read_corpus(files, labels={}, held_ops=frozenset({"op-v"}), held_prompts=frozenset({sha}))
    assert [r["event_id"] for r in rows] == ["e4", "e5"]                   # no hash: both kept
    assert st.held_out == 3


def test_untrainable_rows_are_kept_when_asked():
    files = {"a.jsonl": jl(row("e1", train=False), row("e2", kind="repair"))}
    assert m.read_corpus(files, labels={})[0] == []
    assert [r["event_id"] for r in m.read_corpus(files, labels={}, trainable_only=False, genuine_only=False)[0]] == ["e1", "e2"]


def length_score(texts, prompt):
    return [len(t) / 10.0 for t in texts]


def test_gate_groups_on_the_key_and_reports_the_first_prompt():
    rows = [row("a1", prompt="P1 v1", out="xx"), row("a2", prompt="P1 v2", out="xxxx"),
            row("b1", prompt="P2", out="yy"), row("b2", prompt="P2", out="zz"),
            row("c1", prompt="P3", out="q"),
            row("d1", prompt="P4", out="a"), row("d2", prompt="P4", out="a" * 1)]
    rep = m.analyse(rows, key=lambda p: p.split(" ")[0], score_group=length_score)
    assert rep["prompts"] == 4 and rep["groups_below_min"] == 1
    assert rep["trainable_prompts"] == ["P1 v1"] and rep["excluded_by"] == ["flat", "flat"]
    assert m.exit_code(rep) == 0 and m.exit_code(rep, min_groups=2) == 2


def test_min_spread_is_a_second_threshold():
    rows = [row("a1", prompt="P", out="1"), row("a2", prompt="P", out="2")]
    small = lambda texts, p: [0.0, 3e-5]
    assert m.analyse(rows, key=str, score_group=small)["trainable_groups"] == 1
    rep = m.analyse(rows, key=str, score_group=small, min_spread=0.01)
    assert rep["excluded_by"] == ["below_min_spread"] and m.exit_code(rep) == 2
    tiny = lambda texts, p: [0.0, 5e-7]
    assert m.analyse(rows, key=str, score_group=tiny)["excluded_by"] == ["flat"]
    assert m.analyse(rows, key=str, score_group=length_score, min_group=3)["groups_below_min"] == 1
    assert m.is_flat([0.4]) and m.is_flat([]) and not m.is_flat([0.0, 1e-6])


def _random_corpus(rng):
    files = {}
    for f in range(3):
        lines = []
        for i in range(rng.randint(0, 25)):
            if rng.random() < 0.05:
                lines.append("{not json")
                continue
            lines.append(row(f"e{f}-{i}", prompt=rng.choice(["## Task\nA\n", "## Task\nB\n", "## Task\nC\n"]),
                             out=rng.choice(["x", "yy", "zzz"]), op=f"op-{rng.randint(0, 6)}",
                             h=rng.choice(["", "h1", "h2", "h3"]),
                             kind=rng.choice(["primary", "sibling", "repair", "retry", ""]),
                             status=rng.choice(["noop", "patch", ""]), train=rng.random() < 0.7,
                             schema=rng.choice(["2b.1-diff", "2b.1", ""]),
                             etype=rng.choice(["interaction"] * 5 + ["bus"])))
        files[f"{f}.jsonl"] = jl(*lines) if lines else ""
    labels = {f"e0-{i}": {"landed": True, "surviving": rng.random() < 0.5} for i in range(0, 25, 3)}
    return files, labels


def test_read_corpus_properties_on_random_corpora():
    rng = random.Random(1406)
    for _ in range(200):
        files, labels = _random_corpus(rng)
        accepted = rng.choice([None, frozenset({"2b.1-diff"})])
        rows, st = m.read_corpus(files, labels=labels, accepted=accepted, held_ops=frozenset({"op-0"}))
        keys = [(r["metadata"]["op_id"], r["metadata"]["candidate_hash"]) for r in rows if r["metadata"]["candidate_hash"]]
        assert len(keys) == len(set(keys))
        for r in rows:
            assert r["metadata"]["should_train"] and m.is_genuine_row(r["metadata"])
            assert m.schema_admits(r["metadata"], accepted) and r["metadata"]["op_id"] != "op-0"
        assert st.malformed == sum(t.count("{not json") for t in files.values())


@pytest.mark.oracle
def test_reader_agrees_with_reactor(tmp_path, monkeypatch):
    from _reactor import training
    gp = training("grpo_pipeline")
    gr = training("grpo_reward")
    assert (m.GENUINE_DRAW_KINDS, m.CATEGORICAL_STATUSES, m.FLAT_EPS) == (
        gp.GENUINE_DRAW_KINDS, gp.CATEGORICAL_STATUSES, gr._FLAT_EPS)
    rng = random.Random(61)
    for trial in range(60):
        files, labels = _random_corpus(rng)
        d = tmp_path / f"c{trial}"
        d.mkdir()
        for name, text in files.items():
            (d / name).write_text(text, encoding="utf-8")
        held = {"op_ids": ["op-1"], "prompt_sha256": [hashlib.sha256(b"## Task\nC\n").hexdigest().upper()]}
        (d / "holdout.json.txt").write_text(json.dumps(held), encoding="utf-8")
        monkeypatch.setenv("REACTOR_GRPO_HOLDOUT_PATH", str(d / "holdout.json.txt"))
        admit = rng.random() < 0.7
        monkeypatch.setenv("REACTOR_GRPO_ADMIT_CATEGORICAL_RETRIES", "1" if admit else "0")
        monkeypatch.setattr(gp, "load_landing_labels", lambda _dir, labels=labels: labels)
        accepted = rng.choice([None, frozenset({"2b.1-diff", "2b.1"})])
        trainable, genuine = rng.random() < 0.8, rng.random() < 0.8
        real = list(gp.iter_trajectory_rows(d, trainable_only=trainable, genuine_only=genuine,
                                            output_schemas=accepted))
        mine, _ = m.read_corpus(files, labels=labels, accepted=accepted, held_ops=frozenset({"op-1"}),
                                held_prompts=frozenset({hashlib.sha256(b"## Task\nC\n").hexdigest()}),
                                trainable_only=trainable, genuine_only=genuine,
                                admit_categorical_retries=admit)
        assert mine == real


@pytest.mark.oracle
def test_gate_agrees_with_reactor_preflight(tmp_path, monkeypatch):
    from _reactor import script, training
    gp = training("grpo_pipeline")
    pre = script("grpo_preflight")

    def verify_group(texts, prompt=""):
        return [types.SimpleNamespace(score=(len(t) % 3) / 2.0) for t in texts]

    stub = types.ModuleType("reactor_core.training.grpo_verifier")
    stub.verify_group = verify_group
    monkeypatch.setitem(sys.modules, "reactor_core.training.grpo_verifier", stub)
    monkeypatch.delenv("REACTOR_GRPO_OUTPUT_SCHEMAS", raising=False)
    monkeypatch.delenv("REACTOR_GRPO_HOLDOUT_PATH", raising=False)
    monkeypatch.setattr(gp, "load_landing_labels", lambda _dir: {})
    rng = random.Random(62)
    for trial in range(40):
        files, _ = _random_corpus(rng)
        d = tmp_path / f"g{trial}"
        d.mkdir()
        for name, text in files.items():
            (d / name).write_text(text, encoding="utf-8")
        min_group, min_spread = rng.choice([2, 3]), rng.choice([0.0, 0.6])
        real = pre.analyse(d, min_group=min_group, trainable_only=True, min_spread=min_spread)
        rows, _ = m.read_corpus(files, labels={})
        mine = m.analyse(rows, key=gp.task_group_key,
                         score_group=lambda t, p: [v.score for v in verify_group(t, p)],
                         min_group=min_group, min_spread=min_spread)
        for k in ("rows", "prompts", "groups_below_min", "flat_groups", "trainable_groups", "trainable_prompts"):
            assert mine[k] == real[k], k
