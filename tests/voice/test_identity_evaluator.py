"""AdversarialEvaluator, step 3a: the identity evaluation.

Device mapping (a channel translation from the owner's own speech through a
device, scored leave-one-out), the threshold as a continuous function of SNR
(human location/scale, synthetic tail, never below the synthetic threshold,
never extrapolating leniency), the human hard bound, false-reject curves,
and the record the calibration carries. Synthetic embeddings: a known
template, a known channel shift, known noise."""
from __future__ import annotations

import numpy as np
import pytest

from backend.audio import mac_voice_loop as mvl
from backend.voice_unlock import identity_evaluator as ie
from backend.voice_unlock import voiceprint_calibration as cal
from backend.voice_unlock import voiceprint_ledger as vl

RAW = mvl.CLIENT
SPEAKER = "speaker_primary"
DIM = 192
TARGETS = {"act": 0.002, "read": 0.01}
RNG = np.random.default_rng(7)


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "vp"))
    vl.reset_voiceprint_ledger()
    yield
    vl.reset_voiceprint_ledger()


def unit(v):
    v = np.asarray(v, np.float64)
    return v / np.linalg.norm(v)


def rand(seed):
    return unit(np.random.default_rng(seed).standard_normal(DIM))


TEMPLATE = rand(1)
CHANNEL = 0.9 * rand(2)                       # the built-in microphone's move


def owner_on_device(n, seed, noise=0.35, channel=CHANNEL):
    rng = np.random.default_rng(seed)
    return [unit(TEMPLATE + channel + noise * unit(rng.standard_normal(DIM))) for _ in range(n)]


class State:
    def __init__(self, device="The operator's AirPods"):
        v = vl.Version(seq=1, event="enroll", speaker=SPEAKER, channel=RAW, embedding=TEMPLATE.astype(np.float32),
                       digest="d", at=0.0, anchor_seq=1, parent_seq=None, provenance={"device": device})
        self.speaker, self.channel, self.active, self.anchor = SPEAKER, RAW, v, v


class Set:
    def __init__(self, embs, rows):
        self.embeddings, self.rows = np.asarray(embs), rows

    def of_kind(self, kind):
        idx = [i for i, r in enumerate(self.rows) if r["kind"] == kind]
        return self.embeddings[idx] if idx else self.embeddings[:0], [self.rows[i] for i in idx]


def genuine_set(embs, snrs, key="BuiltInMicrophoneDevice", name="MacBook Pro Microphone"):
    return Set(embs, [{"kind": vl.ADV_GENUINE_LIVE, "device_key": key, "device": name, "snr_db": s} for s in snrs])


def synthetic(n=2000, seed=100):
    rng = np.random.default_rng(seed)
    return [unit(rng.standard_normal(DIM)) for _ in range(n)]


def human_set(snrs, closeness, seed=300, key="BuiltInMicrophoneDevice", person="relative-1"):
    """Another person through the device: part of the way toward the owner,
    further the noisier (noise draws voices together)."""
    rng = np.random.default_rng(seed)
    embs = [unit(c * TEMPLATE + CHANNEL + (1 - c) * 1.2 * unit(rng.standard_normal(DIM)))
            for c in closeness]
    return Set(embs, [{"kind": vl.ADV_HUMAN, "device_key": key, "snr_db": s, "person": person} for s in snrs])


# ---------------------------------------------------------------- device mapping

def test_the_mapping_recovers_the_channel_and_scores_leave_one_out():
    state = State()
    embs = owner_on_device(30, seed=3)
    maps = ie.device_maps(state, [genuine_set(embs, [30.0] * 30)])
    dev = maps["BuiltInMicrophoneDevice"]
    assert not dev.root and dev.n_owner == 30
    raw = [vl.cosine(e, TEMPLATE) for e in embs]
    loo = ie.genuine_scores_on(dev, embs, unit(TEMPLATE))
    assert np.mean(loo) > np.mean(raw) + 0.2                       # the channel is removed
    # Leave-one-out is not the in-sample score (a sample never vouches for itself).
    in_sample = [vl.cosine(dev.apply(e), TEMPLATE) for e in embs]
    assert np.mean(in_sample) > np.mean(loo)
    # The root device is keyed by the anchor's device and needs no mapping.
    root = maps["name:The operator's AirPods"]
    assert root.root and root.shift is None and np.allclose(root.apply(TEMPLATE), unit(TEMPLATE))


def test_one_owner_sample_cannot_score_itself():
    state = State()
    embs = owner_on_device(1, seed=4)
    dev = ie.device_maps(state, [genuine_set(embs, [30.0])])["BuiltInMicrophoneDevice"]
    assert ie.genuine_scores_on(dev, embs, unit(TEMPLATE)) == []


