"""The exporter end to end, on throwaway repositories: a private one, a bare
"public" one standing in for GitHub, and a clone of it. Nothing leaves tmp_path;
the target gate's questions are answered by a fake, never by GitHub."""
from __future__ import annotations

import copy
import dataclasses
import json
import os
import subprocess
import types
from pathlib import Path
from typing import Any, Dict

import pytest

from backend.core import state_dirs
from scripts.public_export import allowlist, policy as policy_file, snapshot, target
from scripts.public_export.findings import Finding

TARGET = "owner/public"
#: a stand-in for the operator's name, looked for from a private file as a real export does
NAME = "Zebulon"
WORKFLOW = """name: tests
on: [push, workflow_dispatch]
permissions: {contents: read}
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: echo ok
      - uses: ./.github/actions/shard
"""
#: the public repository's own composite action, which its workflow calls
ACTION = """name: shard
runs:
  using: composite
  steps:
    - run: echo shard
      shell: bash
"""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit_files(repo: Path, files: Dict[str, str], message: str = "c") -> str:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def policy() -> Dict[str, Any]:
    found = copy.deepcopy(policy_file.load())
    found["repos"] = {"jarvis": {"ref": "main", "target": TARGET, "drop": ["memory/*"]}}
    found["allowed_findings"] = {}
    return found


