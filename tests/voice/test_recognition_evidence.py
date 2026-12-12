"""The recogniser's confidence crosses from jarvis-audiod to the turn, and only numbers reach the trace.

jarvis-audiod's decoder already scores every token it emits; ``turn_end`` carries
that as ``recognition`` (JARVISAudio ``RecognitionEvidence``; its Swift side is
tested in JARVIS-Apple/.../RecognitionEvidenceTests.swift). Here: the payload is
read and validated, rides on the turn's ``Utterance``, and the turn trace keeps
the figures -- never a word of what was said or nearly heard.
"""
from __future__ import annotations

import ast
import json
import math
from pathlib import Path

import pytest

from backend.core import command_identity as ci
from backend.voice import recognition as rec

REPO = Path(__file__).resolve().parents[2]

#: As the daemon encodes it (RecognitionEvidence's CodingKeys).
PAYLOAD = {"recognition": {
    "words": [{"text": "what", "confidence": 0.99, "mean_confidence": 0.995, "alternatives": []},
              {"text": "time", "confidence": 0.41, "mean_confidence": 0.41,
               "alternatives": [{"text": "dime", "delta_log_prob": -0.3}, {"text": "tide", "delta_log_prob": -1.2}]},
              {"text": "is", "confidence": 0.97, "mean_confidence": 0.97, "alternatives": []},
              {"text": "it", "confidence": 0.98, "mean_confidence": 0.98, "alternatives": []}],
    "confidence": 0.78, "min_word_confidence": 0.41}}


def test_the_daemons_evidence_is_read_word_by_word():
    r = rec.parse(PAYLOAD)
    assert r is not None and [w.text for w in r.words] == ["what", "time", "is", "it"]
    assert r.min_word_confidence == 0.41 and r.confidence == 0.78 and r.alternatives == 2
    assert r.words[1].alternatives[0] == rec.Alternative("dime", -0.3)


@pytest.mark.parametrize("payload", [
    {}, {"recognition": None}, {"recognition": "x"}, {"recognition": {"words": "x"}},
    {"recognition": {"words": [], "confidence": 1.5, "min_word_confidence": 1}},          # not a probability
    {"recognition": {"words": [], "confidence": float("nan"), "min_word_confidence": 1}},
    {"recognition": {"words": [{"text": "a"}], "confidence": 0.9, "min_word_confidence": 0.9}},   # a word without figures
    {"recognition": {"words": [{"text": "", "confidence": 1, "mean_confidence": 1}], "confidence": 1,
                     "min_word_confidence": 1}},
    "not a dict",
])
def test_evidence_that_does_not_hold_together_is_no_evidence(payload):
    assert rec.parse(payload) is None


def test_a_malformed_alternative_is_left_out_and_a_positive_delta_is_clamped():
    p = json.loads(json.dumps(PAYLOAD))
    p["recognition"]["words"][1]["alternatives"] = [{"text": "dime", "delta_log_prob": 0.4},
                                                    {"text": "", "delta_log_prob": -1}, {"delta_log_prob": -1},
                                                    {"text": "tide", "delta_log_prob": True}]
    r = rec.parse(p)
    assert r.words[1].alternatives == (rec.Alternative("dime", 0.0),)


def test_the_trace_keeps_figures_and_never_the_words():
    r = rec.parse(PAYLOAD)
    m = rec.metrics(r)
    assert m == {"asr_confidence": 0.78, "min_word_conf": 0.41, "asr_words": 4, "asr_alternatives": 2}
    flat = json.dumps(m)
    assert not any(word in flat for word in ("what", "time", "dime", "tide"))
    assert rec.metrics(None) == {}


def test_the_utterance_carries_it_and_says_nothing_without_it():
    r = rec.parse(PAYLOAD)
    u = ci.Utterance(client="mac_voice_loop", spoken=True, recognition=r)
    assert u.recognition is r and ci.Utterance(client="x").recognition is None


def test_the_voice_loop_attaches_it_to_the_turn_and_traces_its_figures():
    """The turn's utterance gets the parsed evidence; the trace gets
    ``recognition.metrics`` of the same evidence (numbers only)."""
    source = (REPO / "backend/audio/mac_voice_loop.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    on_turn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_on_turn")
    calls = [ast.unparse(c) for c in ast.walk(on_turn) if isinstance(c, ast.Call)]
    assert "_recognition.parse(payload)" in calls
    assert "dataclasses.replace(utt, recognition=heard)" in calls
    trace = next(c for c in ast.walk(on_turn) if isinstance(c, ast.Call) and ast.unparse(c.func) == "turn_trace.turn")
    assert any(isinstance(k.value, ast.Call) and ast.unparse(k.value) == "_recognition.metrics(heard)"
               for k in trace.keywords if k.arg is None)
    # dataclasses is the module's own import: a function-local one made the
    # name local to _on_turn, and its earlier use would have raised.
    assert any(isinstance(n, ast.Import) and any(a.name == "dataclasses" for a in n.names) for n in tree.body)
    assert not any(isinstance(n, ast.Import) and any(a.name == "dataclasses" for a in n.names)
                   for n in ast.walk(on_turn))


def test_the_daemon_sends_it_on_turn_end_under_the_key_this_side_reads():
    """jarvis-audiod builds ``turn_end`` by hand beside TurnEnd's Codable
    keys: the evidence must be in that event, under ``recognition``."""
    swift = (REPO / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemon.swift").read_text(encoding="utf-8")
    start = swift.index('emit(["type": "turn_end"')
    event = swift[start:swift.index("precious: true)", start)]
    assert '"recognition": Self.json(t.recognition)' in event
    stt = (REPO / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemon.swift").read_text(encoding="utf-8")
    assert "maxAlternatives: config.sttAlternatives" in stt                  # the model is asked for them