def test_the_root_device_is_the_anchors_uid_when_it_has_one():
    s = State()
    s.anchor.provenance["device_key"] = "AA-BB:input"
    assert ie.root_device_key(s) == "AA-BB:input"
    s2 = State()
    s2.anchor.provenance.clear()
    assert ie.root_device_key(s2) == ""


# ---------------------------------------------------------------- the threshold

def test_without_people_the_threshold_is_the_synthetic_one():
    state = State()
    ev = ie.evaluate(state, [genuine_set(owner_on_device(20, 5), [30.0] * 20)], synthetic(), TARGETS)
    dev = ev["BuiltInMicrophoneDevice"]
    for level, far in TARGETS.items():
        lm = dev.levels[level]
        assert lm.human is None and lm.threshold(10.0) == lm.threshold(40.0) == lm.synthetic_threshold
        assert lm.synthetic_threshold == cal.threshold_for_far(dev.synthetic, far)


def test_the_threshold_follows_the_snr_and_never_undercuts_the_synthetic_one():
    state = State()
    snrs = list(np.linspace(8, 40, 20))
    closeness = [0.15 + 0.012 * (40 - s) for s in snrs]           # noisier: closer to the owner
    people = [human_set(snrs, [c + d for c in closeness], seed=500 + i, person=f"p{i}")
              for i, d in enumerate((0.0, 0.02, -0.02))]
    ev = ie.evaluate(state, [genuine_set(owner_on_device(30, 6), list(np.linspace(10, 40, 30))), *people],
                     synthetic(), TARGETS)
    dev = ev["BuiltInMicrophoneDevice"]
    lm = dev.levels["act"]
    assert lm.human is not None and lm.z is not None
    assert lm.threshold(10.0) > lm.threshold(38.0)                 # stricter in noise
    for s in (8.0, 20.0, 40.0):
        assert lm.threshold(s) >= lm.synthetic_threshold
    # Outside the SNR range the people were measured in: the stricter edge.
    edge = max(lm.threshold(8.0), lm.threshold(40.0))
    assert lm.threshold(2.0) == edge and lm.threshold(60.0) == edge and lm.threshold(None) == edge
    # Read is never stricter than act.
    for s in (10.0, 25.0, 40.0):
        assert dev.levels["read"].threshold(s) <= lm.threshold(s)


def test_a_human_clip_above_the_threshold_is_reported_as_a_breach():
    """Each person is held against the threshold fitted WITHOUT them: a
    near-match ("twin") breaches it; ordinary people, held out in turn, do
    not -- the others, with their between-person spread, give the model its
    place and width."""
    state = State()
    snrs = list(np.linspace(15, 35, 8))
    people = [human_set(snrs, [c] * 8, seed=301 + i, person=f"relative-{i}")
              for i, c in enumerate((0.08, 0.10, 0.12, 0.09))]
    near = Set([unit(TEMPLATE + CHANNEL)], [{"kind": vl.ADV_HUMAN, "device_key": "BuiltInMicrophoneDevice",
                                            "snr_db": 21.0, "person": "twin"}])
    ev = ie.evaluate(state, [genuine_set(owner_on_device(10, 8), [20.0] * 10), *people, near], synthetic(), TARGETS)
    breaches = ev["BuiltInMicrophoneDevice"].human_breaches("act")
    assert [b["person"] for b in breaches] == ["twin"]


def test_between_person_spread_widens_a_model_of_few_people():
    """Two people: the between-person variance at its upper bound makes the
    threshold wider (stricter) than four people with the same spread."""
    state = State()
    snrs = list(np.linspace(15, 35, 8))
    two = [human_set(snrs, [c] * 8, seed=401 + i, person=f"p{i}") for i, c in enumerate((0.08, 0.12))]
    four = [human_set(snrs, [c] * 8, seed=401 + i, person=f"p{i}") for i, c in enumerate((0.08, 0.12, 0.08, 0.12))]
    g = genuine_set(owner_on_device(10, 8), [20.0] * 10)
    t2 = ie.evaluate(state, [g, *two], synthetic(), TARGETS)["BuiltInMicrophoneDevice"].levels["act"]
    t4 = ie.evaluate(state, [g, *four], synthetic(), TARGETS)["BuiltInMicrophoneDevice"].levels["act"]
    assert t2.human.people == 2 and t4.human.people == 4
    assert t2.human.between > t4.human.between
    assert t2.threshold(25.0) > t4.threshold(25.0)


