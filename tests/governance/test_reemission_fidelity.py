"""Re-emission fidelity: a whole-file answer must reach the original's end.

Pins the 2026-10-19 landing 08c8ea415b: the 30B narrowed three bare
``except:`` clauses in test_stereo_vision.py and stopped two lines short of
the file, dropping the fatal handler's ``traceback.print_exc()``. Generation
finished normally, the 50% length floor passed it, and the suite stayed green.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import providers
from backend.core.ouroboros.governance.op_context import OperationContext
from backend.core.ouroboros.governance.providers import (
    _format_syntax_feedback,
    _parse_generation_response,
    syntax_only,
)
from backend.core.ouroboros.governance.reemission_fidelity import tail_loss
from backend.core.ouroboros.governance.semantic_guardian import (
    SemanticGuardian,
    recommend_tier_floor,
)

TARGET = "test_stereo_vision.py"

# The shape of the real file's ending, before and after the landing.
ORIGINAL = '''\
#!/usr/bin/env python3
"""Stereo vision test."""
import asyncio
import subprocess


async def speak(message):
    try:
        await asyncio.sleep(0)
    except:
        pass


if __name__ == "__main__":
    try:
        asyncio.run(speak("hi"))
    except Exception as e:
        print(f"Fatal error: {e}")
        subprocess.run(["say", str(e)[:50]])
        import traceback
        traceback.print_exc()
'''
REWRITE = ORIGINAL.replace("    except:\n", "    except Exception:\n")
LANDED = REWRITE.replace("        import traceback\n        traceback.print_exc()\n", "")
LANDED_RATIONALE = (
    "Replace bare 'except:' statements with 'except Exception:' to prevent "
    "swallowing KeyboardInterrupt and SystemExit while maintaining existing "
    "error handling behavior."
)


# ---------------------------------------------------------------------------
# The predicate
# ---------------------------------------------------------------------------


def test_the_landed_candidate_is_a_tail_loss():
    loss = tail_loss(TARGET, ORIGINAL, LANDED)
    assert loss is not None
    assert loss.count == 2
    assert loss.kept_through == len(ORIGINAL.splitlines()) - 2
    assert loss.first_dropped == "import traceback"
    assert loss.last_dropped == "traceback.print_exc()"
    assert loss.vanished == {"traceback", "print_exc"}


def test_its_own_rationale_does_not_account_for_it():
    loss = tail_loss(TARGET, ORIGINAL, LANDED)
    assert not loss.accounted_by(LANDED_RATIONALE)


def test_naming_what_was_removed_accounts_for_it():
    loss = tail_loss(TARGET, ORIGINAL, LANDED)
    assert loss.accounted_by("Also drop the redundant Traceback dump at the end.")


def test_names_that_survive_elsewhere_do_not_account_for_it():
    # `e`, `print`, `Exception` all stay in the file (or are builtins), so
    # mentioning them says nothing about the lines that went.
    loss = tail_loss(TARGET, ORIGINAL, LANDED)
    assert not loss.accounted_by("print the exception e, e.g. via subprocess")


def test_a_span_with_nothing_unique_accepts_any_of_its_names():
    original = "def main():\n    return 1\n\n\nmain()\n"
    candidate = "def main():\n    return 1\n"
    loss = tail_loss("tool.py", original, candidate)
    assert loss is not None and loss.vanished == frozenset()
    assert loss.accounted_by("Remove the module-level main() call")
    assert not loss.accounted_by("Tidy the return value")


def test_sse_contract_all_removal_is_a_tail_loss():
    original = 'def a():\n    pass\n\n\n__all__ = [\n    "a",\n]\n'
    candidate = "def a():\n    pass\n"
    loss = tail_loss("backend/api/sse_contract.py", original, candidate)
    assert loss is not None and "__all__" in loss.vanished


@pytest.mark.parametrize("candidate", [
    ORIGINAL,                                     # unchanged
    REWRITE,                                      # edit elsewhere, ending intact
    REWRITE + "\n\n\n",                           # trailing blank lines
    REWRITE + "        raise\n",                  # appended
    REWRITE.replace("traceback.print_exc()", "traceback.print_exc(limit=3)"),  # last line edited
])
def test_an_intact_ending_is_not_a_loss(candidate):
    assert tail_loss(TARGET, ORIGINAL, candidate) is None


def test_dropping_only_trailing_comments_is_not_a_loss():
    original = "x = 1\ny = 2\n# end of module\n# vim: set ts=4\n"
    assert tail_loss("m.py", original, "x = 1\ny = 2\n") is None


def test_new_and_emptied_files_are_not_a_loss():
    assert tail_loss("m.py", "", "x = 1\n") is None
    assert tail_loss("m.py", "x = 1\n", "") is None


def test_crlf_original_against_lf_candidate():
    original = ORIGINAL.replace("\n", "\r\n")
    assert tail_loss(TARGET, original, REWRITE) is None
    assert tail_loss(TARGET, original, LANDED) is not None


def test_non_python_file_tail_loss():
    original = "a: 1\nb: 2\nc: 3\n"
    loss = tail_loss("conf.yaml", original, "a: 1\nb: 2\n")
    assert loss is not None and loss.first_dropped == "c: 3"


def test_untokenizable_original_still_judged():
    original = "def f(:\n    pass\nx = 1\n"
    assert tail_loss("broken.py", original, "def f(:\n    pass\n") is not None


# ---------------------------------------------------------------------------
# The parser
# ---------------------------------------------------------------------------


def _ctx():
    return OperationContext.create(target_files=(TARGET,), description="narrow bare excepts")


def _parse(tmp_path: Path, candidates, schema="2b.1"):
    (tmp_path / TARGET).write_text(ORIGINAL, encoding="utf-8")
    raw = json.dumps({"schema_version": schema, "candidates": candidates})
    return _parse_generation_response(
        raw, "local", 0.1, _ctx(), "h" * 64, TARGET, repo_root=tmp_path,
    )


def _cand(cid, content, rationale=LANDED_RATIONALE):
    return {"candidate_id": cid, "file_path": TARGET, "full_content": content,
            "rationale": rationale}


def test_parser_rejects_the_landed_candidate(tmp_path):
    with pytest.raises(RuntimeError, match="content_failure:all_candidates_tail_loss") as ei:
        _parse(tmp_path, [_cand("c1", LANDED)])
    (fail,) = ei.value.syntax_failures
    assert fail["kind"] == "tail_loss"
    assert fail["file_path"] == TARGET
    assert fail["last_missing"] == "traceback.print_exc()"
    # Not a parse error: the training recorder must not grade it as one.
    assert syntax_only(ei.value.syntax_failures) == []


def test_parser_keeps_the_sibling_that_reached_the_end(tmp_path):
    result = _parse(tmp_path, [_cand("c1", LANDED), _cand("c2", REWRITE)])
    assert [c["candidate_id"] for c in result.candidates] == ["c2"]


def test_parser_passes_an_announced_removal(tmp_path):
    result = _parse(tmp_path, [_cand(
        "c1", LANDED, "Narrow the bare excepts and drop the traceback dump.",
    )])
    assert len(result.candidates) == 1


def test_parser_checks_every_file_of_a_multi_file_candidate(tmp_path):
    (tmp_path / "other.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
    cand = {"candidate_id": "c1", "rationale": LANDED_RATIONALE, "files": [
        {"file_path": "other.py", "full_content": "a = 1\nb = 2\n", "rationale": ""},
        {"file_path": TARGET, "full_content": LANDED, "rationale": ""},
    ]}
    with pytest.raises(RuntimeError, match="all_candidates_tail_loss"):
        _parse(tmp_path, [cand])


def test_length_floor_measures_each_candidate_against_its_own_file(tmp_path):
    # A short sibling file is not "too short" for the op's (longer) target.
    (tmp_path / "other.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
    cand = {"candidate_id": "c1", "rationale": "both", "files": [
        {"file_path": "other.py", "full_content": "a = 1\nb = 3\n", "rationale": ""},
        {"file_path": TARGET, "full_content": REWRITE, "rationale": ""},
    ]}
    result = _parse(tmp_path, [cand])
    assert [f["file_path"] for f in result.candidates[0]["files"]] == ["other.py", TARGET]


def test_parser_leaves_a_stated_diff_deletion_to_the_gate(tmp_path):
    n = len(ORIGINAL.splitlines())
    diff = (
        f"--- a/{TARGET}\n+++ b/{TARGET}\n@@ -{n - 2},3 +{n - 2},1 @@\n"
        "         subprocess.run([\"say\", str(e)[:50]])\n"
        "-        import traceback\n"
        "-        traceback.print_exc()\n"
    )
    result = _parse(tmp_path, [{
        "candidate_id": "c1", "file_path": TARGET, "unified_diff": diff,
        "rationale": "tidy",
    }], schema="2b.1-diff")
    assert result.candidates and "print_exc" not in result.candidates[0]["full_content"]


def test_parser_guard_has_a_kill_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_REEMISSION_TAIL_GUARD_ENABLED", "false")
    assert len(_parse(tmp_path, [_cand("c1", LANDED)]).candidates) == 1


def test_a_syntax_failure_beside_a_tail_loss_keeps_the_syntax_reason(tmp_path):
    with pytest.raises(RuntimeError, match="all_candidates_syntax_error") as ei:
        _parse(tmp_path, [_cand("c1", LANDED), _cand("c2", "def broken(:\n")])
    assert [f["kind"] for f in ei.value.syntax_failures] == ["tail_loss", "syntax"]
    assert [f["kind"] for f in syntax_only(ei.value.syntax_failures)] == ["syntax"]


def test_feedback_tells_the_model_what_it_dropped(tmp_path):
    with pytest.raises(RuntimeError) as ei:
        _parse(tmp_path, [_cand("c1", LANDED)])
    text = _format_syntax_feedback(ei.value.syntax_failures)
    assert "stops before the original does" in text
    assert "does not parse" not in text
    assert "traceback.print_exc()" in text


def test_mixed_feedback_carries_both_directives():
    text = _format_syntax_feedback([
        {"kind": "tail_loss", "file_path": "a.py", "message": "ends early",
         "last_missing": "z()"},
        {"file_path": "b.py", "line": 3, "message": "invalid syntax"},  # pre-`kind` record
    ])
    assert "stops before the original does" in text and "does not parse" in text
    assert "b.py line 3: invalid syntax" in text


def test_read_original_is_the_one_resolver(tmp_path):
    (tmp_path / "f.py").write_text("x\n", encoding="utf-8")
    assert providers._read_original("f.py", tmp_path) == "x\n"
    assert providers._read_original("missing.py", tmp_path) == ""
    assert providers._read_original("", tmp_path) == ""


# ---------------------------------------------------------------------------
# The guardian: every candidate source, no rationale -> a person confirms
# ---------------------------------------------------------------------------


def test_guardian_makes_a_lost_ending_need_approval():
    findings = SemanticGuardian().inspect(
        file_path=TARGET, old_content=ORIGINAL, new_content=LANDED,
    )
    hits = [f for f in findings if f.pattern == "trailing_code_dropped"]
    assert len(hits) == 1 and hits[0].severity == "hard"
    assert recommend_tier_floor(hits) == "approval_required"


def test_guardian_is_quiet_on_an_intact_ending():
    findings = SemanticGuardian().inspect(
        file_path=TARGET, old_content=ORIGINAL, new_content=REWRITE,
    )
    assert not [f for f in findings if f.pattern == "trailing_code_dropped"]
