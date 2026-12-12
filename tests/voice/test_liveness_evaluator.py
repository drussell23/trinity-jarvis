"""liveness_evaluator -- live versus replay, from the labelled evidence alone.

Simulated evidence (``tests/voice/pad_sim.py``): a live clip is a voice
through one room; a replay is the voice through the recording room, a
loudspeaker's band and the playback room. No microphone, no audio kept."""
from __future__ import annotations

import json

import numpy as np
import pytest

from backend.voice_unlock import liveness_evaluator as le
from backend.voice_unlock import pad_features as pf
from tests.voice import pad_sim as ps

TARGETS = {"read": 0.01, "act": 0.002}
KEY = le.model_key("mic", "raw_tap")


def evaluated(**kw):
    ev = le.evaluate([ps.EvidenceSet(ps.rows(**kw))], TARGETS)
    return ev, le.report(ev, TARGETS)


@pytest.fixture(scope="module")
def three():
    return evaluated()


def measures_of(live, seed, snr, source="phone"):
    return pf.measure(ps.clip(live, seed, snr, source), ps.RATE, basis="raw_tap")


def test_three_sources_give_a_model_that_tells_live_from_replay(three):
    ev, rep = three
    m = rep["models"][KEY]
    assert m["derivable"] and m["live"] == 24 and m["replay"] == 24
    assert m["sources"] == ["phone", "speaker", "tablet"]
    for lv in ("read", "act"):
        assert m["levels"][lv]["apcer_in_sample"] == 0.0
        assert m["levels"][lv]["frr"] < 1.0
    # the wide-band speaker is close to a voice: it costs the owner, and act more than read
    assert m["levels"]["act"]["frr"] >= m["levels"]["read"]["frr"]
    # the stricter target asks for a larger quantile, never a lower bar
    assert m["levels"]["act"]["z"] > m["levels"]["read"]["z"]
    dl = ev[KEY]
    live = [v for s, v in zip(dl.samples, dl.loo) if s.live and v is not None]
    rep_ = [v for s, v in zip(dl.samples, dl.loo) if not s.live and v is not None]
    assert np.mean(live) > np.mean(rep_)


def test_the_threshold_is_set_by_the_hardest_source_not_widened_by_easy_ones(three):
    _, rep = three
    m = rep["models"][KEY]
    locs = m["replay_sources"]
    hardest = max(locs, key=lambda k: locs[k]["location_upper"])
    assert m["levels"]["act"]["hardest_source"] == hardest == "speaker"   # the widest loudspeaker band
    # Adding an easy source (a phone's narrow band) neither widens the bar
    # nor weakens the test against the hard one: the owner is refused at
    # the same rate, and the same source sets it.
    _, only_hard = evaluated(sources=("speaker", "tablet"))
    for lv in ("read", "act"):
        a, b = only_hard["models"][KEY]["levels"][lv], m["levels"][lv]
        assert a["hardest_source"] == b["hardest_source"] == "speaker"
        assert a["frr"] == pytest.approx(b["frr"], abs=1 / 24 + 1e-9)


def test_each_source_is_its_own_hypothesis(three):
    ev, _ = three
    dl = ev[KEY]
    d = dl.discriminant
    assert d.sources == ("phone", "speaker", "tablet")
    s = next(x for x in dl.samples if x.live)
    each = d.llrs(dict(zip(pf.CHANNEL_MEASURES, s.x)), s.snr)
    assert set(each) == set(d.sources) and d.llr(dict(zip(pf.CHANNEL_MEASURES, s.x)), s.snr) == min(each.values())
    # a phone replay is best explained by the phone hypothesis
    lo, hi = d.snr_range
    ph = measures_of(False, 960, (lo + hi) / 2, "phone")
    assert min(d.llrs(ph, (lo + hi) / 2).items(), key=lambda kv: kv[1])[0] == "phone"


def test_the_threshold_is_a_continuous_function_of_snr(three):
    _, rep = three
    curve = rep["models"][KEY]["levels"]["act"]["curve"]
    assert len(curve) > 5 and len({p["threshold"] for p in curve}) > 1
    t = le.Threshold.from_dict(rep["models"][KEY]["levels"]["act"])
    lo, hi = rep["models"][KEY]["discriminant"]["snr_range_db"]
    pts = np.linspace(lo, hi, 7)
    vals = [t.at(x) for x in pts]
    assert all(np.isfinite(vals))
    # a line plus the square root of a line: continuous, no steps
    assert max(abs(np.diff(vals))) < 10 * (abs(t.b) + 1.0) * (pts[1] - pts[0]) + 5.0


def test_judging_a_fresh_clip_live_and_a_fresh_replay_not(three):
    _, rep = three
    record = json.loads(json.dumps(rep))                  # what the ledger holds
    lo, hi = record["models"][KEY]["discriminant"]["snr_range_db"]
    mid = (lo + hi) / 2
    verdicts = [le.judge(record, device_key="mic", measures=measures_of(True, 900 + i, mid + 2), level="act")[0]
                for i in range(4)]
    assert verdicts.count(le.LIVE) >= 2
    phone = le.judge(record, device_key="mic", measures=measures_of(False, 950, mid, "phone"), level="act")
    assert phone[0] == le.NOT_LIVE and "LLR" in phone[1] and phone[2]["llr"] < phone[2]["threshold"]