def test_one_other_person_held_out_leaves_only_the_synthetic_threshold():
    """With a single other person, holding them out leaves no human model:
    they are held against the synthetic threshold alone -- which people
    through the device can exceed (synthetic voices are the weak model)."""
    state = State()
    p1 = human_set(list(np.linspace(15, 35, 6)), [0.10] * 6, seed=303, person="relative-1")
    ev = ie.evaluate(state, [genuine_set(owner_on_device(10, 8), [20.0] * 10), p1], synthetic(), TARGETS)
    dev = ev["BuiltInMicrophoneDevice"]
    held = dev.level_model("act", TARGETS["act"], without="relative-1")
    assert held.human is None and held.threshold(20.0) == held.synthetic_threshold


def test_file_recordings_are_scored_through_every_device_and_live_ones_through_their_own():
    state = State()
    file_h = Set([rand(50), rand(51)], [{"kind": vl.ADV_HUMAN, "device_key": "file", "snr_db": 30.0,
                                         "person": "p"}] * 2)
    other = Set([rand(52), rand(53)], [{"kind": vl.ADV_HUMAN, "device_key": "OtherMic", "snr_db": 30.0,
                                        "person": "q"}] * 2)
    ev = ie.evaluate(state, [genuine_set(owner_on_device(5, 9), [30.0] * 5), file_h, other], synthetic(300), TARGETS)
    assert len(ev["BuiltInMicrophoneDevice"].human) == 2 and len(ev["name:The operator's AirPods"].human) == 2


# ---------------------------------------------------------------- false rejects

def test_the_false_reject_curve_rises_where_the_owner_is_noisier():
    state = State()
    snrs = list(np.linspace(6, 40, 40))
    embs = [owner_on_device(1, 1000 + i, noise=0.25 + 0.03 * (40 - s))[0] for i, s in enumerate(snrs)]
    ev = ie.evaluate(state, [genuine_set(embs, snrs)], synthetic(), TARGETS)
    dev = ev["BuiltInMicrophoneDevice"]
    assert dev.frr("act", 6.0) >= dev.frr("act", 40.0)
    assert 0.0 <= dev.frr("act", None) <= 1.0


def test_an_unmapped_device_says_what_it_needs():
    state = State()
    sets = [Set([rand(60)], [{"kind": vl.ADV_HUMAN, "device_key": "file", "snr_db": 20.0, "person": "p"}])]
    rep = ie.report(ie.evaluate(state, sets, synthetic(300), TARGETS))
    root = rep["devices"]["name:The operator's AirPods"]
    assert root["device"]["root"] and "needs" not in root
    assert "assumes" in rep and rep["schema"] == ie.SCHEMA


# ---------------------------------------------------------------- the pieces

def test_location_scale_and_the_order_statistic():
    m = ie.LocationScale.fit([10, 20, 30, 40], [0.5, 0.41, 0.3, 0.21])
    assert m.mu(25) == pytest.approx(0.355, abs=0.01) and m.scale(25) > 0 and m.people == 0
    assert ie.LocationScale.fit([10], [0.5]) is None
    assert ie.LocationScale.fit([10, 20], [0.1, 0.2], persons=["a", "a"]) is None     # one person: no spread
    assert ie.line([5, 5, 5], [1, 2, 3]) == (2.0, 0.0)
    vals = list(range(1000))
    assert ie.upper_quantile(vals, 0.01) == 989                    # at most 1% (10 of 1000) at or above
    assert ie.upper_quantile(vals[:50], 0.01) is None              # too few to resolve 1%
    mu, s, z = ie.standardised([1.0, 1.0, 1.0])
    assert s == 0.0 and np.all(z == 0)


# ---------------------------------------------------------------- the record

