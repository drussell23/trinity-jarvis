"""The readiness report judges against the operator's targets, by upper bounds,
and never rounds an unproven criterion up to a pass."""
from __future__ import annotations

import pytest

from backend.voice_unlock import biometric_readiness as br
from backend.voice_unlock import voiceprint_calibration as vc


def _channel(far_up_act=0.001, far_up_read=0.005):
    return {"n_genuine": 15, "levels": {
        "act": {"threshold": 0.3, "far": 0.0005, "far_upper95": far_up_act, "frr": 0.0, "target_far": 0.002},
        "read": {"threshold": 0.2, "far": 0.004, "far_upper95": far_up_read, "frr": 0.0, "target_far": 0.01}}}


def _identity(device="MacBook Pro Microphone", *, genuine=200, frr=0.0, basis="human+synthetic",
              breaches=(), needs=None):
    lv = {"basis": basis, "frr_unconditional": frr, "human_breaches": list(breaches),
          "human_model": {"people": 6} if basis == "human+synthetic" else None, "curve": []}
    d = {"device": {"name": device, "root": True, "mapped": True}, "genuine": genuine,
         "levels": {"act": dict(lv), "read": dict(lv)}}
    if needs:
        d["needs"] = needs
    return {"devices": {device: d}}


def _liveness(device="MacBook Pro Microphone", *, live=200, frr=0.0, accepted=0.0, checked=True, breaches=()):
    return {"models": {device: {"device": device, "derivable": True, "live": live, "replay": 40,
                                "levels": {"act": {"frr": frr, "apcer_in_sample": accepted}},
                                "source_holdout": {"checked": checked, "breaches": list(breaches),
                                                   "why": "one source only"}}}}


def _one(result, level):
    return next(r for r in result if r.level == level)


def _crit(r, name):
    return next(c for c in r.criteria if c.name == name)


def test_a_device_with_every_criterion_shown_is_ready():
    r = _one(br.assess(_channel(), _identity(), _liveness()), "act")
    assert r.ready and r.verdict == "READY", [(c.name, c.verdict, c.detail) for c in r.criteria]


def test_synthetic_impostors_alone_never_pass_false_accepts():
    r = _one(br.assess(_channel(), _identity(basis="synthetic"), _liveness()), "act")
    c = _crit(r, "false accepts (people)")
    assert c.verdict == br.NOT_SHOWN and "--kind human" in c.next_step
    assert not r.ready


def test_no_identity_evaluation_is_not_a_pass_even_with_a_low_channel_rate():
    r = _one(br.assess(_channel(), None, None), "act")
    assert _crit(r, "false accepts (people)").verdict == br.NOT_SHOWN
    assert not r.ready


def test_a_person_reaching_the_threshold_fails():
    r = _one(br.assess(_channel(), _identity(breaches=[{"person": "p1"}]), _liveness()), "act")
    assert _crit(r, "false accepts (people)").verdict == br.FAIL and r.verdict == br.FAIL


def test_no_refusals_on_too_few_samples_is_not_shown_and_names_how_many():
    r = _one(br.assess(_channel(), _identity(genuine=30), _liveness()), "act")
    c = _crit(r, "owner refused")
    assert c.verdict == br.NOT_SHOWN
    assert f"at least {br.samples_to_show(vc.max_frr('act'))}" in c.detail


def test_a_measured_refusal_rate_above_the_cap_fails():
    r = _one(br.assess(_channel(), _identity(genuine=100, frr=0.08), _liveness()), "act")
    assert _crit(r, "owner refused").verdict == br.FAIL


def test_the_cap_is_the_operators_setting(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_MAX_FRR_ACT", "0.2")
    assert vc.max_frr("act") == pytest.approx(0.2)
    r = _one(br.assess(_channel(), _identity(genuine=30), _liveness()), "act")
    assert _crit(r, "owner refused").verdict == br.PASS


def test_read_has_no_refusal_cap_unless_the_operator_sets_one(monkeypatch):
    monkeypatch.delenv("JARVIS_VOICE_MAX_FRR_READ", raising=False)
    r = _one(br.assess(_channel(), _identity(), _liveness()), "read")
    assert all(c.name != "owner refused" for c in r.criteria)
    monkeypatch.setenv("JARVIS_VOICE_MAX_FRR_READ", "0.1")
    r = _one(br.assess(_channel(), _identity(), _liveness()), "read")
    assert _crit(r, "owner refused").verdict == br.PASS


def test_an_unmapped_device_says_what_to_capture():
    r = _one(br.assess(_channel(), _identity(needs="owner captures through this device"), _liveness()), "act")
    c = _crit(r, "owner refused")
    assert c.verdict == br.NOT_SHOWN and "owner captures" in c.next_step


def test_no_replays_means_liveness_is_not_shown():
    r = _one(br.assess(_channel(), _identity(), None), "act")
    assert _crit(r, "replays accepted").verdict == br.NOT_SHOWN and not r.ready


def test_a_replay_from_an_unseen_loudspeaker_getting_in_fails():
    r = _one(br.assess(_channel(), _identity(), _liveness(breaches=[{"source": "phone"}])), "act")
    assert _crit(r, "replays accepted").verdict == br.FAIL


def test_unchecked_unseen_loudspeakers_are_not_a_pass():
    r = _one(br.assess(_channel(), _identity(), _liveness(checked=False)), "act")
    assert _crit(r, "replays accepted").verdict == br.NOT_SHOWN


def test_replays_accepted_above_target_fail():
    r = _one(br.assess(_channel(), _identity(), _liveness(accepted=0.01)), "act")
    assert _crit(r, "replays accepted").verdict == br.FAIL


def test_liveness_judges_only_actions():
    r = _one(br.assess(_channel(), _identity(), None), "read")
    assert all(c.name != "replays accepted" for c in r.criteria)


def test_each_device_is_judged_on_its_own():
    ident = _identity("EarPods Microphone", genuine=10)
    ident["devices"].update(_identity()["devices"])
    out = {(r.device, r.level): r for r in br.assess(_channel(), ident, _liveness())}
    assert out[("MacBook Pro Microphone", "act")].ready
    assert not out[("EarPods Microphone", "act")].ready


def test_samples_to_show_is_the_least_n_whose_bound_fits():
    for cap in (0.05, 0.01, 0.2):
        n = br.samples_to_show(cap)
        assert vc._wilson_upper(0, n) <= cap < vc._wilson_upper(0, n - 1)


def test_render_says_when_the_recorded_calibration_is_behind():
    lines = br.render({"assessment": br.assess(_channel(), None, None), "recorded_seq": 7,
                       "recorded_current": False})
    assert any("behind this evidence" in l for l in lines)
    assert not any("behind" in l for l in br.render({"assessment": [], "recorded_current": True}))


def test_a_failed_assessment_is_reported_not_raised():
    assert br.render(br.current("nobody", "nowhere", view=object()))[0].startswith("readiness: not assessed")