def test_the_record_round_trips_to_the_same_score(three):
    ev, rep = three
    dl = ev[KEY]
    disc = le.Discriminant.from_dict(json.loads(json.dumps(rep["models"][KEY]["discriminant"])))
    s = dl.samples[0]
    meas = dict(zip(pf.CHANNEL_MEASURES, s.x))
    assert disc.llr(meas, s.snr) == pytest.approx(dl.discriminant.llr(meas, s.snr), rel=1e-6, abs=1e-6)
    t = le.Threshold.from_dict(json.loads(json.dumps(rep["models"][KEY]["levels"]["act"])))
    assert t.at(25.0) == pytest.approx(dl.thresholds["act"].at(25.0), rel=1e-5, abs=1e-5)


def test_a_loudspeaker_not_yet_heard_is_checked_by_holding_each_source_out():
    _, rep = evaluated(sources=("phone", "tablet", "speaker", "live-like"))
    m = rep["models"][KEY]
    h = m["source_holdout"]
    assert h["checked"] and {b["source"] for b in h["breaches"]} >= {"live-like"}
    # a replay the measures cannot tell from a voice costs the owner, never the bar
    assert m["levels"]["act"]["hardest_source"] == "live-like"
    assert m["levels"]["act"]["apcer_in_sample"] == 0.0


def test_one_source_gives_a_model_but_no_hold_out():
    _, rep = evaluated(sources=("phone",))
    m = rep["models"][KEY]
    assert m["derivable"] and not m["source_holdout"]["checked"]
    assert m["levels"]["act"]["frr"] <= 0.2                 # a narrow band is easy to tell from a voice
    assert "another" in m["source_holdout"]["why"]


def test_too_little_evidence_says_what_to_capture(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "10")
    _, rep = evaluated(per_source=3, sources=("phone", "tablet"))
    m = rep["models"][KEY]
    assert not m["derivable"] and "replay --source" in m["why"]
    v, why, _ = le.judge(rep, device_key="mic", measures=measures_of(True, 1, 25.0), level="act")
    assert v == le.UNCONFIRMED and "no liveness model yet" in why
    # live captures only (the operator's evidence today): no model, no verdict but "unconfirmed"
    live_only = [r for r in ps.rows() if r["kind"] == "genuine_live"]
    rep2 = le.report(le.evaluate([ps.EvidenceSet(live_only)], TARGETS), TARGETS)
    assert not rep2["models"][KEY]["derivable"] and "0 replay" in rep2["models"][KEY]["why"]


def test_anything_not_covered_is_unconfirmed_never_live(three):
    _, rep = three
    lo, hi = rep["models"][KEY]["discriminant"]["snr_range_db"]
    live = measures_of(True, 1, (lo + hi) / 2)
    # another microphone, another basis, no record at all
    assert le.judge(rep, device_key="airpods", measures=live, level="act")[0] == le.UNCONFIRMED
    assert le.judge(rep, device_key="mic", measures={**live, "basis": "gate_wav"}, level="act")[0] == le.UNCONFIRMED
    assert le.judge(None, device_key="mic", measures=live, level="act")[0] == le.UNCONFIRMED
    # outside the SNR range both classes were measured in
    v, why, _ = le.judge(rep, device_key="mic", measures={**live, "snr_db": hi + 5}, level="act")
    assert v == le.UNCONFIRMED and "outside" in why
    # a measure the model uses is missing
    v, why, _ = le.judge(rep, device_key="mic", measures={**live, "cpp_mean_db": None}, level="act")
    assert v == le.UNCONFIRMED
    # a malformed record is a fault, and a fault is never liveness
    assert le.judge({"models": {KEY: {"derivable": True}}}, device_key="mic", measures=live,
                    level="act")[0] == le.UNCONFIRMED


def test_measures_that_never_vary_are_left_out(three):
    _, rep = three
    used = rep["models"][KEY]["discriminant"]["features"]
    rows = ps.rows()
    for k in pf.CHANNEL_MEASURES:
        vals = {r["features"][k] for r in rows}
        assert (k in used) == (len(vals) > 1 and None not in vals)
    assert "snr_db" not in used                            # conditioned on, never a cue


def test_the_shared_turn_measure_reads_the_raw_tap_first_then_the_gate_wav():
    x = ps.clip(True, 3, 25.0)
    raw = pf.measure_turn((ps.f32_of(x), ps.RATE), ps.wav_of(x))
    wav = pf.measure_turn(None, ps.wav_of(x))
    assert raw["basis"] == "raw_tap" and wav["basis"] == "gate_wav"
    assert raw["cpp_mean_db"] == pytest.approx(wav["cpp_mean_db"], abs=0.5)
    with pytest.raises(ValueError):
        pf.measure_turn(None, None)
