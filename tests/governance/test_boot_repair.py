"""A landing JARVIS could not start on is worked out by a strong model, fixed as ordinary work, and given up on
in time (governance/boot_repair.py); the files JARVIS starts with are open to the engine only behind that net."""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import claude_lane_transport, landing_boot_watch as watch, policy_file, restart_landings
from backend.core.ouroboros.governance import boot_repair as br
from backend.core.ouroboros.governance import landing_apply, main_promoter as mp, plan_gate as pg, self_landing as sl
from backend.core.ouroboros.governance import protected_zones as zones
from backend.core.ouroboros.governance.autonomy import goal_discovery as gd, proposal_inbox as pi
from backend.core.ouroboros.governance.risk_engine import ChangeType, OperationProfile, RiskEngine, RiskTier

KERNEL, PANEL = "unified_supervisor.py", "backend/core/supervisor/elite_dashboard.py"
PLANTED = "-".join(["sk", "ant", "api03", "Ab3dEf6hIj" * 9])            # shaped like a key, and not one
ANSWER = json.dumps({"cause": "panel is used before it is made", "file": KERNEL, "fix": "make it first"})


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=root,
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(br, "path", lambda: tmp_path / "state" / "boot_repairs.json")
    monkeypatch.setattr(restart_landings, "record_path", lambda: tmp_path / "run" / restart_landings.NAME)
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    return SimpleNamespace(root=root, at=0.0, record=tmp_path / "run" / restart_landings.NAME)


def start(repo, verdict: str, *files: str, last: str = "NameError: name 'panel'", root=None) -> str:
    """A start on a landing of *files*, judged *verdict*."""
    for name in files:
        path = repo.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"X = {repo.at}\nKEY = '{PLANTED}'\n")
    git(repo.root, "add", "-A")
    good = git(repo.root, "rev-parse", "HEAD") if repo.at else ""
    if not good:
        git(repo.root, "commit", "-q", "--allow-empty", "-m", "seed", "--only")
        good = git(repo.root, "rev-parse", "HEAD")
        git(repo.root, "add", "-A")
    git(repo.root, "commit", "-q", "-m", "landing")
    repo.at += 1.0
    tip = git(repo.root, "rev-parse", "HEAD")
    watch.write_record(repo.record, {"root": str(root or repo.root), "good": good, "tip": tip, "verdict": verdict,
                                     "judged_at": repo.at, "said": "the kernel stopped", "last_words": last})
    return tip


class Model:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    async def __call__(self, prompt, **how):
        self.asked.append((prompt, how))
        return self.answers.pop(0)


def propose(repo, *answers):
    model = Model(*answers)
    result = asyncio.run(br.propose(repo.root, think=model))
    assert len(model.asked) == len(answers)                                # asked just as often as expected
    return result, model


# -- a broken start becomes work --------------------------------------------------------------------------------

def test_a_broken_start_is_worked_out_and_proposed_once(repo):
    tip = start(repo, watch.ROLLED_BACK, "README.md", KERNEL, last=f"key {PLANTED}\nNameError: name 'panel'")
    result, model = propose(repo, ANSWER)
    assert result == pi.INBOXED
    (prompt, how), = model.asked
    assert how == {"caller_id": "boot_repair", "max_tokens": br.settings().answer_tokens}
    assert "NameError: name 'panel'" in prompt and "+X = 0.0" in prompt and "the kernel stopped" in prompt
    assert "KEY = " in prompt and PLANTED not in prompt and PLANTED not in br.path().read_text()
    (work,) = pi.pending(repo.root)
    assert (work.producer, work.target_file, work.finding) == ("boot_repair", KERNEL, f"boot:{tip}")
    assert "panel is used before it is made" in work.description and "make it first" in work.description
    assert "NameError" in work.rationale and work.evidence[br.EVIDENCE_KEY]["tip"] == tip
    assert propose(repo)[0] == ""                                          # nothing is asked or proposed again
    from backend.core.ouroboros.governance.autonomy.goal_discovery import model_proposal_work
    assert br.repairs(f"goal:{model_proposal_work(work).goal_id}")         # the job it became is known as a repair
    assert not br.repairs("goal:another") and not br.repairs("")


def test_the_repair_is_chosen_before_findings_and_after_a_failing_test(repo):
    start(repo, watch.ROLLED_BACK, KERNEL)
    propose(repo, ANSWER)
    (work,) = gd._from_proposal_inbox(repo.root)
    assert work.weight == br.settings().goal_weight
    assert policy_file.section("senses")["findings"]["goal_weight"] < work.weight < gd._KIND_WEIGHT["ambient_red"]
    other = pi.Proposal(producer="dream_engine", target_file="a.py", description="x", evidence={br.EVIDENCE_KEY: {}})
    assert br.weight(other) is None and br.weight(pi.Proposal("boot_repair", "a.py", "x")) is None


