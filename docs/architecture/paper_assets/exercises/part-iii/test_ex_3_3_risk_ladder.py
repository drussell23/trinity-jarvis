"""Tests for Exercise 3.3. Run: pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_3"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_3_3_risk_ladder")


def live(*paths):
    return m.classify(m.build_profile(list(paths)))


def P(files, **kw):
    base = dict(change_type="MODIFY", blast_radius=len(files), crosses_repo_boundary=False,
                touches_security_surface=False, touches_supervisor=False, test_scope_confidence=0.8)
    base.update(kw)
    return m.Profile(files=tuple(files), **base)


def test_build_profile_matches_the_live_heuristics():
    p = m.build_profile(["backend/Core/Author_Names.py", "x/router.py"])
    assert p.change_type == "MODIFY" and p.blast_radius == 2 and p.source == ""
    assert p.touches_security_surface and p.is_core_orchestration_path and not p.touches_supervisor
    assert p.test_scope_confidence == 0.8 and not p.crosses_repo_boundary and not p.is_dependency_change
    assert m.build_profile([]).blast_radius == 0


def test_a_dependency_manifest_reaches_a_person():
    """The live builder asks whether an op edits a dependency manifest (since 2026-12-11)."""
    asked = []

    def manifest(paths):
        asked.append(tuple(paths))
        return "requirements.txt" in paths

    v = m.classify(m.build_profile(["requirements.txt"], manifest))
    assert (v.tier, v.reason_code, v.requires_human) == ("APPROVAL_REQUIRED", "dependency_change", True)
    assert v.review_demands == ("dependency_change",)
    assert not m.build_profile(["docs/guide.md"], manifest).is_dependency_change
    assert asked == [("requirements.txt",), ("docs/guide.md",)]


@pytest.mark.parametrize("paths, tier, reason", [
    (["docs/guide.md"], "SAFE_AUTO", "all_checks_passed"),
    (["a.py", "b.py"], "NOTIFY_APPLY", "multi_file_change"),
    (["backend/core/router.py"], "NOTIFY_APPLY", "core_path_modification"),
    (["a.py", "b.py", "c.py"], "APPROVAL_REQUIRED", "too_many_files"),
    ([f"m{i}.py" for i in range(6)], "APPROVAL_REQUIRED", "blast_radius_exceeded"),   # rule 7 before rule 8
    (["unified_supervisor.py"], "BLOCKED", "touches_kernel"),
    (["backend/supervisor_utils.py"], "BLOCKED", "touches_supervisor"),               # profile rule 1
    (["backend/core/cancel_token.py"], "BLOCKED", "touches_security"),                # sentinel over-match
    (["backend/Core/Author_Names.py"], "BLOCKED", "touches_security_surface"),       # profile keyword, not a sentinel
    (["backend/core/ouroboros/governance/gate_runner.py"], "BLOCKED", "self_modification_unsanctioned_source"),
    (["foo/.git/config"], "SAFE_AUTO", "all_checks_passed"),                          # .git/ is not in the risk engine
    ([".jarvis/roadmap.yaml"], "BLOCKED", "self_modification_unsanctioned_source"),
    ([".env.local"], "BLOCKED", "touches_security"),
])
def test_live_profile_verdicts(paths, tier, reason):
    v = live(*paths)
    assert (v.tier, v.reason_code) == (tier, reason)


OPEN = ("unified_supervisor.py",)        # a stand-in for the operator's policy list


def opened(files):
    return bool(files) and all(str(f) in OPEN for f in files)


@pytest.mark.parametrize("paths, tier, reason", [
    (["unified_supervisor.py"], "SAFE_AUTO", "all_checks_passed"),
    (["unified_supervisor.py", "docs/a.md"], "NOTIFY_APPLY", "multi_file_change"),
    (["x/unified_supervisor.py"], "BLOCKED", "touches_kernel"),                       # another spelling stays closed
    (["unified_supervisor.py", "x/unified_supervisor.py"], "BLOCKED", "touches_kernel"),   # one closed file closes it
    (["unified_supervisor.py", "backend/supervisor_utils.py"], "BLOCKED", "touches_supervisor"),
    (["unified_supervisor.py", "auth/x.py"], "BLOCKED", "touches_security"),          # opening lowers no other rule
    (["unified_supervisor.py", ".jarvis/r.yaml"], "BLOCKED", "self_modification_unsanctioned_source"),
])
def test_a_startup_file_the_policy_opens(paths, tier, reason):
    v = m.classify(m.build_profile(paths, startup_open=opened), startup_open=opened)
    assert (v.tier, v.reason_code) == (tier, reason)


def test_startup_open_is_asked_about_the_kernel_files_only():
    asked = []

    def ask(files):
        asked.append([str(f) for f in files])
        return True

    m.classify(P(["a.py", "unified_supervisor.py", "x/unified_supervisor.py"]), startup_open=ask)
    assert asked == [["unified_supervisor.py", "x/unified_supervisor.py"]]
    asked.clear()
    m.classify(P(["a.py"]), startup_open=ask)
    assert asked == []


def test_sources_and_the_sanctioned_path():
    gov = ["backend/core/ouroboros/governance/risk_engine.py"]
    v = m.classify(P(gov, source="architecture"))
    assert (v.tier, v.reason_code, v.review_demands) == ("APPROVAL_REQUIRED", "architecture_self_modification",
                                                         ("architecture_self_modification",))
    assert m.classify(P(gov, source=" exploration ")).reason_code == "exploration_self_modification"
    assert m.classify(P(["auth/x.py"], source="roadmap")).reason_code == "exploration_touches_security"
    assert m.classify(P(["unified_supervisor.py"], source="architecture")).reason_code == "architecture_touches_kernel"
    assert m.classify(P(["a.py"], source="exploration", blast_radius=4)).reason_code == "exploration_blast_radius_exceeded"
    v = m.classify(P(["a.py"], source="architecture", crosses_repo_boundary=True))
    assert (v.reason_code, v.requires_human) == ("architecture_cross_repo", True)


def test_general_rule_order_and_mandates():
    v = m.classify(P(["a.py"], change_type="DELETE", is_dependency_change=True))
    assert (v.reason_code, v.requires_human) == ("delete_operation", True)
    assert m.classify(P(["a.py"], crosses_repo_boundary=True, change_type="DELETE")).reason_code == "crosses_repo_boundary"
    assert m.classify(P(["e.py"], is_core_orchestration_path=True, change_type="RENAME")).reason_code == "core_path_structural_change"
    v = m.classify(P(["a.py"], test_scope_confidence=0.7499))
    assert (v.tier, v.reason_code, v.review_demands) == ("APPROVAL_REQUIRED", "low_test_confidence", ())
    assert m.classify(P(["a.py"], test_scope_confidence=0.75)).reason_code == "all_checks_passed"
    assert m.classify(P(["a.py"], change_type="CREATE")).reason_code == "new_file_created"
    assert m.classify(P(["a.py"], blast_radius=5)).reason_code == "all_checks_passed"


def test_cage_guard_is_consulted_only_when_needed():
    calls = []

    def guard(files):
        calls.append(tuple(files))
        return "tests/governance/test_cage.py" in files

    v = m.classify(P(["tests/governance/test_cage.py"]), guard)
    assert v.reason_code == "self_modification_unsanctioned_source" and len(calls) == 1
    calls.clear()
    m.classify(P(["backend/core/ouroboros/governance/x.py"]), guard)
    m.classify(P(["secret.txt"]), guard)
    assert calls == []                                   # short-circuited before the disk check
    assert m.classify(P(["docs/a.md"]), guard).reason_code == "all_checks_passed" and len(calls) == 1


def test_merge_review_demands_is_an_ordered_add_only_union():
    assert m.merge_review_demands(("a", "", "b"), ["b", "c", "", "a", "d"]) == ("a", "b", "c", "d")
    assert m.merge_review_demands((), ()) == ()
    assert m.merge_review_demands(None, ["x"]) == ("x",)


POOL = ["docs/a.md", "backend/x.py", "backend/core/router.py", "unified_supervisor.py",
        "backend/supervisor_util.py", "auth/login.py", "backend/Auth.py", "lib/tokenizer.py",
        "backend/core/ouroboros/governance/op_context.py", "backend/core/ouroboros/cli/main.py",
        ".jarvis/order2_manifest.yaml", "tests/governance/test_cage.py", "tests/test_new.py",
        "conftest.py", "foo/.git/config", "src/engine_x.py", "a.py", "b.py", "c.py"]
MANIFESTS = {"requirements.txt", "web/package.json", "pyproject.toml"}
CAGE = {"tests/governance/test_cage.py", "conftest.py"}
SOURCES = ["", "architecture", "exploration", "roadmap", "test_failure", " backlog "]


def _random_profile(rng):
    files = rng.sample(POOL, rng.randint(1, 7))
    return P(files, change_type=rng.choice(m.CHANGE_TYPES), blast_radius=rng.randint(0, 8),
             crosses_repo_boundary=rng.random() < 0.15, touches_security_surface=rng.random() < 0.1,
             touches_supervisor=rng.random() < 0.1, test_scope_confidence=rng.choice([0.5, 0.75, 0.8, 0.95]),
             is_dependency_change=rng.random() < 0.1, is_core_orchestration_path=rng.random() < 0.3,
             source=rng.choice(SOURCES))


def test_self_protection_is_a_floor_property():
    rng = random.Random(33)
    for _ in range(400):
        p = _random_profile(rng)
        v = m.classify(p, lambda fs: any(f in CAGE for f in fs))
        protected = any(s in f for f in p.files for s in m.KERNEL_SENTINELS + m.SECURITY_SENTINELS + m.SELF_MOD_SENTINELS) \
            or any(f in CAGE for f in p.files)
        if protected:
            # No profile flag can lower a protected op below APPROVAL_REQUIRED, and only the sanctioned
            # source gets that far.
            assert v.tier in ("BLOCKED", "APPROVAL_REQUIRED")
            assert (v.tier == "APPROVAL_REQUIRED") == (p.source.strip() == "architecture" and not any(
                s in f for f in p.files for s in m.KERNEL_SENTINELS + m.SECURITY_SENTINELS))
        assert v.tier in m.TIERS and v.review_demands == ((v.reason_code,) if v.requires_human else ())


@pytest.mark.oracle
def test_agrees_with_the_real_risk_engine(monkeypatch):
    re_ = pytest.importorskip("backend.core.ouroboros.governance.risk_engine")
    for var in ("OUROBOROS_BLAST_RADIUS_THRESHOLD", "OUROBOROS_MAX_FILES_THRESHOLD",
                "OUROBOROS_TEST_CONFIDENCE_THRESHOLD", "JARVIS_RISK_KERNEL_EXTRA_SENTINELS",
                "JARVIS_RISK_SELF_MOD_EXTRA_SENTINELS", "JARVIS_RISK_SECURITY_EXTRA_SENTINELS",
                "JARVIS_RISK_CAGE_GUARD_EXTRA_DIRS"):
        monkeypatch.delenv(var, raising=False)
    from pathlib import Path
    E = re_.RiskEngine
    assert m.KERNEL_SENTINELS == E._KERNEL_SENTINELS_BASE and m.SELF_MOD_SENTINELS == E._SELF_MOD_SENTINELS_BASE
    assert m.SECURITY_SENTINELS == E._SECURITY_SENTINELS_BASE
    assert m.SANCTIONED_SELF_MOD_SOURCES == E._SANCTIONED_SELF_MOD_SOURCES
    assert m.UNTRUSTED_SELF_MOD_SOURCES == E._UNTRUSTED_SELF_MOD_SOURCES
    assert m.TIERS == tuple(t.name for t in re_.RiskTier) and m.CHANGE_TYPES == tuple(c.name for c in re_.ChangeType)
    landing = pytest.importorskip("backend.core.ouroboros.governance.self_landing")
    monkeypatch.setattr(landing, "startup_open", opened)                 # no policy file: the same stand-in
    eng = E()
    eng._guards_the_cage = lambda fs, root: any(f in CAGE for f in fs)   # no disk: a stub, as in the exercise
    rng = random.Random(330)
    for _ in range(600):
        p = _random_profile(rng)
        real = eng.classify(re_.OperationProfile(
            files_affected=[Path(f) for f in p.files], change_type=re_.ChangeType[p.change_type],
            blast_radius=p.blast_radius, crosses_repo_boundary=p.crosses_repo_boundary,
            touches_security_surface=p.touches_security_surface, touches_supervisor=p.touches_supervisor,
            test_scope_confidence=p.test_scope_confidence, is_dependency_change=p.is_dependency_change,
            is_core_orchestration_path=p.is_core_orchestration_path, source=p.source))
        mine = m.classify(p, lambda fs: any(f in CAGE for f in fs), opened)
        assert (mine.tier, mine.reason_code, mine.requires_human) == (real.tier.name, real.reason_code, real.requires_human), p
        assert mine.review_demands == real.review_demands


@pytest.mark.oracle
def test_merge_review_demands_agrees_with_the_real_one():
    oc = pytest.importorskip("backend.core.ouroboros.governance.op_context")
    rng = random.Random(332)
    for _ in range(50):
        a = [rng.choice("abc") for _ in range(rng.randint(0, 4))]
        b = [rng.choice("abcd ") .strip() for _ in range(rng.randint(0, 4))]
        assert m.merge_review_demands(a, b) == oc.merge_review_demands(a, b)


@pytest.mark.oracle
def test_build_profile_agrees_with_the_live_builder(monkeypatch, tmp_path):
    rng = random.Random(331)
    orch = pytest.importorskip("backend.core.ouroboros.governance.orchestrator")
    monkeypatch.delenv("JARVIS_DELEGATED_PROVENANCE_ENABLED", raising=False)
    from backend.core.ouroboros.governance import self_landing
    monkeypatch.setattr(self_landing, "startup_open", opened)
    from types import SimpleNamespace
    live_self = SimpleNamespace(_config=SimpleNamespace(project_root=str(tmp_path)))
    for _ in range(100):
        paths = rng.sample(POOL + sorted(MANIFESTS), rng.randint(0, 5))
        rp = orch.Orchestrator._build_profile(live_self, SimpleNamespace(target_files=tuple(paths)))
        mp = m.build_profile(paths, lambda ps: any(p in MANIFESTS for p in ps), opened)
        assert (mp.blast_radius, mp.touches_security_surface, mp.touches_supervisor, mp.is_core_orchestration_path,
                mp.test_scope_confidence, mp.is_dependency_change, mp.change_type, mp.source) == (
            rp.blast_radius, rp.touches_security_surface, rp.touches_supervisor, rp.is_core_orchestration_path,
            rp.test_scope_confidence, rp.is_dependency_change, rp.change_type.name, rp.source)