def test_the_calibration_carries_the_identity_evaluation_and_new_evidence_re_derives(monkeypatch):
    from backend.voice.voiceprint_enrollment import summarize_voiceprint
    from backend.voice_unlock import adversarial_capture as ac

    book = vl.VoiceprintLedger()
    s = summarize_voiceprint([TEMPLATE + 0.2 * rand(100 + i) for i in range(6)], [0.9] * 6)
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=RAW, embedding=s.embedding, stats=s.stats(),
                provenance={"device": "The operator's AirPods"})
    book.append_evidence(vl.EVENT_IMPOSTORS, speaker=vl.ANY_SPEAKER, channel=RAW,
                         embeddings=[e.astype(np.float32) for e in synthetic(600)],
                         provenance={"basis": "synthetic: test"})
    first = cal.recalibrate(SPEAKER, RAW, ledger=book)
    assert first["stats"].get("identity") is None                  # no labelled evidence yet
    embs = owner_on_device(12, 11)
    rows = [{"kind": vl.ADV_GENUINE_LIVE, "origin": "live", "device_key": "BuiltInMicrophoneDevice",
             "device": "MacBook Pro Microphone", "snr_db": 30.0}] * 12
    book.append_evidence(vl.EVENT_ADVERSARIAL, speaker=SPEAKER, channel=RAW,
                         embeddings=[e.astype(np.float32) for e in embs], provenance={"rows": rows})
    second = cal.recalibrate(SPEAKER, RAW, ledger=book)
    ident = second["stats"]["identity"]
    dev = ident["devices"]["BuiltInMicrophoneDevice"]
    assert dev["device"]["mapped"] and dev["genuine"] == 12 and set(dev["levels"]) == {"act", "read"}
    assert second["seq"] > first["seq"]
    # Unchanged evidence: no new record.
    assert cal.recalibrate(SPEAKER, RAW, ledger=book)["seq"] == second["seq"]


def test_status_prints_the_identity_evaluation(monkeypatch, capsys):
    from backend.voice.voiceprint_enrollment import summarize_voiceprint
    from backend.voice_unlock import enroll_voiceprint as cli

    book = vl.VoiceprintLedger()
    s = summarize_voiceprint([TEMPLATE + 0.2 * rand(200 + i) for i in range(6)], [0.9] * 6)
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=RAW, embedding=s.embedding, stats=s.stats(),
                provenance={"device": "The operator's AirPods"})
    book.append_evidence(vl.EVENT_IMPOSTORS, speaker=vl.ANY_SPEAKER, channel=RAW,
                         embeddings=[e.astype(np.float32) for e in synthetic(600)], provenance={"basis": "synthetic: t"})
    rows = [{"kind": vl.ADV_GENUINE_LIVE, "origin": "live", "device_key": "BuiltInMicrophoneDevice",
             "device": "MacBook Pro Microphone", "snr_db": 30.0 + i} for i in range(8)]
    book.append_evidence(vl.EVENT_ADVERSARIAL, speaker=SPEAKER, channel=RAW,
                         embeddings=[e.astype(np.float32) for e in owner_on_device(8, 12)], provenance={"rows": rows})
    cal.recalibrate(SPEAKER, RAW, ledger=book)
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "identity evaluation" in out and "MacBook Pro Microphone [mapped; 8 owner capture(s)]" in out
    assert "[synthetic]" in out and "assumes:" in out
    assert "cascade: not derivable -- no same-voice impostor pairs" in out     # this fixture's clips name no voice


# ---------------------------------------------------------------- the read cascade

def impostor_margins(n_ids=200, per=6, corr=0.8, seed=900):
    """Impostor margins per identity: an identity effect shared by its clips
    (a close impostor's second try is close too) plus clip noise."""
    rng = np.random.default_rng(seed)
    m, ids = [], []
    for k in range(n_ids):
        base = rng.normal(-0.30, 0.10 * corr)
        for _ in range(per):
            m.append(base + np.sqrt(max(0.0, 1 - corr ** 2)) * rng.normal(0, 0.10))
            ids.append(f"v{k}")
    return m, ids


def measured_far(c, margins, ids):
    """Identity-weighted share accepted outright or after a same-identity challenge."""
    by = {}
    for m, i in zip(margins, ids):
        by.setdefault(i, []).append(m)
    rates = []
    for ms in by.values():
        n = len(ms)
        outright = sum(1 for m in ms if c.decide(m) == "accept") / n
        pairs = [(a, b) for x, a in enumerate(ms) for y, b in enumerate(ms) if x != y]
        challenged = sum(1 for a, b in pairs if c.decide(a) == "challenge" and c.decide(a, b) == "accept") / len(pairs)
        rates.append(outright + challenged)
    return float(np.mean(rates))


def test_the_cascade_recovers_owner_rejections_within_the_false_accept_budget():
    imp, ids = impostor_margins()
    rng = np.random.default_rng(901)
    gen = list(rng.normal(0.15, 0.10, 60))            # an owner whose lower tail falls below the single cut
    c = ie.solve_cascade(imp, ids, gen, 0.01)
    assert c is not None and c.active and c.challenge_rate > 0
    assert c.frr < c.frr_single
    assert c.far <= 0.01 + 1e-12 and c.far_strict <= c.far
    assert measured_far(c, imp, ids) == pytest.approx(c.far, abs=1e-9)