def test_the_strong_model_is_asked():
    roles = policy_file.section("model_roles")
    assert claude_lane_transport.how_asked("ouroboros:boot_repair")["model"] == roles["tier_high"]


def test_without_an_answer_it_is_asked_again_then_proposed_as_it_is(repo):
    start(repo, watch.ROLLED_BACK, KERNEL)
    assert br.settings().asks == 2
    assert propose(repo, None)[0] == "not worked out yet" and pi.pending(repo.root) == []
    result, model = propose(repo, "no idea")
    assert result == pi.INBOXED and len(model.asked) == 1
    (work,) = pi.pending(repo.root)
    assert "not worked out" in work.description and "NameError" in work.rationale


@pytest.mark.parametrize("answer", ["[]", "{}", '{"cause": "", "file": "a", "fix": "b"}',
                                    '{"cause": "a", "file": "a", "fix": ""}', "} {", None])
def test_what_is_not_an_answer_is_not_taken_for_one(answer):
    assert br._understood(answer) is None


def test_a_file_the_change_did_not_touch_is_not_the_target(repo):
    row = {"files": ["tests/test_a.py", PANEL]}
    assert br._target(row, {"file": "backend/core/spend_pools.py"}) == PANEL
    assert br._target(row, {"file": "tests/test_a.py"}) == PANEL           # the mistake is in the code
    assert br._target({"files": ["tests/test_a.py"]}, {"file": ""}) == "tests/test_a.py"


@pytest.mark.parametrize("verdict", [watch.SETTLED, watch.STOPPED, watch.TIMED_OUT])
def test_a_start_that_did_not_break_proposes_nothing(repo, verdict):
    start(repo, verdict, KERNEL)
    assert propose(repo)[0] == "" and br.gave_up([KERNEL]) == ""


def test_another_checkouts_start_is_not_this_ones(repo, tmp_path):
    start(repo, watch.ROLLED_BACK, KERNEL, root=tmp_path / "elsewhere")
    assert propose(repo)[0] == "" and not br.path().exists()


def test_a_full_inbox_lock_is_tried_again(repo, monkeypatch):
    start(repo, watch.ROLLED_BACK, KERNEL)
    real = pi.submit
    monkeypatch.setattr(pi, "submit", lambda *a, **k: "refused_lock_timeout")
    assert propose(repo, ANSWER)[0] == "refused_lock_timeout"
    monkeypatch.setattr(pi, "submit", real)
    assert propose(repo, ANSWER)[0] == pi.INBOXED


def test_a_cancellation_is_not_swallowed(repo):
    start(repo, watch.ROLLED_BACK, KERNEL)

    async def cancelled(*_a, **_k):
        raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(br.propose(repo.root, think=cancelled))


# -- it stops trying ---------------------------------------------------------------------------------------------

def test_after_the_fixes_allowed_have_broken_the_start_too_the_files_are_a_persons(repo):
    assert br.settings().attempts == 2
    for n in range(2):
        start(repo, watch.ROLLED_BACK, KERNEL, f"tests/test_{n}.py")
        assert propose(repo, ANSWER)[0] == pi.INBOXED
        assert sl.lands_by_itself([KERNEL])
    start(repo, watch.REFUSED, KERNEL)
    assert propose(repo)[0] == ""                                          # not even asked about
    assert "3 time(s) in a row: a person decides" in br.gave_up(["a.py", KERNEL])
    assert not sl.lands_by_itself([KERNEL]) and sl.lands_by_itself(["backend/core/a.py"])
    start(repo, watch.SETTLED, KERNEL)                                     # a person's landing, and it starts
    br.note(repo.root)
    assert br.gave_up([KERNEL]) == "" and sl.lands_by_itself([KERNEL])


def test_a_break_that_starts_well_since_is_not_repaired(repo):
    start(repo, watch.ROLLED_BACK, KERNEL)
    br.note(repo.root)
    start(repo, watch.SETTLED, KERNEL)
    assert propose(repo)[0] == ""


def test_what_cannot_be_read_gives_up(repo, monkeypatch):
    br.path().parent.mkdir(parents=True)
    br.path().write_text("{")
    assert "cannot be read" in br.gave_up([KERNEL]) and not sl.lands_by_itself(["backend/core/a.py"])
    br.path().unlink()
    start(repo, watch.ROLLED_BACK, KERNEL)
    br.note(repo.root)
    assert br.gave_up([KERNEL]) == ""
    monkeypatch.setattr(br, "settings", lambda: None)                      # with no settings, one break is enough
    assert "1 time(s)" in br.gave_up([KERNEL]) and propose(repo)[0] == ""


