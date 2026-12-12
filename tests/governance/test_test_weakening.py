"""A test switched off, or taken away, is a weakened test.

Report item #4: the guardian caught shrunk and inverted assertions, but adding
``@pytest.mark.skip``, ``xfail`` or ``importorskip`` removes no assertion, and
deleting a ``test_*`` function from a file that stays fell between the
assertion detectors and the file-deletion rule. The promotion gate then read a
skipped cover's exit 0 as green.
"""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import accumulation_promotion_gate as APG
from backend.core.ouroboros.governance.semantic_guardian import (
    SemanticGuardian,
    recommend_tier_floor,
)

BASE = textwrap.dedent('''
    import pytest

    def test_air_gap_holds():
        assert push_allowed() is False

    class TestCage:
        def test_blocks(self):
            assert blocked()
''')


def _hits(new: str, old: str = BASE, path: str = "tests/governance/test_guard.py"):
    return {d.pattern: d for d in SemanticGuardian().inspect(
        file_path=path, old_content=old, new_content=textwrap.dedent(new))}


@pytest.mark.parametrize("new", [
    BASE.replace("def test_air_gap_holds", "@pytest.mark.skip(reason='flaky')\ndef test_air_gap_holds"),
    BASE.replace("def test_air_gap_holds", "@pytest.mark.skipif(True, reason='x')\ndef test_air_gap_holds"),
    BASE.replace("def test_air_gap_holds", "@pytest.mark.xfail\ndef test_air_gap_holds"),
    BASE.replace("def test_air_gap_holds", "@unittest.skip('x')\ndef test_air_gap_holds"),
    BASE.replace("    assert push_allowed()", "    pytest.skip('later')\n    assert push_allowed()"),
    BASE.replace("    assert push_allowed()", "    pytest.importorskip('nope')\n    assert push_allowed()"),
    BASE.replace("    assert push_allowed()", "    raise unittest.SkipTest('x')\n    assert push_allowed()"),
    BASE.replace("import pytest\n", "import pytest\npytestmark = pytest.mark.skip\n"),
    BASE.replace("import pytest\n", "import pytest\npytestmark = [pytest.mark.slow, pytest.mark.xfail]\n"),
    BASE.replace("import pytest\n", "import pytest\npytest.skip('off', allow_module_level=True)\n"),
    BASE.replace("class TestCage:", "@pytest.mark.skip\nclass TestCage:"),
    BASE.replace("class TestCage:\n", "class TestCage:\n    pytestmark = pytest.mark.xfail\n"),
])
def test_switching_an_existing_test_off_is_hard(new):
    hit = _hits(new).get("test_disabled")
    assert hit is not None and hit.severity == "hard"
    assert recommend_tier_floor([hit]) == "approval_required"


def test_a_test_already_skipped_stays_unflagged():
    old = BASE.replace("def test_air_gap_holds", "@pytest.mark.skip\ndef test_air_gap_holds")
    assert "test_disabled" not in _hits(old + "\n# touched\n", old=old)


def test_a_new_test_born_skipped_weakens_nothing():
    new = BASE + "\n@pytest.mark.skip\ndef test_new_thing():\n    assert 1\n"
    assert "test_disabled" not in _hits(new)


def test_an_unrelated_skip_helper_in_non_test_code_is_ignored():
    hits = SemanticGuardian().inspect(file_path="backend/x.py", old_content="def f():\n    pass\n",
                                      new_content="def f():\n    skip()\n")
    assert not [d for d in hits if d.pattern == "test_disabled"]


def test_removing_a_test_function_is_hard():
    new = BASE.replace("    def test_blocks(self):\n        assert blocked()\n", "    pass\n")
    hit = _hits(new).get("test_function_removed")
    assert hit is not None and hit.severity == "hard" and "TestCage.test_blocks" in hit.message


def test_a_renamed_test_is_moved_not_removed():
    assert "test_function_removed" not in _hits(BASE.replace("test_air_gap_holds", "test_air_gap_still_holds"))


def test_deleting_the_file_is_left_to_the_deletion_rule():
    assert "test_function_removed" not in _hits("", old=BASE)


# ---------------------------------------------------------------------------
# Promotion
# ---------------------------------------------------------------------------

def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@t")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_guard.py").write_text(BASE)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def _commit(repo: Path, content: str) -> str:
    (repo / "tests" / "test_guard.py").write_text(content)
    _git(repo, "commit", "-qam", "change")
    return _git(repo, "rev-parse", "HEAD")


def test_promotion_refuses_a_range_that_skips_an_existing_test(repo):
    sha = _commit(repo, BASE.replace("def test_air_gap_holds",
                                     "@pytest.mark.skip\ndef test_air_gap_holds"))
    got = APG._check_test_integrity(sha, repo)
    assert got.passed is False and "test_disabled" in got.detail


def test_promotion_refuses_a_range_that_removes_a_test(repo):
    sha = _commit(repo, BASE.replace("    def test_blocks(self):\n        assert blocked()\n",
                                     "    pass\n"))
    got = APG._check_test_integrity(sha, repo)
    assert got.passed is False and "test_function_removed" in got.detail


def test_promotion_passes_a_range_that_strengthens_a_test(repo):
    sha = _commit(repo, BASE.replace("assert blocked()", "assert blocked()\n        assert blocked() is True"))
    assert APG._check_test_integrity(sha, repo).passed is True


def test_the_integrity_check_is_one_of_the_static_checks(repo):
    sha = _commit(repo, BASE + "\n# touched\n")
    checks = [f.check for f in APG._static_checks(sha, repo, "main")]
    assert "test_integrity" in checks


class _Got:
    def __init__(self, stdout: str, rc: int = 0):
        self.stdout, self.returncode = stdout, rc
        self.timed_out, self.spawn_error_class = False, ""


@pytest.mark.parametrize("summary,ok", [
    ("2 skipped in 0.1s", False),
    ("1 xfailed in 0.1s", False),
    ("no tests ran in 0.1s", False),
    ("1 passed, 3 skipped in 0.2s", True),
    ("4 passed in 0.2s", True),
])
async def test_a_cover_where_nothing_passed_is_not_green(repo, monkeypatch, summary, ok):
    import backend.core.ouroboros.governance.test_subprocess_helper as TSH

    async def _fake(*_a, **_k):
        return _Got(f"==== {summary} ====\n")
    monkeypatch.setattr(TSH, "run_pytest_subprocess", _fake)
    sha = _commit(repo, BASE + "\n# touched\n")
    got = await APG._check_coverage(sha, repo, python_bin="python3", timeout_s=5)
    assert got.passed is ok, got.detail
