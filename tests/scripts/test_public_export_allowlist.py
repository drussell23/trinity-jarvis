"""Allowed findings: one reviewed line each, by hash; never a path or a rule alone."""
from __future__ import annotations

import pytest

from scripts.public_export import allowlist, policy as policy_file
from scripts.public_export.findings import Finding

FOUND = Finding("pii", "home_folder", "docs/a.md", 2)
TEXT = "first\n  see   /Users/alice/x  \nthird\n"


def test_a_fingerprint_names_the_rule_the_path_and_the_line():
    base = allowlist.fingerprint(FOUND, "see /Users/alice/x")
    assert allowlist.fingerprint(FOUND, "  see\t/Users/alice/x ") == base          # whitespace collapsed
    assert allowlist.fingerprint(FOUND, "see /Users/alice/y") != base              # the line itself
    assert allowlist.fingerprint(Finding("pii", "home_folder", "docs/b.md", 2), "see /Users/alice/x") != base
    assert allowlist.fingerprint(Finding("secrets", "home_folder", "docs/a.md", 2), "see /Users/alice/x") != base
    assert allowlist.is_fingerprint(base) and "alice" not in base


def test_stamping_reads_the_findings_own_line_and_a_moved_line_stays_allowed():
    stamped, = allowlist.stamped([FOUND], TEXT)
    moved, = allowlist.stamped([Finding("pii", "home_folder", "docs/a.md", 4)], "a\nb\nc\nsee /Users/alice/x\n")
    assert stamped.digest == moved.digest == allowlist.fingerprint(FOUND, "see /Users/alice/x")


def test_a_whole_file_finding_is_bound_to_the_files_content():
    one = allowlist.whole_file(Finding("blobs", "png", "a.png"), "blob1")
    two = allowlist.whole_file(Finding("blobs", "png", "a.png"), "blob2")
    assert one.digest != two.digest


def test_split_sets_aside_only_what_was_allowed_and_says_which_entries_were_used():
    keep, drop = allowlist.stamped([FOUND, Finding("pii", "home_folder", "docs/a.md", 3)], TEXT)
    standing, used = allowlist.split([keep, drop], {keep.digest: "reviewed", "sha256:" + "f" * 64: "stale"})
    assert standing == [drop] and used == {keep.digest}


@pytest.mark.parametrize("entries", [["not", "a", "mapping"], {"abc": "short key"}, {"sha256:" + "g" * 64: "not hex"},
                                     {"sha256:" + "a" * 64: "  "}, {"a" * 64: "no scheme"},
                                     {"md5:" + "a" * 64: "another scheme"}])
def test_a_malformed_allowlist_is_refused(entries):
    with pytest.raises(policy_file.PolicyError):
        allowlist.declared({"allowed_findings": entries})


def test_no_allowlist_allows_nothing():
    assert allowlist.declared({}) == {}


def test_a_proposal_names_places_and_hashes_never_the_text():
    stamped = allowlist.stamped([FOUND], TEXT)
    told = allowlist.proposal(stamped)
    assert stamped[0].digest in told and "docs/a.md:2" in told and "REVIEW" in told
    assert "/Users/alice" not in told


def test_a_fingerprint_names_its_scheme_so_the_policy_holding_it_reads_as_digests():
    from scripts.public_export import secret_scan
    print_ = allowlist.stamped([FOUND], TEXT)[0].digest
    assert allowlist.is_fingerprint(print_) and print_.startswith("sha256:")
    line = f'  "{print_}": "an example in documentation (pii/home_folder docs/a.md:2)"\n'
    assert secret_scan.Gate(policy_file.load()).scan("config/public_export_policy.yaml", line) == []
    assert allowlist.declared({"allowed_findings": {print_: "reviewed"}}) == {print_: "reviewed"}