@pytest.mark.parametrize("change", [{"attempts": 0}, {"attempts": True}, {"asks": "2"}, {"goal_weight": 1},
                                    {"answer_tokens": None}])
def test_settings_that_do_not_hold_are_none(monkeypatch, change):
    real = policy_file.section
    held = {**real("landing_promotion")["boot_repair"], **change}
    monkeypatch.setattr(policy_file, "section", lambda n: {"boot_repair": held} if n == "landing_promotion" else real(n))
    assert br.settings() is None


def test_a_start_written_down_once_is_not_read_from_git_again(repo, monkeypatch):
    start(repo, watch.ROLLED_BACK, KERNEL)
    br.note(repo.root)
    monkeypatch.setattr(br, "_changed", lambda *_a: pytest.fail("its commits may be gone by now"))
    br.note(repo.root)
    assert len(br._rows()) == 1


def test_an_apply_writes_the_last_start_down_before_anything_moves(repo):
    start(repo, watch.ROLLED_BACK, KERNEL)
    landing_apply._waiting(repo.root)
    assert [row["files"] for row in br._rows()] == [[KERNEL]]


# -- the files JARVIS starts with ----------------------------------------------------------------------------------

def tier(*files, source=""):
    return RiskEngine().classify(OperationProfile(
        files_affected=[Path(f) for f in files], change_type=ChangeType.MODIFY, blast_radius=1,
        crosses_repo_boundary=False, touches_security_surface=False, touches_supervisor=False,
        test_scope_confidence=1.0, source=source)).tier


@pytest.fixture
def net(monkeypatch):
    held = {"apply_at_restart": True, "start_again_when_put_back": True}
    monkeypatch.setattr(restart_landings, "policy", lambda: held)
    return held


@pytest.mark.parametrize("off", ["apply_at_restart", "start_again_when_put_back", None])
def test_the_kernel_is_open_only_while_a_broken_start_is_put_back(net, monkeypatch, off):
    assert sl.startup_open([KERNEL]) and sl.startup_open([PANEL]) and tier(KERNEL).value < RiskTier.APPROVAL_REQUIRED.value
    assert sl.lands_by_itself([KERNEL, "tests/unit/test_unified_supervisor.py"])
    if off:
        net[off] = False
    else:
        monkeypatch.setattr(restart_landings, "policy", lambda: None)
    assert not sl.startup_open([KERNEL]) and tier(KERNEL) is RiskTier.BLOCKED and not sl.lands_by_itself([KERNEL])


@pytest.mark.parametrize("files", [["x/unified_supervisor.py"], [KERNEL, "unified_supervisor_helper.py"], [],
                                   ["Unified_Supervisor.py"], ["x/../unified_supervisor.py"],
                                   ["tests/security/test_unified_supervisor.py"]])
def test_only_the_files_the_policy_names_are_open(net, files):
    assert not sl.startup_open(files)
    if files:
        assert tier(*files) is RiskTier.BLOCKED


def test_a_kernel_file_the_environment_names_stays_blocked(net, monkeypatch):
    monkeypatch.setenv(RiskEngine._ENV_EXTRA_KERNEL, "elite_dashboard,unified_supervisor")
    assert tier(PANEL) is RiskTier.BLOCKED and tier(KERNEL) is RiskTier.BLOCKED


@pytest.mark.parametrize("name", [KERNEL, PANEL])
def test_a_cheaper_model_never_writes_what_jarvis_starts_with(net, name):
    from backend.core.ouroboros.governance import cheaper_model as cm
    assert tier(name) is RiskTier.SAFE_AUTO                                # open to the engine
    found = cm._parse(policy_file.section("model_roles"), policy_file.section("budget")["downgrade"])
    assert cm.effective_risk(RiskTier.SAFE_AUTO, [name], found) is RiskTier.BLOCKED


def test_the_kernel_beside_the_engine_or_a_secret_is_still_held(net):
    assert tier(KERNEL, "backend/core/ouroboros/governance/risk_engine.py").value >= RiskTier.APPROVAL_REQUIRED.value
    assert tier(KERNEL, "backend/core/secret_vault.py") is RiskTier.BLOCKED


def test_a_policy_that_names_none_opens_none(monkeypatch, net):
    real = policy_file.section
    held = real("landing_promotion")
    held = {**held, "by_itself": {**held["by_itself"], "startup": []}}
    monkeypatch.setattr(policy_file, "section", lambda n: held if n == "landing_promotion" else real(n))
    assert sl.rule() is not None and not sl.startup_open([KERNEL])
    held["by_itself"] = {**held["by_itself"], "startup": "all"}
    assert sl.rule() is None


