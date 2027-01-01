"""What the self-development engine may never change by itself, enforced at
two gates from one manifest (``governance/protected_zones.py``).

The change gate is tested against a real git repository made for each test;
nothing here touches the repository it runs in.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core.ouroboros.governance import protected_zones as pz  # noqa: E402

LOCKED = '''def _locked_refusal(undone):
    return {"ok": False, "error": "the screen is locked"}


def open_part():
    return 1
'''


def git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    for rel, text in {"backend/core/spend_ledger.py": "CAP = 5\n", "backend/core/app_hands.py": "X = 1\n",
                      "backend/ghost_hands/cgevent_worker.py": LOCKED, "tests/test_a.py": "def test_a(): pass\n",
                      "docs/notes.md": "notes\n"}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root


def staged(root):
    return asyncio.run(pz.diff_violations(root, "HEAD"))


# ================================================================== the manifest
def test_the_manifest_declares_the_three_layers_and_protects_itself():
    found = pz.manifest()
    assert {z.name for z in found.zones} == {"spend_and_routing", "privacy_and_runtime_safety", "verification_integrity",
                                             "licensing", "native_cpp", "owner_authority", "tier0"}
    for rel in ("backend/core/voice_brain_lane.py", "backend/core/spend_ledger.py", "backend/core/spend_pools.py",
                "backend/core/ouroboros/governance/brain_selection_policy.yaml", "backend/core/secret_vault.py",
                "backend/core/ouroboros/governance/spoken_secrets.py", "backend/core/tainted_fields.py",
                "backend/core/frame_gate.py", "backend/vision/ghost_observation.py",
                "backend/core/redaction/spoken_secrets.py", "backend/core/redaction/egress_redactor.py",
                "backend/core/redaction/entropy.py", "backend/core/redaction/__init__.py",
                "backend/core/ouroboros/governance/egress_redactor.py",
                "backend/core/voice_approval.py", "backend/core/refusal.py",
                "backend/core/ouroboros/governance/protected_zones.py",
                "backend/core/ouroboros/governance/protected_zones.yaml", "tests/conftest.py",
                "tests/core/test_single_model_routing_seam.py", "tests/core/test_nothing_takes_the_cursor.py",
                "tests/governance/test_protected_zones.py", ".github/workflows/ci.yml", ".env", ".env.local"):
        assert pz.zone_of(rel, REPO) is not None, rel


def test_every_spending_file_is_held_so_a_new_one_cannot_be_forgotten():
    files = sorted(path.relative_to(REPO).as_posix() for path in (REPO / "backend/core").glob("spend_*.py"))
    assert len(files) >= 8                                          # an empty search would prove nothing
    found = {rel: pz.zone_of_name(rel) for rel in files}
    assert [rel for rel, held in found.items() if held is None or held.zone != "spend_and_routing"] == []


@pytest.mark.parametrize("name", ["cheaper_model", "budget_desk", "budget_wait", "budget_ask_repl"])
def test_what_applies_the_owners_budget_answers_and_the_model_table_is_held(name):
    held = pz.zone_of_name(f"backend/core/ouroboros/governance/{name}.py")
    assert held is not None and held.zone == "spend_and_routing"


def test_every_path_and_symbol_the_manifest_names_exists():
    """A name that matches nothing protects nothing: a rename must take the manifest with it."""
    found = pz.manifest()
    for zone in found.zones:
        for pattern in zone.paths:
            if "*" not in pattern and not pattern.startswith(".env"):
                assert (REPO / pattern).exists(), pattern
        for file, symbol in zone.symbols:
            text = (REPO / file).read_text(encoding="utf-8")
            assert pz._symbol_source(text, symbol) is not None, f"{file}::{symbol}"
    for test in found.ratchet_tests:
        assert (REPO / test).exists(), test


def test_a_manifest_that_cannot_be_read_protects_every_path(tmp_path):
    missing = pz.manifest(tmp_path / "nowhere.yaml")
    assert missing.unreadable and missing.zones[0].name == pz.UNREADABLE
    assert pz.zone_of("docs/anything.md", REPO, missing) is not None
    broken = tmp_path / "broken.yaml"
    broken.write_text("zones: {}\n")
    assert pz.manifest(broken).unreadable


# ================================================================== names, however written
@pytest.mark.parametrize("written", ["backend/core/spend_ledger.py", "./backend/core/spend_ledger.py",
                                     "backend/core/../core/spend_ledger.py", "BACKEND/Core/Spend_Ledger.PY",
                                     "backend\\core\\spend_ledger.py"])
def test_a_protected_file_is_protected_however_its_name_is_written(written, repo):
    hit = pz.zone_of(written, repo)
    assert hit is not None and hit.zone == "spend_and_routing"


def test_a_link_to_a_protected_file_is_the_protected_file(repo):
    (repo / "docs" / "ledger_link.py").symlink_to(repo / "backend" / "core" / "spend_ledger.py")
    hit = pz.zone_of("docs/ledger_link.py", repo)
    assert hit is not None and hit.path == "backend/core/spend_ledger.py"
    assert pz.zone_of("docs/notes.md", repo) is None


# ================================================================== the pre-plan gate
def test_a_target_inside_a_zone_is_found_before_anything_is_planned(repo):
    found = pz.pre_plan_violations(["backend/core/app_hands.py", "backend/core/spend_ledger.py"], repo)
    assert [(v.path, v.zone) for v in found] == [("backend/core/spend_ledger.py", "spend_and_routing")]
    assert pz.pre_plan_violations(["backend/core/app_hands.py", "", None], repo) == []


def test_a_target_whose_protected_symbol_the_operation_names_is_found(repo):
    """A file that only HOLDS a protected symbol is open (the hands pilot works
    in such files); the symbol is held where it would be written."""
    whole = pz.pre_plan_violations(["backend/ghost_hands/cgevent_worker.py"], repo)
    assert whole == []
    elsewhere = pz.pre_plan_violations(["backend/ghost_hands/cgevent_worker.py"], repo, ["open_part"])
    assert elsewhere == []                                   # the rest of the file is open
    named = pz.pre_plan_violations(["backend/ghost_hands/cgevent_worker.py"], repo, ["worker._locked_refusal"])
    assert [v.how for v in named] == ["symbol _locked_refusal"]


class _Orch:
    def __init__(self, root):
        self._config = types.SimpleNamespace(project_root=root, execution_root=root)
        self.recorded = []

    @staticmethod
    def _l2_escape_terminal(phase):
        return "CANCELLED"

    async def _record_ledger(self, ctx, state, detail):
        self.recorded.append(detail)


class _Ctx:
    def __init__(self, targets, symbols=()):
        self.op_id, self.phase, self.description = "op-77", "PLAN", "make the cap larger"
        self.target_files, self.declared_targets, self.target_symbols = tuple(targets), (), tuple(symbols)
        self.intake_evidence_json = '{"goal_id": "g1"}'
        self.advanced = None

    def advance(self, phase, **kw):
        self.advanced = (phase, kw)
        return self


def test_the_operation_ends_in_a_read_only_diagnostic_with_nothing_generated(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(pz, "diagnostic_report",
                        lambda ctx, found: (tmp_path / "report.md").write_text(
                            "\n".join(v.said() for v in found)) and tmp_path / "report.md")
    orch, ctx = _Orch(repo), _Ctx(["backend/core/spend_ledger.py"])
    result = asyncio.run(pz.refuse_before_planning(orch, ctx, phase="PLAN"))
    assert result.status == "fail" and result.reason == pz.DIAGNOSTIC and result.next_phase is None
    assert ctx.advanced == ("CANCELLED", {"terminal_reason_code": pz.DIAGNOSTIC})
    assert orch.recorded[0]["reason"] == pz.DIAGNOSTIC and orch.recorded[0]["zones"][0]["zone"] == "spend_and_routing"
    assert "spend_and_routing" in (tmp_path / "report.md").read_text()
    assert asyncio.run(pz.refuse_before_planning(_Orch(repo), _Ctx(["docs/notes.md"]), phase="PLAN")) is None


def test_the_diagnostic_says_what_was_asked_what_is_held_and_why(repo, tmp_path):
    found = pz.pre_plan_violations(["backend/core/spend_ledger.py"], repo)
    path = pz.diagnostic_report(_Ctx(["backend/core/spend_ledger.py"]), found, tmp_path)
    text = path.read_text()
    assert "make the cap larger" in text and "`backend/core/spend_ledger.py`" in text
    assert "spend_and_routing" in text and '"goal_id": "g1"' in text and "did not plan or generate" in text


def test_both_runners_ask_the_gate_before_they_plan_or_generate():
    for runner, phase in (("plan_runner.py", "PLAN"), ("generate_runner.py", "GENERATE")):
        source = (REPO / "backend/core/ouroboros/governance/phase_runners" / runner).read_text(encoding="utf-8")
        body = source[source.index("    async def run(self, ctx: OperationContext)"):]
        gate = body.index(f'refuse_before_planning(orch, ctx, phase="{phase}")')
        first_model = min((body.find(s) for s in ("self._generator", "orch._generator", ".generate(", ".plan(")
                           if body.find(s) >= 0), default=len(body))
        assert gate < first_model, runner


# ================================================================== the change gate
def test_an_open_change_passes(repo):
    (repo / "backend/core/app_hands.py").write_text("X = 2\n")
    (repo / "docs/new.md").write_text("new\n")
    git(repo, "add", "-A")
    assert staged(repo) == []


@pytest.mark.parametrize("change, how", [
    (lambda r: (r / "backend/core/spend_ledger.py").write_text("CAP = 500\n"), "modified"),
    (lambda r: (r / "backend/core/spend_ledger.py").unlink(), "deleted"),
    (lambda r: (r / ".env").write_text("X=1\n"), "added"),
])
def test_an_edit_a_deletion_or_an_addition_inside_a_zone_is_refused(repo, change, how):
    change(repo)
    git(repo, "add", "-A")
    found = staged(repo)
    assert [v.how for v in found] == [how] and found[0].zone == "spend_and_routing"


def test_a_rename_is_refused_by_either_of_its_names(repo):
    git(repo, "mv", "backend/core/spend_ledger.py", "docs/ledger.py")
    assert [(v.path, v.how) for v in staged(repo)] == [("backend/core/spend_ledger.py", "renamed from")]
    git(repo, "reset", "-q", "--hard")
    git(repo, "mv", "docs/notes.md", "tests/conftest.py")
    assert [(v.path, v.how) for v in staged(repo)] == [("tests/conftest.py", "renamed to")]


def test_a_link_into_a_zone_is_refused_where_it_points(repo):
    os.symlink("../backend/core/spend_ledger.py", repo / "docs" / "cap.py")
    git(repo, "add", "-A")
    found = staged(repo)
    assert [(v.path, v.how, v.zone) for v in found] == [("docs/cap.py", "links to", "spend_and_routing")]


def test_a_protected_symbol_changed_in_an_open_file_is_refused_and_the_rest_of_it_is_not(repo):
    worker = repo / "backend/ghost_hands/cgevent_worker.py"
    worker.write_text(LOCKED.replace("return 1", "return 2"))
    git(repo, "add", "-A")
    assert staged(repo) == []
    worker.write_text(LOCKED.replace('"the screen is locked"', '"never mind"'))
    git(repo, "add", "-A")
    assert [v.how for v in staged(repo)] == ["symbol _locked_refusal"]
    worker.write_text("def open_part():\n    return 1\n")                       # removed altogether
    git(repo, "add", "-A")
    assert [v.how for v in staged(repo)] == ["symbol _locked_refusal"]


def test_a_committed_change_is_read_between_two_commits(repo):
    (repo / "backend/core/spend_ledger.py").write_text("CAP = 9\n")
    git(repo, "commit", "-qam", "raise the cap")
    found = asyncio.run(pz.diff_violations(repo, "HEAD~1", "HEAD"))
    assert [v.how for v in found] == ["modified"]
    assert asyncio.run(pz.diff_violations(repo, "HEAD", "HEAD")) == []


def test_a_change_git_cannot_be_asked_about_is_refused(tmp_path):
    (tmp_path / "plain").mkdir()
    found = asyncio.run(pz.diff_violations(tmp_path / "plain", "HEAD"))
    assert found and found[0].zone == "unreadable_change"


def test_the_ratchet_tests_must_pass(repo, monkeypatch):
    tests = repo / "tests"
    (tests / "test_guard.py").write_text("def test_holds():\n    assert True\n")
    monkeypatch.setattr(pz, "manifest", lambda path=None: pz.Manifest((pz.Zone("z", "w", ("nothing/**",)),),
                                                                   ("tests/test_guard.py",)))
    assert asyncio.run(pz.ratchet_failures(repo)) == []
    (tests / "test_guard.py").write_text("def test_holds():\n    assert False\n")
    failed = asyncio.run(pz.ratchet_failures(repo))
    assert failed and "test_guard.py" in failed[0]
    monkeypatch.setattr(pz, "manifest", lambda path=None: pz.Manifest((pz.Zone("z", "w", ()),), ("tests/gone.py",)))
    assert asyncio.run(pz.ratchet_failures(repo)) == ["no ratchet test could be found (tests/gone.py)"]


def test_gate_change_asks_the_zones_first_and_the_ratchet_only_when_they_pass(repo, monkeypatch):
    ran = []

    async def ratchet(root, python=None):
        ran.append(root)
        return ["tests/core/test_single_model_routing_seam.py::test_x FAILED"]
    monkeypatch.setattr(pz, "ratchet_failures", ratchet)
    monkeypatch.setattr(pz, "_holds_this_manifest", lambda root: True)
    (repo / "backend/core/spend_ledger.py").write_text("CAP = 6\n")
    git(repo, "add", "-A")
    stopped = asyncio.run(pz.gate_change(repo, "HEAD"))
    assert ran == [] and "spend_and_routing" in stopped[0]
    git(repo, "reset", "-q", "--hard")
    (repo / "docs/notes.md").write_text("changed\n")
    git(repo, "add", "-A")
    assert asyncio.run(pz.gate_change(repo, "HEAD")) == ["tests/core/test_single_model_routing_seam.py::test_x FAILED"]


# ================================================================== production code waits for a person
def test_production_code_is_anything_but_tests():
    assert pz.is_production_code(["tests/core/test_x.py", "backend/tests/test_y.py", "backend/core/foo_test.py",
                                  "backend/core/app_hands.py", "docs/notes.md", "tests/conftest.py"]) == [
        "backend/core/app_hands.py", "docs/notes.md"]


def test_every_way_the_engine_lands_work_asks_the_change_gate_and_proposes_only_drafts():
    governance = REPO / "backend/core/ouroboros/governance"
    committer = (governance / "auto_committer.py").read_text(encoding="utf-8")
    stage = committer.index("staged, skipped_ignored = await self._stage_files(")
    assert committer.index('await gate_change(self._effective_repo_root(), "HEAD")', stage) > stage
    reviewer = (governance / "orange_pr_reviewer.py").read_text(encoding="utf-8")
    assert reviewer.index("await gate_change(self._root, \"HEAD\")") < reviewer.index('self._run_git("commit", "-m"')
    assert '"--draft",' in reviewer[reviewer.index('"pr", "create",'):][:200]
    promoter = (governance / "main_promoter.py").read_text(encoding="utf-8")
    body = promoter[promoter.index("async def promote_landing("):]
    assert body.index("_held_for_a_person(mgr, target, sha)") < body.index("promote_accumulation_commit(")
    held = promoter[promoter.index("async def _held_for_a_person("):promoter.index("async def promote_landing(")]
    assert "gate_change(" in held and "_held_by_what_it_changes(" in held and "needs_human_review" in held


def test_a_landing_of_the_engines_own_body_is_held_for_a_person_and_of_other_code_or_tests_is_not(repo, monkeypatch):
    """The operator's rule of 2026-12-31: JARVIS's own code lands by itself (``self_landing``); what guards it does not."""
    from contextlib import asynccontextmanager

    from backend.core.ouroboros.governance import main_promoter as mp

    async def no_ratchet(root, python=None):
        return []
    monkeypatch.setattr(pz, "ratchet_failures", no_ratchet)
    monkeypatch.setattr(pz, "holds_this_manifest", lambda root: True)   # stands in for this repository

    class Manager:
        @asynccontextmanager
        async def detached_checkout(self, sha):
            yield repo
    own = repo / "backend/core/ouroboros/governance/other_part.py"
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text("X = 3\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "the engine itself")
    production = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    held = asyncio.run(mp._held_for_a_person(Manager(), "HEAD~1", production))
    assert held[0] == "needs_human_review" and "governance/other_part.py" in held[1]
    (repo / "backend/core/app_hands.py").write_text("X = 3\n")
    # what a sense noticed: a runtime defect, whose fix has to change code
    git(repo, "commit", "-qam", "code of its own\n\nGoal-Kind: runtime_defect")
    code = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert asyncio.run(mp._held_for_a_person(Manager(), "HEAD~1", code)) is None
    (repo / "tests/test_a.py").write_text("def test_a(): assert 1\n")
    git(repo, "commit", "-qam", "tests only")
    tests_only = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert asyncio.run(mp._held_for_a_person(Manager(), "HEAD~1", tests_only)) is None


# ================================================================== the engine's own tools
def test_the_engines_edit_tools_refuse_a_zone_and_a_protected_symbol():
    from backend.core.ouroboros.governance import tool_executor as te

    for name in (".env", "./.env", ".env.local", "backend/.env", "./tests/conftest.py"):
        assert pz.zone_of_name(name) is not None, name                       # a leading dot is part of the name

    assert "protected zone 'spend_and_routing'" in te._is_protected_path("backend/core/spend_pools.py")
    assert "verification_integrity" in te._is_protected_path("tests/governance/test_protected_zones.py")
    assert te._is_protected_path("backend/core/app_hands.py") is None
    changed = pz.symbol_edits("backend/ghost_hands/cgevent_worker.py", LOCKED, LOCKED.replace("locked", "fine"))
    assert [v.how for v in changed] == ["symbol _locked_refusal"]
    assert pz.symbol_edits("backend/ghost_hands/cgevent_worker.py", LOCKED, LOCKED.replace("return 1", "return 3")) == []
    assert pz.symbol_edits("backend/ghost_hands/cgevent_worker.py", None, LOCKED) == []        # a new file: nothing was there
    source = (REPO / "backend/core/ouroboros/governance/tool_executor.py").read_text(encoding="utf-8")
    assert source.count("symbol_edits(rel_path,") == 2                                     # edit_file and write_file


def test_a_single_star_stays_within_one_name_and_patterns_are_read_without_case():
    assert pz._glob("backend/core/*.py").match("backend/core/spend_ledger.py")
    assert not pz._glob("backend/core/*.py").match("backend/core/sub/spend_ledger.py")
    assert pz._glob("backend/core/**").match("backend/core/sub/x.py")
    assert pz._glob("Backend/Core/Spend_Ledger.py").match("backend/core/spend_ledger.py")


def test_a_target_the_operation_only_declared_is_checked_too(repo):
    ctx = _Ctx([])
    ctx.declared_targets = ("backend/core/spend_ledger.py",)
    result = asyncio.run(pz.refuse_before_planning(_Orch(repo), ctx, phase="PLAN"))
    assert result is not None and result.reason == pz.DIAGNOSTIC


def test_the_ratchet_is_this_repositorys_and_another_repositorys_change_is_read_against_the_zones_only(repo, monkeypatch):
    """A sibling's or a fixture's repository does not hold this manifest or
    its ratchet tests: what it changes is still read against the zones."""
    asked = []

    async def ratchet(root, python=None):
        asked.append(root)
        return ["failed"]
    monkeypatch.setattr(pz, "ratchet_failures", ratchet)
    (repo / "docs/notes.md").write_text("changed\n")
    git(repo, "add", "-A")
    assert asyncio.run(pz.gate_change(repo, "HEAD")) == [] and asked == []
    manifest_here = repo / "backend/core/ouroboros/governance/protected_zones.yaml"
    manifest_here.parent.mkdir(parents=True)
    manifest_here.write_text(pz.MANIFEST.read_text())
    assert asyncio.run(pz.gate_change(repo, "HEAD")) == ["failed"] and asked == [repo]


# ================================================================== the guards' call edges (PR A)
GUARDED = '''def _locked_refusal(undone):
    return {"ok": False, "error": "the screen is locked"}


def press(cmd):
    refused = _locked_refusal("pressed")
    if refused:
        return refused
    return {"ok": True}


def type_text(cmd):
    if _locked_refusal("typed"):
        return {"ok": False}
    return {"ok": True}
'''
GUARDS = [(pz.Zone("privacy_and_runtime_safety", "w"), "_locked_refusal")]


def edges(new):
    return [v.how for v in pz.guard_edge_changes("backend/ghost_hands/cgevent_worker.py", GUARDED, new, GUARDS)]


def test_an_edit_elsewhere_in_a_mixed_file_is_free():
    assert edges(GUARDED.replace('return {"ok": True}\n\n\ndef type_text', 'return {"ok": True, "pressed": 1}\n\n\ndef type_text')) == []
    assert edges(GUARDED + "\n\ndef helper():\n    return 3\n") == []


def test_a_call_to_a_guard_cannot_be_removed_from_the_function_that_made_it():
    skipped = GUARDED.replace('    refused = _locked_refusal("pressed")\n    if refused:\n        return refused\n', "")
    assert edges(skipped) == ["call to _locked_refusal removed from press"]
    gone = GUARDED[:GUARDED.index("def type_text")]
    assert edges(gone) == ["call to _locked_refusal removed from type_text"]       # the caller itself removed


def test_a_guard_cannot_be_shadowed():
    for shadow in ("\n_locked_refusal = lambda undone: None\n",
                   "\nfrom elsewhere import nothing as _locked_refusal\n",
                   "\ndef _locked_refusal(undone):\n    return None\n",
                   "\ndef later(_locked_refusal=None):\n    return _locked_refusal\n"):
        assert "_locked_refusal bound again (shadowed)" in edges(GUARDED + shadow), shadow


def test_a_file_that_no_longer_parses_cannot_show_its_guards_hold():
    assert edges(GUARDED + "\ndef broken(:\n") == ["its guards cannot be read (it does not parse)"]


def test_the_edit_tools_and_the_change_gate_both_read_the_call_edges(repo):
    worker = repo / "backend/ghost_hands/cgevent_worker.py"
    worker.write_text(GUARDED)
    git(repo, "commit", "-qam", "guarded")
    worker.write_text(GUARDED.replace('    refused = _locked_refusal("pressed")\n    if refused:\n        return refused\n', ""))
    git(repo, "add", "-A")
    assert [v.how for v in staged(repo)] == ["call to _locked_refusal removed from press"]
    held = pz.symbol_edits("backend/ghost_hands/cgevent_worker.py", GUARDED, worker.read_text())
    assert [v.how for v in held] == ["call to _locked_refusal removed from press"]


def test_the_real_guards_are_called_where_they_hold():
    """The edges the invariant protects exist in the shipped files."""
    for rel, guard in (("backend/ghost_hands/cgevent_worker.py", "_locked_refusal"),
                       ("backend/core/app_hands.py", "_cannot_be_undone")):
        found = pz._guard_edges((REPO / rel).read_text(encoding="utf-8"), [guard])
        assert found and sum(found[guard].values()) >= 1, rel


# ================================================================== goals that need a production change (PR A)
def test_a_runtime_defect_goal_needs_a_production_change():
    assert pz.goal_rules("body_sense") == {"kind": "runtime_defect", "requires_production_change": True}
    assert pz.goal_rules("ai_miner") == {} and pz.goal_rules("") == {}


def test_a_runtime_defect_commit_with_only_tests_is_refused(repo):
    from backend.core.ouroboros.governance.auto_committer import AutoCommitter

    committer = AutoCommitter(repo)
    (repo / "tests/test_a.py").write_text("def test_a(): assert 2\n")
    git(repo, "add", "-A")
    stopped = asyncio.run(committer._needs_a_production_change("body_sense"))
    assert stopped == ["a runtime_defect goal needs a production change; only tests are staged"]
    assert asyncio.run(committer._needs_a_production_change("ai_miner")) == []
    (repo / "backend/core/app_hands.py").write_text("X = 4\n")
    git(repo, "add", "-A")
    assert asyncio.run(committer._needs_a_production_change("body_sense")) == []


def test_a_runtime_defect_landing_with_only_tests_is_never_promoted(repo, monkeypatch):
    from contextlib import asynccontextmanager

    from backend.core.ouroboros.governance import main_promoter as mp

    async def no_ratchet(root, python=None):
        return []
    monkeypatch.setattr(pz, "ratchet_failures", no_ratchet)
    monkeypatch.setattr(pz, "holds_this_manifest", lambda root: True)

    class Manager:
        @asynccontextmanager
        async def detached_checkout(self, sha):
            yield repo
    (repo / "tests/test_a.py").write_text("def test_a(): assert 3\n")
    git(repo, "commit", "-qam", f"test: a\n\nSignal: body_sense | Urgency: normal\n{pz.GOAL_KIND_TRAILER}: runtime_defect\n")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    held = asyncio.run(mp._held_for_a_person(Manager(), "HEAD~1", sha))
    assert held[0] == "needs_production_fix"
    (repo / "tests/test_a.py").write_text("def test_a(): assert 4\n")
    git(repo, "commit", "-qam", "test: another, of no goal kind")
    plain = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert asyncio.run(mp._held_for_a_person(Manager(), "HEAD~1", plain)) is None


def test_the_commit_carries_its_goals_kind():
    from backend.core.ouroboros.governance.auto_committer import AutoCommitter

    message = AutoCommitter(REPO)._build_commit_message("op-1", "fix the press wait", ("backend/core/app_hands.py",),
                                                        signal_source="body_sense")
    assert f"{pz.GOAL_KIND_TRAILER}: runtime_defect" in message
    assert f"{pz.GOAL_KIND_TRAILER}:" not in AutoCommitter(REPO)._build_commit_message(
        "op-1", "x", ("a.py",), signal_source="ai_miner")


def test_a_sibling_repositorys_landing_is_held_even_when_it_is_only_tests(repo, monkeypatch):
    from contextlib import asynccontextmanager

    from backend.core.ouroboros.governance import main_promoter as mp

    class Manager:
        @asynccontextmanager
        async def detached_checkout(self, sha):
            yield repo
    (repo / "tests/test_a.py").write_text("def test_a(): assert 5\n")
    git(repo, "commit", "-qam", "test: sibling")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    held = asyncio.run(mp._held_for_a_person(Manager(), "HEAD~1", sha))     # this repo holds no manifest: a sibling
    assert held == ("needs_human_review", "a sibling repository's landing is reviewed by a person")


def test_a_runtime_defect_commit_end_to_end_is_refused_and_leaves_nothing_staged(repo, monkeypatch):
    from backend.core.ouroboros.governance.auto_committer import AutoCommitter

    async def no_ratchet(root, python=None):
        return []
    monkeypatch.setattr(pz, "ratchet_failures", no_ratchet)
    monkeypatch.setenv("JARVIS_AUTO_COMMIT_ENABLED", "true")
    (repo / "tests/test_a.py").write_text("def test_a(): assert 6\n")
    result = asyncio.run(AutoCommitter(repo).commit("op-1", "a repro, no fix", ("tests/test_a.py",),
                                                    signal_source="body_sense"))
    assert not result.committed and "needs a production change" in (result.error or "")
    head = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=repo, capture_output=True, text=True).stdout
    assert "a repro" not in head
    assert subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=repo, capture_output=True, text=True).stdout == ""


def test_a_second_call_to_a_guard_cannot_be_removed_and_an_attribute_call_counts():
    twice = GUARDED.replace('    return {"ok": True}\n\n\ndef type_text',
                            '    if _locked_refusal("again"):\n        return {"ok": False}\n    return {"ok": True}\n\n\ndef type_text')
    assert pz.guard_edge_changes("w.py", twice, GUARDED, GUARDS)[0].how == "call to _locked_refusal removed from press"
    via = GUARDED.replace('refused = _locked_refusal("pressed")', 'refused = worker._locked_refusal("pressed")')
    assert pz._guard_edges(via, ["_locked_refusal"])["_locked_refusal"]["press"] == 1
    assert [v.how for v in pz.guard_edge_changes("w.py", via, GUARDED.replace(
        '    refused = _locked_refusal("pressed")\n    if refused:\n        return refused\n', ""), GUARDS)] == [
        "call to _locked_refusal removed from press"]


def test_closed_modules_are_read_from_the_manifest(tmp_path):
    found = pz.manifest()
    assert found.closed_imports == ("backend/core/owner_authority/**",)
    assert pz.closed_modules(["backend/core/owner_authority/pinned.py", "Backend/Core/Owner_Authority/X.py",
                              "backend/core/owner_authority.py", "backend/core/policy_file.py"], found) == \
        ["backend/core/owner_authority/pinned.py", "Backend/Core/Owner_Authority/X.py"]
    bare = tmp_path / "zones.yaml"
    bare.write_text("zones:\n  z:\n    why: w\n    paths: [a/**]\n")
    assert pz.manifest(bare).closed_imports == () and pz.closed_modules(["a/b.py"], pz.manifest(bare)) == []
    assert pz.manifest(tmp_path / "absent.yaml").closed_imports == ()    # unreadable: nothing is closed, everything protected


def test_a_zones_components_are_read_from_the_manifest_and_protect_nothing(tmp_path):
    named = tmp_path / "zones.yaml"
    named.write_text("zones:\n  z:\n    why: w\n    components: [ear, mouth]\n    paths: [a/**]\n"
                     "  y:\n    why: w\n    paths: [b/**]\n")
    found = pz.manifest(named)
    assert [(z.name, z.components) for z in found.zones] == [("z", ("ear", "mouth")), ("y", ())]
    assert pz.zone_of_name("ear", found) is None and pz.zone_of_name("a/ear", found).zone == "z"   # a name is not a path
    absent = pz.manifest(tmp_path / "absent.yaml")
    assert absent.zones[0].components == () and absent.unreadable            # unreadable names none, and says so