def test_correlated_impostor_tries_are_measured_not_assumed_independent():
    """The same impostors with tightly correlated tries need a higher pair bar
    than if each try were independent."""
    gen = list(np.random.default_rng(902).normal(0.15, 0.10, 60))
    tight_imp, tight_ids = impostor_margins(corr=0.98, seed=903)
    loose_imp = list(np.random.default_rng(904).permutation(tight_imp))   # same margins, identity broken up
    tight = ie.solve_cascade(tight_imp, tight_ids, gen, 0.01)
    loose = ie.solve_cascade(loose_imp, tight_ids, gen, 0.01)
    assert tight is not None and loose is not None
    assert measured_far(tight, tight_imp, tight_ids) <= 0.01 + 1e-12
    assert tight.active and loose.active and (tight.strict, tight.grey) == (loose.strict, loose.grey)
    assert tight.pair > loose.pair                    # a repeat of a close voice is not a fresh draw


def test_with_nothing_to_recover_the_cascade_is_the_single_cut():
    imp, ids = impostor_margins()
    gen = list(np.random.default_rng(905).normal(0.6, 0.05, 40))     # far above the cut
    c = ie.solve_cascade(imp, ids, gen, 0.01)
    assert not c.active and c.strict == 0.0 and c.frr == c.frr_single == 0.0 and c.challenge_rate == 0.0


def test_the_cascade_needs_pairs_genuine_samples_and_enough_impostors():
    imp, ids = impostor_margins(n_ids=50, per=1)                       # no same-identity pairs
    assert ie.solve_cascade(imp, ids, [0.1, 0.2], 0.01) is None
    imp, ids = impostor_margins(n_ids=50)
    assert ie.solve_cascade(imp, ids, [0.1], 0.01) is None            # one owner margin
    assert ie.solve_cascade(imp[:20], ids[:20], [0.1, 0.2], 0.01) is None   # cannot resolve 1%


def test_decisions_and_the_leave_one_out_rate():
    c = ie.Cascade(strict=0.1, grey=-0.1, pair=0.0, far_strict=0.0, far=0.0, pairs=1, identities=1,
                   frr=0.0, frr_single=0.0, challenge_rate=0.0)
    assert c.decide(0.2) == "accept" and c.decide(-0.2) == "reject" and c.decide(0.0) == "challenge"
    assert c.decide(0.0, 0.05) == "accept" and c.decide(-0.05, -0.02) == "reject"
    imp, ids = impostor_margins()
    gen = list(np.random.default_rng(906).normal(0.15, 0.10, 30))
    full = ie.solve_cascade(imp, ids, gen, 0.01)
    loo = ie.cascade_frr_loo(imp, ids, gen, 0.01)
    assert loo is not None and loo >= full.frr - 1e-12          # in-sample flatters, never the reverse here
    assert ie.cascade_frr_loo(imp, ids, gen[:2], 0.01) is None


def test_the_report_carries_the_cascade_for_read_only_and_holds_people_to_it():
    state = State()
    syn = synthetic(1200)
    syn_ids = [f"voice{i // 6}" for i in range(len(syn))]
    snrs = list(np.linspace(15, 35, 8))
    people = [human_set(snrs, [c] * 8, seed=700 + i, person=f"p{i}") for i, c in enumerate((0.08, 0.10, 0.12))]
    near = Set([unit(TEMPLATE + CHANNEL), unit(TEMPLATE + CHANNEL + 0.01 * rand(9))],
               [{"kind": vl.ADV_HUMAN, "device_key": "BuiltInMicrophoneDevice", "snr_db": 21.0, "person": "twin"}] * 2)
    evs = ie.evaluate(state, [genuine_set(owner_on_device(20, 13), list(np.linspace(15, 35, 20))), *people, near],
                      syn, TARGETS, synthetic_ids=syn_ids)
    rep = ie.report(evs)
    dev = rep["devices"]["BuiltInMicrophoneDevice"]["levels"]
    assert "cascade" in dev["read"] and "cascade" not in dev["act"]
    casc = dev["read"]["cascade"]
    assert casc is not None and casc["impostor_identities"] == 200 and casc["far"] <= TARGETS["read"] + 1e-12
    assert [b["person"] for b in casc["human_breaches"]] == ["twin"]
    # Without voice identities there are no same-identity pairs: no cascade.
    plain = ie.report(ie.evaluate(state, [genuine_set(owner_on_device(20, 13), [25.0] * 20)], syn, TARGETS))
    why = plain["devices"]["BuiltInMicrophoneDevice"]["levels"]["read"]["cascade"]
    assert why["derivable"] is False and "same-voice impostor pairs" in why["why"]
