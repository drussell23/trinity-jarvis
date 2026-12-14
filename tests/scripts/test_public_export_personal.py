"""The operator's own names: looked for from a private file no repository holds."""
from __future__ import annotations

import copy
import os
import types

import pytest

from backend.core import state_dirs
from scripts.public_export import personal, pii, policy as policy_file, report
from scripts.public_export.audit import Report

POLICY = policy_file.load()
#: a stand-in for a person's name, in no repository's text
NAME = "Zebulon"


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setattr(state_dirs, "get", lambda: types.SimpleNamespace(config_dir=tmp_path))
    return tmp_path


def written(config, text: str, mode: int = 0o600):
    path = config / POLICY["pii"]["personal_file"]
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)
    return path


def test_the_file_is_named_by_the_policy_and_lives_in_the_config_folder(config):
    assert personal.location(POLICY) == config / "pii_patterns.local.yaml"


@pytest.mark.parametrize("name", ["", "../x.yaml", "sub/x.yaml", 7])
def test_the_policy_names_a_plain_file(name):
    broken = copy.deepcopy(POLICY)
    broken["pii"]["personal_file"] = name
    with pytest.raises(policy_file.PolicyError):
        personal.location(broken)


def test_an_absent_file_looks_for_nothing_and_says_so(config):
    found = personal.load(POLICY)
    assert (found.loaded, found.rules) == (False, {})
    text = report.as_text(Report("jarvis", "0" * 40, personal_names=found.loaded), [], 5)
    assert "NOT looked for" in text


def test_a_present_file_finds_the_name_in_text_and_in_a_path_and_never_keeps_it(config):
    written(config, f"patterns:\n  first_name: '\\b{NAME}\\b'\n")
    gate = pii.Gate(POLICY)
    found = gate.scan(f"docs/{NAME}/notes.md", f"one\nwritten by {NAME} here\n")
    assert [(f.rule, f.line, f.note) for f in found] == [("first_name", 0, "in the path"), ("first_name", 2, "")]
    assert gate.scan("a.md", f"{NAME.lower()}bury and Zeb\n") == []


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps no group or other bits")
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
def test_a_file_others_can_read_or_write_is_refused(config, mode):
    written(config, f"patterns:\n  first_name: '{NAME}'\n", mode)
    with pytest.raises(policy_file.PolicyError, match="chmod 600"):
        personal.load(POLICY)


@pytest.mark.parametrize("text", ["patterns: [a, b]\n", "patterns: {}\n", "other: 1\n",
                                  "patterns: {a: x}\nextra: 1\n", "patterns: {a: [\n", "- just a list\n"])
def test_a_malformed_file_is_refused(config, text):
    written(config, text)
    with pytest.raises(policy_file.PolicyError):
        personal.load(POLICY)


def test_a_pattern_that_does_not_compile_is_refused_by_rule_not_by_text(config):
    written(config, f"patterns:\n  first_name: '({NAME}'\n")
    with pytest.raises(policy_file.PolicyError, match="first_name") as refused:
        personal.load(POLICY)
    assert NAME not in str(refused.value)


def test_a_personal_rule_may_not_replace_one_of_the_policys(config):
    written(config, f"patterns:\n  home_folder: '{NAME}'\n")
    with pytest.raises(policy_file.PolicyError, match="home_folder"):
        pii.Gate(POLICY)


def test_a_push_needs_the_file_and_an_audit_does_not():
    personal.required(personal.Personal({"n": __import__("re").compile(NAME)}, "f", loaded=True))
    with pytest.raises(policy_file.PolicyError, match="not there"):
        personal.required(personal.Personal(where="pii_patterns.local.yaml"))


def test_no_name_pattern_is_written_in_the_policy():
    assert set(POLICY["pii"]["patterns"]) == {"home_folder", "windows_home_folder"}
