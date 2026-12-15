"""What this repository tracks holds no database, no key file and no new unreadable file.

The judge is the public exporter's first gate (``scripts/public_export/blobs.py``),
which tells a file by its leading bytes, never by its name; the rule is the policy's
``tracking`` section. A refused file that is tracked today is named there by its exact
path, so the list can only shrink.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from scripts.public_export import blobs, policy, tree
from scripts.public_export.findings import Finding

REPO = str(Path(__file__).resolve().parents[1])


@pytest.fixture(scope="module")
def tracked() -> Tuple[Dict[str, Any], List[Finding]]:
    """The ``tracking`` rule and every finding of the blob gate over the index."""
    declared = policy.load()
    gate = blobs.Gate(declared)
    found = [gate.judge(entry, size, data)[1] for entry, size, data in blobs.read(REPO, tree.in_index(REPO), gate.max_bytes)]
    return policy.section(declared, "tracking", ("never", "accepted")), [finding for finding in found if finding]


def test_no_database_or_key_file_is_tracked(tracked):
    rule, found = tracked
    assert [finding.render() for finding in found if finding.rule in rule["never"]] == []


def test_every_other_refused_file_is_one_the_policy_names(tracked):
    rule, found = tracked
    unnamed = [finding.render() for finding in found
               if finding.rule not in rule["never"] and rule["accepted"].get(finding.path) != finding.rule]
    assert unnamed == []


def exported_manifest() -> Optional[Dict[str, Any]]:
    """The export manifest when this tree is a public snapshot (the exporter writes it at the
    policy's ``export.manifest``); None in the private repository."""
    location = Path(REPO) / str(policy.section(policy.load(), "export", ("manifest",))["manifest"])
    return json.loads(location.read_text()) if location.is_file() else None


def test_the_policy_names_no_file_that_is_no_longer_refused(tracked):
    """Privately: every accepted file is still tracked and still refused, so the list only
    shrinks. In a public snapshot the exporter left every accepted file behind: none is
    shipped, and the manifest counts as many left behind as the policy names."""
    rule, found = tracked
    held = exported_manifest()
    if held is None:
        still = {finding.path: finding.rule for finding in found}
        assert {path: kind for path, kind in rule["accepted"].items() if still.get(path) != kind} == {}
        return
    shipped = {entry.path for entry in tree.in_index(REPO)}
    assert sorted(path for path in rule["accepted"] if path in shipped) == []
    assert held["dropped"].get("tracking.accepted", 0) == len(rule["accepted"])


def test_a_kind_that_is_never_tracked_cannot_be_accepted(tracked):
    rule, _ = tracked
    assert sorted(set(rule["accepted"].values()) & set(rule["never"])) == []


def test_the_gate_reads_the_index_and_finds_text_there(tracked):
    """The findings above are read from something: the gate saw this file, as text."""
    gate = blobs.Gate(policy.load())
    here = [entry for entry in tree.in_index(REPO) if entry.path == "tests/test_no_secrets_or_dbs.py"]
    assert len(here) == 1
    (entry, size, data), = blobs.read(REPO, here, gate.max_bytes)
    assert gate.judge(entry, size, data) == (blobs.TEXT, None) and size == len(data) > 0