def test_the_operation_is_not_blocked_for_the_name_of_an_open_file(net):
    from backend.core.ouroboros.governance.orchestrator import GovernedOrchestrator
    me = SimpleNamespace(_config=SimpleNamespace(project_root=Path(".")))

    def touches(*names):
        ctx = SimpleNamespace(target_files=names, signal_source="", intake_evidence_json="")
        return GovernedOrchestrator._build_profile(me, ctx).touches_supervisor
    assert not touches(KERNEL) and not touches(PANEL)
    assert touches(KERNEL, "backend/core/supervisor/update_engine.py")


def test_what_puts_jarvis_back_is_not_the_engines_to_change():
    for name in ("landing_boot_watch", "restart_landings", "kernel_checkout"):
        assert zones.zone_of_name(f"backend/core/{name}.py") and not sl.lands_by_itself([f"backend/core/{name}.py"])
    assert not sl.lands_by_itself(["backend/core/ouroboros/governance/boot_repair.py"])


def test_a_startup_file_lands_only_at_a_restart(repo):
    start(repo, watch.SETTLED, KERNEL)
    base, sha = "main~1", git(repo.root, "rev-parse", "HEAD")
    mgr = SimpleNamespace(_repo_root=repo.root)

    def waits(sha, at_restart=False):
        return asyncio.run(mp._waits_for_a_restart(mgr, git(repo.root, "rev-parse", base), sha, at_restart))
    assert waits(sha) == f"JARVIS starts with {KERNEL}: applied at the next restart, which is watched"
    assert waits(sha, at_restart=True) == ""
    start(repo, watch.SETTLED, "backend/core/a.py")
    assert waits(git(repo.root, "rev-parse", "HEAD")) == ""


def test_the_promoter_keeps_it_as_ready_and_the_apply_says_it_is_a_restart(repo, monkeypatch):
    from backend.core.ouroboros.governance import ready_landings
    start(repo, watch.SETTLED, KERNEL)
    sha, seen = git(repo.root, "rev-parse", "HEAD"), []

    async def nothing(*_a, **_k):
        return None

    async def free(_mgr):
        return ""

    async def named(*_a):
        return ("branch", "") if len(_a) > 1 else git(repo.root, "rev-parse", "HEAD~1")
    for name, stand in (("_held_for_a_person", nothing), ("_held_for_a_failed_boot", nothing), ("_kernel_holding", free),
                        ("resolve_target_branch", named), ("resolve_source_branch", named)):
        monkeypatch.setattr(mp, name, stand)
    out = asyncio.run(mp.promote_landing(sha, manager=SimpleNamespace(_repo_root=repo.root)))
    assert out.verdict.state == mp.HELD_KERNEL_RUNNING and "next restart" in out.verdict.detail
    assert [r["sha"] for r in ready_landings.all_records(repo.root)] == [sha]

    async def landing(_sha, **how):
        seen.append(how)
        return SimpleNamespace(verdict=SimpleNamespace(promoted=True, detail=""))
    monkeypatch.setattr(mp, "promote_landing", landing)
    assert landing_apply._promote(sha) == ("promoted", "") and seen == [{"at_restart": True}]


# -- its plan needs nobody either ------------------------------------------------------------------------------------

def test_the_plan_of_work_that_lands_by_itself_needs_nobody(net, monkeypatch):
    monkeypatch.setattr(pg, "_plan_mode", lambda _ctx: False)
    plan = SimpleNamespace(skipped=False, complexity="architectural")
    found = SimpleNamespace(enabled=True, routes=frozenset({"complex"}), complexities=frozenset({"architectural"}))

    def asks(*files, now=False):
        ctx = SimpleNamespace(provider_route="complex", task_complexity="heavy_code", target_files=files)
        return pg.needs_person(ctx, plan, now, found)
    assert not asks("backend/core/a.py") and not asks(KERNEL)
    assert asks("backend/core/spend_pools.py") and asks()
    assert asks("backend/core/a.py", now=True)                             # a person asked to see plans
    monkeypatch.setattr(pg, "_plan_mode", lambda _ctx: True)
    assert asks("backend/core/a.py")


def test_the_sentinel_asks_before_it_looks_for_work():
    import inspect
    from backend.core.ouroboros.governance.autonomy import sentinel_loop
    source = inspect.getsource(sentinel_loop)
    assert 0 < source.index("await boot_repair.propose(") < source.index("await gd.discover(")