@pytest.fixture(autouse=True)
def personal_names(monkeypatch, tmp_path: Path) -> Path:
    """The operator's private pattern file, in a config folder of this test's own."""
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setattr(state_dirs, "get", lambda: types.SimpleNamespace(config_dir=config))
    path = config / policy_file.load()["pii"]["personal_file"]
    path.write_text(f"patterns:\n  first_name: '\\b{NAME}\\b'\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return path


@pytest.fixture
def world(tmp_path: Path) -> Dict[str, Any]:
    private = tmp_path / "private"
    private.mkdir()
    git(private, "init", "-q", "-b", "main")
    main = commit_files(private, {"app.py": "print('hi')\n", "tests/test_app.py": "def test_x():\n    pass\n",
                                  "memory/notes.md": "private\n"})
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    commit_files(seed, {".github/workflows/tests.yml": WORKFLOW, ".github/actions/shard/action.yml": ACTION,
                        "ci/public/run.py": "print('ci')\n",
                        "old_file.py": "gone\n"})
    bare = tmp_path / "owner" / "public.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True)
    return {"private": private, "main": main, "bare": bare, "clone": clone}


def clean_target() -> target.Gate:
    answers = {"settings": {"approval_policy": "all_external_contributors"}}
    return target.Gate(policy_file.load(), ask=lambda endpoint: answers["settings"] if "fork" in endpoint else {"total_count": 0})


def request(world: Dict[str, Any], branch: str = "", as_branch: str = "main") -> snapshot.Request:
    return snapshot.Request("jarvis", str(world["private"]), world["main"], branch or None, str(world["clone"]), as_branch)


def run(world, policy, publish=True, **kw) -> Dict[str, Any]:
    return snapshot.export(request(world, **kw), policy, b"policy bytes", publish=publish, guard=clean_target())


def public_files(world: Dict[str, Any], ref: str = "main") -> set:
    return set(git(world["bare"], "ls-tree", "-r", "--name-only", ref).splitlines())


def test_a_main_export_holds_the_audited_tree_the_overlay_and_a_manifest(world, policy):
    done = run(world, policy)
    assert done["pushed"] and done["exported_sha"] == world["main"]
    assert public_files(world) == {"app.py", "tests/test_app.py", ".github/workflows/tests.yml",
                                   ".github/actions/shard/action.yml", "ci/public/run.py", "export_manifest.json"}
    held = json.loads(git(world["bare"], "show", "main:export_manifest.json"))
    assert held["main_sha"] == world["main"] and held["branch_sha"] is None
    assert held["dropped"] == {"export.drop memory/*": 1}
    assert git(world["bare"], "log", "-1", "--format=%ae", "main").endswith("@users.noreply.github.com")


def test_exporting_the_same_main_again_makes_no_commit(world, policy):
    run(world, policy)
    before = git(world["bare"], "rev-parse", "main")
    assert run(world, policy)["public_commit"] is None
    assert git(world["bare"], "rev-parse", "main") == before


def test_a_branch_export_builds_on_the_main_it_stands_on(world, policy):
    run(world, policy)
    branch = commit_files(world["private"], {"feature.py": "x = 1\n"})
    done = run(world, policy, branch=branch, as_branch="cmp/feature-1")
    assert done["pushed"] and "feature.py" in public_files(world, "cmp/feature-1")
    held = json.loads(git(world["bare"], "show", "cmp/feature-1:export_manifest.json"))
    assert (held["main_sha"], held["branch_sha"]) == (world["main"], branch)


def test_a_branch_is_refused_until_its_main_is_exported(world, policy):
    branch = commit_files(world["private"], {"feature.py": "x = 1\n"})
    with pytest.raises(snapshot.ExportRefused, match="export main first"):
        run(world, policy, branch=branch, as_branch="cmp/feature-1")


def legacy_main(world: Dict[str, Any]) -> str:
    """The public main a one-off builder made before exports carried a manifest."""
    return git(world["clone"], "rev-parse", "origin/main")


def run_onto(world, policy, base: str, branch: str, as_branch: str = "cmp/feature-1", publish=True):
    asked = dataclasses.replace(request(world, branch=branch, as_branch=as_branch), attested_base=base)
    return snapshot.export(asked, policy, b"policy bytes", publish=publish, guard=clean_target())


def test_a_named_public_base_bridges_a_main_without_a_manifest(world, policy):
    base = legacy_main(world)
    branch = commit_files(world["private"], {"feature.py": "x = 1\n"})
    done = run_onto(world, policy, base, branch)
    assert done["pushed"] and "feature.py" in public_files(world, "cmp/feature-1")
    assert git(world["bare"], "rev-parse", "cmp/feature-1^") == base
    held = json.loads(git(world["bare"], "show", "cmp/feature-1:export_manifest.json"))
    assert (held["main_sha"], held["branch_sha"], held["attested_base"]) == (world["main"], branch, base)
    assert git(world["bare"], "rev-parse", "main") == base          # main itself is never moved


def test_a_named_base_still_passes_every_gate(world, policy):
    branch = commit_files(world["private"], {"feature.py": "who = 'Zebulon'\n"})
    with pytest.raises(snapshot.ExportRefused, match="finding"):
        run_onto(world, policy, legacy_main(world), branch)
    assert "cmp/feature-1" not in git(world["bare"], "branch", "--list", "cmp/*")


def test_a_named_base_is_refused_once_main_carries_a_manifest(world, policy):
    old = legacy_main(world)
    run(world, policy)
    git(world["clone"], "fetch", "-q", "origin")
    branch = commit_files(world["private"], {"feature.py": "x = 1\n"})
    with pytest.raises(snapshot.ExportRefused, match="carries a manifest"):
        run_onto(world, policy, old, branch)


def test_a_named_base_off_public_main_is_refused(world, policy):
    git(world["clone"], "checkout", "-q", "--orphan", "stray")
    (world["clone"] / "x.txt").write_text("x\n")
    git(world["clone"], "add", "x.txt")
    git(world["clone"], "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "stray")
    stray = git(world["clone"], "rev-parse", "HEAD")
    branch = commit_files(world["private"], {"feature.py": "x = 1\n"})
    with pytest.raises(snapshot.ExportRefused, match="is not on public"):
        run_onto(world, policy, stray, branch)


def test_a_named_base_is_never_for_main(world, policy):
    asked = dataclasses.replace(request(world), attested_base=legacy_main(world))
    with pytest.raises(snapshot.ExportRefused, match="never for main"):
        snapshot.export(asked, policy, b"policy bytes", publish=False, guard=clean_target())


def test_a_branch_that_does_not_stand_on_main_is_refused(world, policy):
    run(world, policy)
    git(world["private"], "checkout", "-q", "--orphan", "elsewhere")
    stray = commit_files(world["private"], {"other.py": "y = 2\n"})
    with pytest.raises(snapshot.ExportRefused, match="rebase it"):
        run(world, policy, branch=stray, as_branch="cmp/stray-1")


def test_a_comparison_branch_is_never_overwritten(world, policy):
    run(world, policy)
    branch = commit_files(world["private"], {"feature.py": "x = 1\n"})
    run(world, policy, branch=branch, as_branch="cmp/feature-1")
    again = commit_files(world["private"], {"feature.py": "x = 2\n"})
    with pytest.raises(snapshot.ExportRefused, match="name a new one"):
        run(world, policy, branch=again, as_branch="cmp/feature-1")


def test_a_standing_finding_refuses_the_export_and_pushes_nothing(world, policy):
    world["main"] = commit_files(world["private"], {"notes.md": "see /Users/alice/project\n"})
    before = git(world["bare"], "rev-parse", "main")
    with pytest.raises(snapshot.ExportRefused, match="finding"):
        run(world, policy)
    assert git(world["bare"], "rev-parse", "main") == before


def test_a_reviewed_line_is_allowed_and_the_same_line_changed_is_not(world, policy):
    line = "see /Users/alice/project"
    world["main"] = commit_files(world["private"], {"notes.md": f"{line}\n"})
    reviewed = Finding("pii", "home_folder", "notes.md", 1)
    policy["allowed_findings"] = {allowlist.fingerprint(reviewed, line): "documentation example, reviewed"}
    assert run(world, policy)["allowed"] == 1
    world["main"] = commit_files(world["private"], {"notes.md": f"{line} and /Users/alice/keys\n"})
    with pytest.raises(snapshot.ExportRefused, match="finding"):
        run(world, policy)


def test_the_public_repositorys_own_workflow_is_held_to_the_policy(world, policy):
    seed_clone = world["clone"]
    commit_files(seed_clone, {".github/workflows/tests.yml": WORKFLOW.replace("[push, workflow_dispatch]", "[pull_request_target]")})
    git(seed_clone, "push", "-q", "origin", "HEAD:main")
    with pytest.raises(snapshot.ExportRefused, match="own files"):
        run(world, policy)
    # refused inside the worktree: the worktree is gone all the same
    assert len(git(world["clone"], "worktree", "list").splitlines()) == 1


def test_nothing_left_in_the_clone_reaches_the_public_commit(world, policy):
    (world["clone"] / "stray.txt").write_text("uncommitted\n")
    (world["clone"] / "old_file.py").write_text("edited, not committed\n")
    run(world, policy)
    assert "stray.txt" not in public_files(world)
    assert "old_file.py" not in public_files(world)


def test_an_unsafe_target_refuses_the_push(world, policy):
    unsafe = target.Gate(policy_file.load(), ask=lambda endpoint: {"total_count": 1, "approval_policy": "none"})
    with pytest.raises(snapshot.ExportRefused, match="not safe"):
        snapshot.export(request(world), policy, b"p", publish=True, guard=unsafe)
    assert public_files(world) == {".github/workflows/tests.yml", ".github/actions/shard/action.yml",
                                   "ci/public/run.py", "old_file.py"}


def test_a_clone_of_another_repository_is_refused(world, policy):
    policy["repos"]["jarvis"]["target"] = "someone/else"
    with pytest.raises(snapshot.ExportRefused, match="origin is not"):
        run(world, policy)


def test_the_operators_name_refuses_the_export_and_pushes_nothing(world, policy):
    world["main"] = commit_files(world["private"], {"notes.md": f"written by {NAME}\n"})
    before = git(world["bare"], "rev-parse", "main")
    with pytest.raises(snapshot.ExportRefused, match="finding"):
        run(world, policy)
    assert git(world["bare"], "rev-parse", "main") == before


def test_without_the_personal_file_a_push_is_refused_and_a_local_build_is_not(world, policy, personal_names):
    personal_names.unlink()
    before = git(world["bare"], "rev-parse", "main")
    with pytest.raises(policy_file.PolicyError, match="not there"):
        run(world, policy)
    assert git(world["bare"], "rev-parse", "main") == before
    assert run(world, policy, publish=False)["public_commit"]


def test_without_publish_the_commit_is_built_and_nothing_is_pushed(world, policy):
    before = git(world["bare"], "rev-parse", "main")
    done = run(world, policy, publish=False)
    assert done["public_commit"] and not done["pushed"]
    assert git(world["bare"], "rev-parse", "main") == before


def test_the_command_line_audits_without_writing_and_refuses_an_incomplete_export(world, tmp_path, monkeypatch, capsys):
    """Exit 0 for a clean audit, 2 for an export that names no clone; the
    proposal file holds hashes and places only."""
    import yaml

    from scripts import export_public_snapshot as cli
    policy = policy_file.load()
    policy["repos"] = {"jarvis": {"ref": "main", "target": TARGET, "drop": ["memory/*"]}}
    written = tmp_path / "policy.yaml"
    written.write_text(yaml.safe_dump(policy))
    monkeypatch.setattr(target, "ask_github", lambda endpoint: {"total_count": 0, "approval_policy": "all_external_contributors"})
    monkeypatch.setattr(target.Gate.__init__, "__defaults__", (target.ask_github,))
    proposal = tmp_path / "proposal.yaml"
    assert cli.main(["--audit-only", "--policy", str(written), "--repo", f"jarvis={world['private']}",
                     "--propose-allowlist", str(proposal)]) == cli.CLEAN
    assert proposal.read_text() == ""
    assert cli.main(["--policy", str(written), "--repo", f"jarvis={world['private']}", "--main", "main"]) == cli.REFUSED
    assert "names --clone" in capsys.readouterr().err


def test_a_build_missing_a_local_action_its_workflow_calls_is_refused(world, policy):
    policy["export"]["overlay"] = [".github/workflows/tests.yml", "ci/public/*"]
    with pytest.raises(snapshot.ExportRefused, match="local action .*github/actions/shard"):
        run(world, policy)
    assert git(world["bare"], "rev-parse", "main") == legacy_main(world)


def test_the_public_repositorys_own_action_is_held_to_the_policy(world, policy):
    bad = ACTION.replace("    - run: echo shard", "    - uses: actions/checkout@v4\n    - run: echo shard")
    commit_files(world["clone"], {".github/actions/shard/action.yml": bad})
    git(world["clone"], "push", "-q", "origin", "HEAD:main")
    git(world["clone"], "fetch", "-q", "origin")
    with pytest.raises(snapshot.ExportRefused, match="action_not_pinned"):
        run(world, policy)


def test_a_file_tracked_against_an_ignore_file_still_reaches_the_snapshot(world, policy):
    (world["private"] / "app").mkdir()
    (world["private"] / "app" / ".gitignore").write_text("*.xcodeproj/\n")
    (world["private"] / "app" / "A.xcodeproj").mkdir()
    (world["private"] / "app" / "A.xcodeproj" / "project.pbxproj").write_text("// project\n")
    git(world["private"], "add", "-f", "app")
    git(world["private"], "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x")
    world["main"] = git(world["private"], "rev-parse", "HEAD")
    run(world, policy)
    assert "app/A.xcodeproj/project.pbxproj" in public_files(world)


def emptied(world: Dict[str, Any]) -> str:
    """The public repository deleted and made again: no main, while the clone still holds the old one."""
    old = git(world["clone"], "rev-parse", "origin/main")
    git(world["bare"], "update-ref", "-d", "refs/heads/main")
    return old


def run_first(world, policy, first_from: str, branch: str = "", as_branch: str = "main", publish=True):
    asked = dataclasses.replace(request(world, branch=branch, as_branch=as_branch), first_from=first_from)
    return snapshot.export(asked, policy, b"policy bytes", publish=publish, guard=clean_target())


def test_a_first_snapshot_is_one_commit_with_no_parent_that_keeps_the_public_ci(world, policy):
    old = emptied(world)
    done = run_first(world, policy, old)
    assert done["pushed"]
    assert git(world["bare"], "rev-list", "--count", "main") == "1"
    assert subprocess.run(["git", "-C", str(world["bare"]), "merge-base", "--is-ancestor", old, "main"],
                          capture_output=True).returncode != 0
    assert public_files(world) == {"app.py", "tests/test_app.py", ".github/workflows/tests.yml",
                                   ".github/actions/shard/action.yml", "ci/public/run.py", "export_manifest.json"}
    held = json.loads(git(world["bare"], "show", "main:export_manifest.json"))
    assert (held["main_sha"], held["first_from"]) == (world["main"], old)
    assert git(world["bare"], "log", "-1", "--format=%ae %ce", "main").split() == [
        "drussell23@users.noreply.github.com"] * 2
    assert "first snapshot (no history)" in git(world["bare"], "log", "-1", "--format=%s", "main")


def test_a_first_snapshot_is_refused_while_public_main_exists(world, policy):
    before = git(world["bare"], "rev-parse", "main")
    with pytest.raises(snapshot.ExportRefused, match="only for an emptied public repository"):
        run_first(world, policy, before)
    assert git(world["bare"], "rev-parse", "main") == before


def test_a_first_snapshot_is_never_of_a_branch(world, policy):
    old = emptied(world)
    branch = commit_files(world["private"], {"feature.py": "x = 1\n"})
    with pytest.raises(snapshot.ExportRefused, match="never of a comparison branch"):
        run_first(world, policy, old, branch=branch, as_branch="cmp/feature-1")
    assert git(world["bare"], "for-each-ref", "refs/heads") == ""


def test_a_first_snapshot_still_passes_every_gate(world, policy):
    old = emptied(world)
    commit_files(world["private"], {"credits.md": f"by {NAME}\n"})
    world["main"] = git(world["private"], "rev-parse", "HEAD")
    with pytest.raises(snapshot.ExportRefused, match="finding"):
        run_first(world, policy, old)
    assert git(world["bare"], "for-each-ref", "refs/heads") == ""


def test_the_next_main_export_builds_forward_on_the_first_snapshot(world, policy):
    run_first(world, policy, emptied(world))
    first = git(world["bare"], "rev-parse", "main")
    world["main"] = commit_files(world["private"], {"app.py": "print('hello')\n"})
    assert run(world, policy)["pushed"]
    assert git(world["bare"], "rev-parse", "main^") == first


def test_the_command_line_names_the_first_snapshot_in_full(world):
    from scripts import export_public_snapshot as export_cli
    old = emptied(world)
    args = types.SimpleNamespace(clone=str(world["clone"]), main=world["main"][:10], branch="", public_branch="",
                                 onto="", first_from=old[:10])
    asked = export_cli.request_of(args, ("jarvis", str(world["private"])))
    assert (asked.first_from, asked.attested_base, asked.main_sha) == (old, None, world["main"])
