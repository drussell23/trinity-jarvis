"""backend.core.dependency_stacks -- a coupled stack moves together or not at all.

2026-11-27: three dependabot bumps would have broken the venv. No single
package's version showed it:
- opentelemetry-sdk 1.45 alone, under exporters pinned to sdk~=1.39;
- datasets 5, needing a huggingface-hub that transformers 4.57 refuses;
- google-cloud-compute 1.58, pulling protobuf 7.

These tests hold the venv to its stacks, keep the constraints and the
dependabot groups naming the same stacks, and replay those three breaks.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import pytest
from packaging.requirements import Requirement

#: The module under test, loaded per test (a module that cannot even be
#: imported fails every test here, rather than the collection).
ds: Any = None


@pytest.fixture(autouse=True)
def _module() -> None:
    import importlib
    global ds
    ds = importlib.import_module("backend.core.dependency_stacks")

STACKS = {
    "google-cloud": ("google-cloud-*", "google-auth*", "protobuf", "grpcio*"),
    "opentelemetry": ("opentelemetry-*",),
    "huggingface": ("transformers", "huggingface-hub", "datasets"),
}


def env(**dists: Tuple[str, List[str]]) -> Callable[[], Dict[str, Tuple[str, List[str]]]]:
    return lambda: {k.replace("_", "-"): v for k, v in dists.items()}


def constraint(text: str, stack: str = "google-cloud", line: int = 3) -> ds.Constraint:
    return ds.Constraint(stack=stack, requirement=Requirement(text), line=line)


# ------------------------------------------------------------------ the live venv
def test_the_installed_stacks_hold() -> None:
    found = ds.breaks(ds.load_constraints(), ds.dependabot_stacks())
    assert found == [], "\n".join(b.said() for b in found)


def test_every_constraint_is_named_for_a_stack_dependabot_moves_together() -> None:
    stacks = ds.dependabot_stacks()
    constraints = ds.load_constraints()
    assert constraints, "backend/constraints.txt holds no bound"
    for c in constraints:
        assert c.stack in stacks, f"constraints.txt:{c.line}: no dependabot group named {c.stack!r}"
        assert ds.stack_of(c.requirement.name, {c.stack: stacks[c.stack]}) == c.stack, (
            f"constraints.txt:{c.line}: {c.requirement.name} is not one of group {c.stack!r}'s packages")


def test_the_stacks_that_broke_are_grouped() -> None:
    stacks = ds.dependabot_stacks()
    for package, stack in (("opentelemetry-sdk", "opentelemetry"), ("opentelemetry-exporter-otlp-proto-grpc",
                           "opentelemetry"), ("datasets", "huggingface"), ("huggingface-hub", "huggingface"),
                           ("transformers", "huggingface"), ("pydantic-core", "pydantic"),
                           ("google-cloud-compute", "google-cloud"), ("protobuf", "google-cloud")):
        assert ds.stack_of(package, stacks) == stack, package


def test_a_bare_install_of_the_requirements_applies_the_bounds() -> None:
    requirements = ds.REPO / "backend" / "requirements.txt"
    assert [str(c.requirement) for c in ds.effective_constraints(requirements)] == \
        [str(c.requirement) for c in ds.load_constraints()]
    # And pip itself reads it so: its own requirements-file parser.
    from pip._internal.network.session import PipSession
    from pip._internal.req.req_file import parse_requirements
    held = [r.requirement for r in parse_requirements(str(requirements), session=PipSession()) if r.constraint]
    assert sorted(held) == sorted(str(c.requirement) for c in ds.load_constraints())


def test_every_manifest_dependabot_reads_is_clean() -> None:
    found = ds.manifests()
    assert ds.REPO / "backend" / "requirements.txt" in found and ds.CONSTRAINTS in found
    problems = [p for path in found for p in ds.manifest_problems(path)]
    assert problems == [], "\n".join(problems)


# ---------------------------------------------------------- the three real breaks
def test_the_sdk_moved_alone_is_caught() -> None:
    found = ds.breaks([], STACKS, installed=env(
        opentelemetry_sdk=("1.45.1", []),
        opentelemetry_exporter_otlp_proto_grpc=("1.39.0", ["opentelemetry-sdk~=1.39.0"])))
    assert [b.said() for b in found] == [
        "opentelemetry-sdk 1.45.1 does not satisfy '~=1.39.0' (required by opentelemetry-exporter-otlp-proto-grpc 1.39.0)"]


def test_a_hub_transformers_refuses_is_caught() -> None:
    found = ds.breaks([], STACKS, installed=env(
        huggingface_hub=("1.33.0", []), transformers=("4.57.6", ["huggingface-hub<1.0,>=0.34.0"]),
        datasets=("5.1.0", ["huggingface-hub>=1.31"])))
    assert [(b.package, b.by) for b in found] == [("huggingface-hub", "transformers 4.57.6")]


def test_protobuf_7_is_caught_by_the_constraint() -> None:
    found = ds.breaks([constraint("protobuf<7")], STACKS, installed=env(protobuf=("7.34.0", [])))
    assert [b.said() for b in found] == [
        "protobuf 7.34.0 does not satisfy 'protobuf<7' (required by backend/constraints.txt:3 (stack google-cloud))"]


# ------------------------------------------------------------- each rule's edge
def test_a_bound_on_a_package_not_installed_breaks_nothing() -> None:
    assert ds.breaks([constraint("protobuf<7")], STACKS, installed=env()) == []


def test_a_bound_met_exactly_at_its_edge_holds() -> None:
    assert ds.breaks([constraint("protobuf<7")], STACKS, installed=env(protobuf=("6.99.99", []))) == []
    assert ds.breaks([constraint("protobuf<=7")], STACKS, installed=env(protobuf=("7", []))) == []


def test_a_requirement_whose_marker_does_not_apply_is_not_judged() -> None:
    found = ds.breaks([], STACKS, installed=env(
        transformers=("4.57.6", ['huggingface-hub<1.0; python_version < "3.0"',
                                 'huggingface-hub<1.0; extra == "dev"']),
        huggingface_hub=("1.33.0", [])))
    assert found == []


def test_a_package_outside_every_stack_is_not_judged() -> None:
    assert ds.breaks([], STACKS, installed=env(
        langfuse=("4.15.6", ["opentelemetry-sdk~=1.30.0"]), opentelemetry_sdk=("1.39.0", []))) == []


def test_a_requirement_on_something_not_installed_breaks_nothing() -> None:
    assert ds.breaks([], STACKS, installed=env(transformers=("4.57.6", ["tokenizers<0.23"]))) == []


def test_a_malformed_declaration_is_skipped_not_fatal() -> None:
    assert ds.breaks([], STACKS, installed=env(
        transformers=("4.57.6", ["this is not a requirement ((", "huggingface-hub<1.0"]),
        huggingface_hub=("0.36.0", []))) == []


def test_an_unreadable_installed_version_never_counts_as_satisfying() -> None:
    found = ds.breaks([constraint("protobuf<7")], STACKS, installed=env(protobuf=("not-a-version", [])))
    assert [b.installed for b in found] == ["not-a-version"]


def test_a_pre_release_satisfies_the_pin_it_is() -> None:
    assert ds.breaks([], STACKS, installed=env(
        opentelemetry_sdk=("1.39.0", ["opentelemetry-semantic-conventions==0.60b0"]),
        opentelemetry_semantic_conventions=("0.60b0", []))) == []


def test_any_version_satisfies_a_bare_requirement() -> None:
    assert ds.breaks([], STACKS, installed=env(
        transformers=("4.57.6", ["huggingface-hub"]), huggingface_hub=("9.0", []))) == []


def test_a_package_with_no_version_is_said_as_not_installed() -> None:
    assert ds.Break("x", None, "<1", "y").said() == "x not installed does not satisfy '<1' (required by y)"


# ------------------------------------------------------------- reading the files
def test_a_constraint_outside_any_stack_is_refused(tmp_path: Path) -> None:
    (tmp_path / "c.txt").write_text("# no stack named\nprotobuf<7\n")
    with pytest.raises(ValueError, match="c.txt:2: 'protobuf<7' is not under a '# stack:' line"):
        ds.load_constraints(tmp_path / "c.txt")


def test_a_line_that_is_not_a_requirement_is_refused(tmp_path: Path) -> None:
    (tmp_path / "c.txt").write_text("# stack: google-cloud\nprotobuf <<< 7\n")
    with pytest.raises(ValueError, match="c.txt:2: 'protobuf <<< 7' is not a requirement"):
        ds.load_constraints(tmp_path / "c.txt")


def test_constraints_are_read_with_their_stack_line_and_inline_comments_dropped(tmp_path: Path) -> None:
    (tmp_path / "c.txt").write_text("# header\n\n# stack: google-cloud. why\nprotobuf<7  # the reason\n"
                                    "# stack: huggingface\nhuggingface-hub<1.0\n")
    got = [(c.stack, str(c.requirement), c.line) for c in ds.load_constraints(tmp_path / "c.txt")]
    assert got == [("google-cloud", "protobuf<7", 4), ("huggingface", "huggingface-hub<1.0", 6)]


def test_only_the_pip_groups_are_stacks_and_same_named_groups_merge(tmp_path: Path) -> None:
    (tmp_path / "d.yml").write_text(
        "version: 2\nupdates:\n"
        "  - package-ecosystem: pip\n    directory: /a\n    groups:\n      hf:\n        patterns: [transformers]\n"
        "  - package-ecosystem: pip\n    directory: /b\n    groups:\n      hf:\n        patterns: [datasets]\n"
        "  - package-ecosystem: npm\n    directory: /c\n    groups:\n      react:\n        patterns: [react]\n")
    assert ds.dependabot_stacks(tmp_path / "d.yml") == {"hf": ("datasets", "transformers")}


def test_an_empty_dependabot_file_has_no_stacks(tmp_path: Path) -> None:
    (tmp_path / "d.yml").write_text("")
    assert ds.dependabot_stacks(tmp_path / "d.yml") == {}


@pytest.mark.parametrize("package, stack", [
    ("Huggingface_Hub", "huggingface"), ("huggingface.hub", "huggingface"),
    ("opentelemetry_exporter_otlp", "opentelemetry"), ("google-auth-oauthlib", "google-cloud"),
    ("protobuf", "google-cloud"), ("anthropic", None), ("opentelemetry", None),
])
def test_a_package_is_placed_in_its_stack_by_canonical_name(package: str, stack) -> None:
    assert ds.stack_of(package, STACKS) == stack


# ------------------------------------------------------------- the reader itself
def test_the_environment_is_read_from_installed_metadata() -> None:
    from importlib import metadata
    installed = ds._installed()
    assert installed["packaging"][0] == metadata.version("packaging")
    assert installed["pytest"][0] == metadata.version("pytest") and isinstance(installed["pytest"][1], list)


def test_an_absent_or_unreadable_version_never_satisfies() -> None:
    req = Requirement("protobuf<7")
    assert ds._satisfies(None, req) is False and ds._satisfies("not-a-version", req) is False
    assert ds._satisfies("6.0", req) is True


def test_a_finding_and_a_constraint_cannot_be_changed_once_made() -> None:
    import dataclasses
    with pytest.raises(dataclasses.FrozenInstanceError):
        constraint("protobuf<7").stack = "x"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        ds.Break("a", "1", "<2", "b").package = "c"  # type: ignore[misc]


def test_what_the_module_offers_is_all_there() -> None:
    assert {"breaks", "load_constraints", "dependabot_stacks", "stack_of"} <= set(ds.__all__)
    assert all(hasattr(ds, name) for name in ds.__all__)


# ----------------------------------------------- manifests as dependabot reads them
def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_the_line_that_broke_dependabot_is_caught(tmp_path: Path) -> None:
    write(tmp_path / "constraints.txt", "# stack: google-cloud\nprotobuf<7\n")
    req = write(tmp_path / "requirements.txt",
                "-c constraints.txt  # bounds coupled stacks need (backend/constraints.txt)\nfastapi==1\n")
    assert ds.manifest_problems(req) == [
        "requirements.txt:1: a comment on an include line: "
        "'-c constraints.txt  # bounds coupled stacks need (backend/constraints.txt)'"]


@pytest.mark.parametrize("line", ["--constraint=constraints.txt # why", "-r other.txt#why",
                                  "--requirement other.txt  # why"])
def test_a_comment_on_any_spelling_of_an_include_is_caught(tmp_path: Path, line: str) -> None:
    write(tmp_path / "constraints.txt", "")
    write(tmp_path / "other.txt", "")
    req = write(tmp_path / "requirements.txt", line + "\n")
    assert [p.split(":", 2)[2].strip().startswith("a comment on an include line") for p in ds.manifest_problems(req)] \
        == [True]


def test_a_comment_line_and_a_pinned_line_with_a_comment_are_fine(tmp_path: Path) -> None:
    write(tmp_path / "constraints.txt", "")
    req = write(tmp_path / "requirements.txt", "# about -c constraints.txt\n-c constraints.txt\nx==1  # why\n")
    assert ds.manifest_problems(req) == []


def test_crlf_and_non_utf8_and_a_missing_include_are_caught(tmp_path: Path) -> None:
    crlf = tmp_path / "requirements-a.txt"
    crlf.write_bytes(b"x==1\r\n")
    latin = tmp_path / "requirements-b.txt"
    latin.write_bytes("caf\xe9==1\n".encode("latin-1"))
    missing = write(tmp_path / "requirements-c.txt", "-r nowhere.txt\n")
    assert ds.manifest_problems(crlf) == ["requirements-a.txt: CRLF line ends"]
    assert ds.manifest_problems(latin)[0].startswith("requirements-b.txt: not UTF-8")
    assert ds.manifest_problems(missing) == ["requirements-c.txt:1: includes nowhere.txt, which does not exist"]


def test_includes_resolve_relative_to_their_file_in_every_spelling(tmp_path: Path) -> None:
    req = write(tmp_path / "sub" / "requirements.txt",
                "-r a.txt\n-c b.txt\n--requirement=c.txt\n--constraint d.txt\n  -r   e.txt  \nx==1\n")
    got = [(i.kind, i.target, i.line) for i in ds.includes(req)]
    base = tmp_path / "sub"
    assert got == [("requirement", base / "a.txt", 1), ("constraint", base / "b.txt", 2),
                   ("requirement", base / "c.txt", 3), ("constraint", base / "d.txt", 4),
                   ("requirement", base / "e.txt", 5)]


def test_constraints_reached_through_a_nested_include_count_and_a_loop_ends(tmp_path: Path) -> None:
    write(tmp_path / "constraints.txt", "# stack: google-cloud\nprotobuf<7\n")
    write(tmp_path / "inner" / "requirements.txt", "-c ../constraints.txt\n-r ../requirements.txt\n")
    top = write(tmp_path / "requirements.txt", "-r inner/requirements.txt\n-r missing.txt\n")
    assert [str(c.requirement) for c in ds.effective_constraints(top)] == ["protobuf<7"]


def test_the_manifests_are_found_from_the_dependabot_config_alone(tmp_path: Path) -> None:
    config = write(tmp_path / ".github" / "dependabot.yml",
                   "version: 2\nupdates:\n  - package-ecosystem: pip\n    directory: /py\n"
                   "  - package-ecosystem: npm\n    directory: /web\n")
    keep = [write(tmp_path / "py" / name, "") for name in
            ("requirements.txt", "constraints.txt", "requirements-brain.txt", "deep/requirements_ml.txt")]
    for skipped in ("py/notes.txt", "py/node_modules/requirements.txt", "py/venv/requirements.txt",
                    "web/requirements.txt", "py/requirements.in"):
        write(tmp_path / skipped, "")
    assert ds.pip_directories(config, tmp_path) == [tmp_path / "py"]
    assert ds.manifests(config, tmp_path) == sorted(keep)


def test_an_include_cannot_be_changed_once_read(tmp_path: Path) -> None:
    import dataclasses
    write(tmp_path / "constraints.txt", "")
    [inc] = ds.includes(write(tmp_path / "requirements.txt", "-c constraints.txt\n"))
    with pytest.raises(dataclasses.FrozenInstanceError):
        inc.kind = "requirement"  # type: ignore[misc]


# -------------------------------------- the config watches what the tree holds
def test_the_dependabot_config_and_the_tree_agree() -> None:
    problems = ds.watch_problems()
    assert problems == [], "\n".join(problems)


def tree(tmp_path: Path, config: str, files: Dict[str, str]) -> Path:
    write(tmp_path / ".github" / "dependabot.yml", "version: 2\nupdates:\n" + config)
    for name, text in files.items():
        write(tmp_path / name, text)
    return tmp_path / ".github" / "dependabot.yml"


def test_a_watch_on_a_folder_without_its_manifests_is_caught(tmp_path: Path) -> None:
    # The two that failed every week: docker in /, terraform in a folder that is not there.
    config = tree(tmp_path, '  - package-ecosystem: docker\n    directory: "/"\n'
                            '  - package-ecosystem: terraform\n    directory: "/infrastructure"\n', {})
    assert ds.watch_problems(config, tmp_path) == [
        "docker watches /, which holds no docker manifest",
        "terraform watches /infrastructure, which does not exist"]


def test_a_manifest_no_entry_watches_is_caught_unless_excluded(tmp_path: Path) -> None:
    config = tree(tmp_path, '  - package-ecosystem: docker\n    directories: ["/docker"]\n',
                  {"docker/Dockerfile.a": "", "deploy/Dockerfile.b": "", "vendored/Dockerfile.c": ""})
    assert ds.watch_problems(config, tmp_path) == [
        "deploy/Dockerfile.b: a docker manifest no dependabot entry watches",
        "vendored/Dockerfile.c: a docker manifest no dependabot entry watches"]
    excluded = tree(tmp_path, '  - package-ecosystem: docker\n    directories: ["/docker", "/deploy"]\n'
                              '    exclude-paths: ["vendored/**"]\n', {})
    assert ds.watch_problems(excluded, tmp_path) == []


def test_an_ecosystem_the_check_cannot_read_is_said(tmp_path: Path) -> None:
    config = tree(tmp_path, '  - package-ecosystem: cargo\n    directory: "/"\n', {})
    assert ds.watch_problems(config, tmp_path)[0] == "ecosystem 'cargo' is not one this check knows how to read"


def test_a_glob_directory_is_expanded_against_the_tree(tmp_path: Path) -> None:
    config = tree(tmp_path, '  - package-ecosystem: terraform\n    directories: ["/tf", "/tf/modules/*"]\n',
                  {"tf/main.tf": "", "tf/modules/net/main.tf": "", "tf/modules/db/main.tf": ""})
    assert sorted(w.directory for w in ds.watches(config, tmp_path)) == sorted(
        [tmp_path / "tf", tmp_path / "tf/modules/db", tmp_path / "tf/modules/net"])
    assert ds.watch_problems(config, tmp_path) == []


def test_pip_reads_subfolders_and_npm_does_not(tmp_path: Path) -> None:
    config = tree(tmp_path, '  - package-ecosystem: pip\n    directory: "/"\n'
                            '  - package-ecosystem: npm\n    directory: "/web"\n',
                  {"requirements.txt": "", "svc/deep/requirements-x.txt": "", "web/package.json": "{}",
                   "web/sub/package.json": "{}"})
    assert ds.watch_problems(config, tmp_path) == ["web/sub/package.json: a npm manifest no dependabot entry watches"]


def test_workflows_are_the_files_directly_in_their_folder(tmp_path: Path) -> None:
    config = tree(tmp_path, '  - package-ecosystem: github-actions\n    directory: "/"\n',
                  {".github/workflows/ci.yml": "", ".github/workflows/config/settings.yml": "",
                   ".github/labeler.yml": ""})
    [watch] = ds.watches(config, tmp_path)
    assert ds.manifests_of(watch, ds.tracked_files(tmp_path), tmp_path) == [tmp_path / ".github/workflows/ci.yml"]
    assert ds.watch_problems(config, tmp_path) == []


def test_only_files_git_tracks_count_in_a_git_tree(tmp_path: Path) -> None:
    import subprocess
    write(tmp_path / "requirements.txt", "")
    write(tmp_path / "untracked" / "requirements.txt", "")
    git = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, capture_output=True, check=True)  # noqa: E731
    git("init", "-q")
    git("add", "requirements.txt")
    assert ds.tracked_files(tmp_path) == [tmp_path / "requirements.txt"]


def test_outside_git_the_files_on_disk_count_without_foreign_folders(tmp_path: Path) -> None:
    write(tmp_path / "a" / "requirements.txt", "")
    write(tmp_path / "node_modules" / "x" / "package.json", "{}")
    write(tmp_path / "venv" / "requirements.txt", "")
    assert ds.tracked_files(tmp_path) == [tmp_path / "a" / "requirements.txt"]


def test_a_watch_and_an_ecosystem_cannot_be_changed() -> None:
    import dataclasses
    with pytest.raises(dataclasses.FrozenInstanceError):
        ds.ECOSYSTEMS["pip"].recursive = False  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        ds.Watch("pip", Path("/")).ecosystem = "npm"  # type: ignore[misc]


def test_a_dot_folder_is_named_as_it_is(tmp_path: Path) -> None:
    config = tree(tmp_path, '  - package-ecosystem: npm\n    directory: "/.tools"\n', {})
    assert ds.watch_problems(config, tmp_path) == ["npm watches /.tools, which does not exist"]


def test_when_git_cannot_run_the_files_on_disk_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    write(tmp_path / "requirements.txt", "")

    def no_git(*a: Any, **kw: Any) -> Any:
        raise OSError("git is not installed")
    monkeypatch.setattr(subprocess, "run", no_git)
    assert ds.tracked_files(tmp_path) == [tmp_path / "requirements.txt"]


def test_a_watch_reads_only_its_ecosystems_manifests(tmp_path: Path) -> None:
    config = tree(tmp_path, '  - package-ecosystem: pip\n    directory: "/"\n'
                            '  - package-ecosystem: cargo\n    directory: "/"\n',
                  {"requirements.txt": "", "README.md": "", "notes.txt": "", "docker/Dockerfile": ""})
    files = ds.tracked_files(tmp_path)
    pip, cargo = ds.watches(config, tmp_path)
    assert ds.manifests_of(pip, files, tmp_path) == [tmp_path / "requirements.txt"]
    assert ds.manifests_of(cargo, files, tmp_path) == []
    assert "docker/Dockerfile: a docker manifest no dependabot entry watches" in ds.watch_problems(config, tmp_path)


def test_a_watch_whose_only_manifests_are_excluded_holds_none(tmp_path: Path) -> None:
    config = tree(tmp_path, '  - package-ecosystem: docker\n    directories: ["/docker"]\n'
                            '    exclude-paths: ["docker/Dockerfile.*"]\n', {"docker/Dockerfile.old": ""})
    [watch] = ds.watches(config, tmp_path)
    assert ds.manifests_of(watch, ds.tracked_files(tmp_path), tmp_path) == []
    assert ds.watch_problems(config, tmp_path) == ["docker watches /docker, which holds no docker manifest"]
