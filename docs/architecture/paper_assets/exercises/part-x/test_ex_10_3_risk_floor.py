"""Tests for Exercise 10.3. Run: pytest docs/architecture/paper_assets/exercises/part-x -k ex_10_3"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

from _exlib import load

m = load("ex_10_3_risk_floor")

UTC = timezone.utc
LA = "America/Los_Angeles"


def at(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=UTC)


@pytest.mark.parametrize("raw, want", [
    ("22-7", (22, 7)), (" 9 - 17 ", (9, 17)), ("0-0", (0, 0)), ("23-0", (23, 0)),
    ("-1-5", None), ("9", None), ("9-24", None), ("a-b", None), ("", None), (None, None),
    ("7-22-3", None),
])
def test_parse_quiet_hours(raw, want):
    assert m.parse_quiet_hours(raw) == want


def test_resolve_tz():
    assert m.resolve_tz(None) is UTC and m.resolve_tz("  ") is UTC and m.resolve_tz("utc") is UTC
    assert m.resolve_tz("Not/AZone") is UTC
    la = m.resolve_tz(LA)
    assert at(2026, 1, 15, 12).astimezone(la).utcoffset() == timedelta(hours=-8)


def test_quiet_hours_wraps_and_defaults_to_utc():
    env = {m.ENV_QUIET_HOURS: "22-7"}
    assert [h for h in range(24) if m.quiet_hours_active(env, at(2026, 6, 1, h))] == \
        [0, 1, 2, 3, 4, 5, 6, 22, 23]
    assert m.quiet_hours_active(env, datetime(2026, 6, 1, 23, 30))          # naive means UTC
    assert not m.quiet_hours_active({}, at(2026, 6, 1, 23))
    assert not m.quiet_hours_active({m.ENV_QUIET_HOURS: "garbage"}, at(2026, 6, 1, 23))
    assert all(m.quiet_hours_active({m.ENV_QUIET_HOURS: "5-5"}, at(2026, 6, 1, h)) for h in range(24))
    nine_five = {m.ENV_QUIET_HOURS: "9-17"}
    assert m.quiet_hours_active(nine_five, at(2026, 6, 1, 9)) and not m.quiet_hours_active(nine_five, at(2026, 6, 1, 17))


def test_quiet_hours_follow_the_operator_zone_across_dst():
    env = {m.ENV_QUIET_HOURS: "22-7", m.ENV_QUIET_HOURS_TZ: LA}
    # 06:30 UTC is 22:30 PST in January but 23:30 PDT in July: quiet both times.
    assert m.quiet_hours_active(env, at(2026, 1, 15, 6, 30)) and m.quiet_hours_active(env, at(2026, 7, 15, 6, 30))
    # 14:30 UTC is 06:30 PST (quiet) but 07:30 PDT (not quiet).
    assert m.quiet_hours_active(env, at(2026, 1, 15, 14, 30))
    assert not m.quiet_hours_active(env, at(2026, 7, 15, 14, 30))

    def quiet_minutes(spec, start, hours):
        e = {m.ENV_QUIET_HOURS: spec, m.ENV_QUIET_HOURS_TZ: LA}
        return sum(m.quiet_hours_active(e, start + timedelta(minutes=i)) for i in range(hours * 60))
    # Local noon to local noon around the 2026 transitions (Exercise 10.4).
    assert quiet_minutes("22-7", at(2026, 3, 7, 20), 23) == 8 * 60
    assert quiet_minutes("22-7", at(2026, 10, 31, 19), 25) == 10 * 60
    assert quiet_minutes("2-3", at(2026, 3, 7, 20), 23) == 0
    assert quiet_minutes("1-2", at(2026, 10, 31, 19), 25) == 120


def test_env_floor_and_session():
    assert m.env_floor({}) is None
    assert m.env_floor({m.ENV_MIN_TIER: " Notify_Apply "}) == "notify_apply"
    assert m.env_floor({m.ENV_MIN_TIER: "bogus"}) is None
    assert m.env_floor({m.ENV_MIN_TIER: "bogus"}, session="notify_apply") == "notify_apply"
    assert m.env_floor({m.ENV_MIN_TIER: "approval_required"}, session="notify_apply") == "approval_required"
    assert m.env_floor({m.ENV_MIN_TIER: "notify_apply"}, session="BLOCKED") == "blocked"
    assert m.env_floor({}, session="nonsense") is None
    assert m.env_floor({m.ENV_MIN_TIER: "critical_elevation"}) == "critical_elevation"


def test_vision_floor_is_upward_only():
    assert m.vision_floor({}) == "notify_apply"
    assert m.vision_floor({m.ENV_VISION_FLOOR: "weird"}) == "notify_apply"
    assert m.vision_floor({m.ENV_VISION_FLOOR: "Blocked"}) == "blocked"
    with pytest.raises(m.RiskFloorConfigError):
        m.vision_floor({m.ENV_VISION_FLOOR: "safe_auto"})
    assert issubclass(m.RiskFloorConfigError, ValueError)


def test_recommended_floor_strictest_wins():
    now = at(2026, 6, 1, 12)
    assert m.recommended_floor({}, now) is None
    assert m.recommended_floor({m.ENV_PARANOIA: " Yes "}, now) == "notify_apply"
    assert m.recommended_floor({m.ENV_PARANOIA: "2"}, now) is None
    assert m.recommended_floor({m.ENV_QUIET_HOURS: "11-13"}, now) == "notify_apply"
    env = {m.ENV_MIN_TIER: "notify_apply", m.ENV_PARANOIA: "1"}
    assert m.recommended_floor(env, now, extra=[lambda: None, lambda: "approval_required"]) == "approval_required"
    assert m.recommended_floor({}, now, signal_source=" Vision_Sensor ") == "notify_apply"
    assert m.recommended_floor({m.ENV_MIN_TIER: "blocked"}, now, extra=[lambda: "approval_required"]) == "blocked"


def test_apply_floor_to_name():
    now = at(2026, 6, 1, 12)
    assert m.apply_floor_to_name("SAFE_AUTO", {m.ENV_PARANOIA: "1"}, now) == ("notify_apply", "notify_apply")
    assert m.apply_floor_to_name("APPROVAL_REQUIRED", {m.ENV_PARANOIA: "1"}, now) == ("APPROVAL_REQUIRED", None)
    assert m.apply_floor_to_name("notify_apply", {m.ENV_PARANOIA: "1"}, now) == ("notify_apply", None)
    assert m.apply_floor_to_name("order_2_governance", {m.ENV_MIN_TIER: "blocked"}, now) == ("order_2_governance", None)
    assert m.apply_floor_to_name("safe_auto", {}, now) == ("safe_auto", None)


def test_config_error_propagates_but_faults_fail_closed_to_the_explicit_floor():
    now = at(2026, 6, 1, 12)
    with pytest.raises(m.RiskFloorConfigError):
        m.apply_floor_to_name("safe_auto", {m.ENV_VISION_FLOOR: "safe_auto"}, now, signal_source="vision_sensor")

    def boom():
        raise RuntimeError("helper fault")
    env = {m.ENV_MIN_TIER: "approval_required", m.ENV_PARANOIA: "1"}
    assert m.apply_floor_to_name("safe_auto", env, now, extra=[boom]) == ("approval_required", "approval_required")
    # The fallback is the EXPLICIT floor only: paranoia mode is lost (Exercise 10.6).
    assert m.apply_floor_to_name("safe_auto", {m.ENV_PARANOIA: "1"}, now, extra=[boom]) == ("safe_auto", None)


def test_random_composition_against_a_model():
    rng = random.Random(60)
    names = list(m.TIER_ORDER)
    for _ in range(500):
        env = {}
        if rng.random() < 0.5:
            env[m.ENV_MIN_TIER] = rng.choice(names + ["bogus", ""])
        if rng.random() < 0.3:
            env[m.ENV_PARANOIA] = rng.choice(["1", "0", "on"])
        if rng.random() < 0.4:
            env[m.ENV_QUIET_HOURS] = f"{rng.randrange(24)}-{rng.randrange(24)}"
        now = at(2026, 6, 1, rng.randrange(24))
        extras = [rng.choice([None] + names[1:]) for _ in range(rng.randint(0, 3))]
        got = m.recommended_floor(env, now, extra=[(lambda v=v: v) for v in extras])
        cands = []
        e = (env.get(m.ENV_MIN_TIER) or "").strip().lower()
        if e in m.TIER_ORDER:
            cands.append(e)
        if env.get(m.ENV_PARANOIA) in ("1", "on"):
            cands.append("notify_apply")
        q = m.parse_quiet_hours(env.get(m.ENV_QUIET_HOURS))
        if q:
            s, t, h = q[0], q[1], now.hour
            if s == t or (s < t and s <= h < t) or (s > t and (h >= s or h < t)):
                cands.append("notify_apply")
        cands += [x for x in extras if x]
        want = max(cands, key=m.TIER_ORDER.get) if cands else None
        assert got == want, (env, now, extras)


# ---- oracle: the real module with every state-reading helper stubbed --------------------------

@pytest.fixture
def real(monkeypatch):
    f = pytest.importorskip("backend.core.ouroboros.governance.risk_tier_floor")
    srf = pytest.importorskip("backend.core.ouroboros.governance.session_risk_floor")
    for k in ("_confidence_floor_for_op", "_governance_boundary_floor", "_convergence_floor",
              "_rehearsal_floor", "_recursion_depth_floor", "_cross_repo_elevation_floor",
              "_trust_narrowing_floor"):
        monkeypatch.setattr(f, k, lambda *a, **kw: None)
    monkeypatch.setattr(f, "get_active_tier_order", lambda: dict(f._ORDER))
    state = {"session": None}
    monkeypatch.setattr(srf, "session_floor", lambda: state["session"])
    for k in (m.ENV_MIN_TIER, m.ENV_PARANOIA, m.ENV_QUIET_HOURS, m.ENV_QUIET_HOURS_TZ, m.ENV_VISION_FLOOR):
        monkeypatch.delenv(k, raising=False)
    return f, state


@pytest.mark.oracle
def test_oracle_constants(real):
    f, _ = real
    assert m.TIER_ORDER == f._ORDER and m.TRUTHY == f._TRUTHY
    assert (m.VISION_SOURCE, m.VISION_HARD_FLOOR) == (f._VISION_SENSOR_SOURCE, f._VISION_SENSOR_HARD_FLOOR)
    assert (m.ENV_MIN_TIER, m.ENV_PARANOIA, m.ENV_QUIET_HOURS, m.ENV_QUIET_HOURS_TZ, m.ENV_VISION_FLOOR) == \
        (f._ENV_MIN_TIER, f._ENV_PARANOIA, f._ENV_QUIET_HOURS, f._ENV_QUIET_HOURS_TZ, f._ENV_VISION_FLOOR)


@pytest.mark.oracle
def test_oracle_same_verdicts_on_random_settings(real, monkeypatch):
    f, state = real
    rng = random.Random(57)
    names = list(m.TIER_ORDER)
    zones = ["", "UTC", LA, "Asia/Kolkata", "Europe/London", "Not/AZone"]
    specs = ["22-7", "9-17", "2-3", "0-0", "1-2", "bad", "23-0"]
    start = at(2026, 1, 1, 0)
    for _ in range(600):
        env = {}
        if rng.random() < 0.4:
            env[m.ENV_MIN_TIER] = rng.choice(names + ["bogus"])
        if rng.random() < 0.3:
            env[m.ENV_PARANOIA] = rng.choice(["1", "0", "true"])
        if rng.random() < 0.6:
            env[m.ENV_QUIET_HOURS] = rng.choice(specs)
        if rng.random() < 0.6:
            env[m.ENV_QUIET_HOURS_TZ] = rng.choice(zones)
        if rng.random() < 0.3:
            env[m.ENV_VISION_FLOOR] = rng.choice(names[1:] + ["junk"])
        session = rng.choice([None, None, "notify_apply", "approval_required", "blocked"])
        source = rng.choice(["", "vision_sensor", "backlog"])
        now = start + timedelta(minutes=rng.randrange(365 * 24 * 60))
        if rng.random() < 0.2:
            now = now.replace(tzinfo=None)
        tier = rng.choice(names + ["ORDER_2_GOVERNANCE"])
        for k in (m.ENV_MIN_TIER, m.ENV_PARANOIA, m.ENV_QUIET_HOURS, m.ENV_QUIET_HOURS_TZ, m.ENV_VISION_FLOOR):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        state["session"] = session
        assert m.quiet_hours_active(env, now) == f.quiet_hours_active(now), (env, now)
        assert m.env_floor(env, session) == f._env_floor()
        try:
            want = f.apply_floor_to_name(tier, now=now, signal_source=source)
        except f.RiskFloorConfigError:
            with pytest.raises(m.RiskFloorConfigError):
                m.apply_floor_to_name(tier, env, now, signal_source=source, session=session)
            continue
        assert m.apply_floor_to_name(tier, env, now, signal_source=source, session=session) == want, (env, tier)


@pytest.mark.oracle
def test_oracle_fail_closed_fallback_drops_paranoia(real, monkeypatch):
    f, _ = real

    def boom(*a, **kw):
        raise RuntimeError("helper fault")
    monkeypatch.setattr(f, "_convergence_floor", boom)
    monkeypatch.setenv(m.ENV_PARANOIA, "1")
    assert f.apply_floor_to_name("safe_auto") == ("safe_auto", None)
    assert m.apply_floor_to_name("safe_auto", {m.ENV_PARANOIA: "1"}, at(2026, 6, 1, 0),
                                 extra=[lambda: boom()]) == ("safe_auto", None)
