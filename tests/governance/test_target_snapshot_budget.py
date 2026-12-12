"""The file a diff is written against is shown whole when the window can carry it.

Measured on the held-out set 2026-10-31: the full codegen builder cut 139 of
200 target files to a flat 20,000 chars (a median third of their lines) while
the swarm gate declined the same files as fitting the 21,846-token ingest
ceiling, and 117 of the 225 hunks that failed to place were aimed at lines the
prompt never showed. The snapshot is now sized by that ceiling, less what the
rest of the prompt carries.
"""
from __future__ import annotations

import asyncio

import pytest

from backend.core.ouroboros.governance import context_budget as cb
from backend.core.ouroboros.governance import diff_apply, providers
from backend.core.ouroboros.governance.op_context import OperationContext

_PINS = ("JARVIS_CODEGEN_MAX_FILE_CHARS", "JARVIS_CODEGEN_BG_MAX_FILE_CHARS",
         "JARVIS_CONTEXT_INGEST_CEILING_TOKENS")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in _PINS:
        monkeypatch.delenv(name, raising=False)
    cb.reset_cache()
    yield
    cb.reset_cache()


def _negotiated(window):
    async def negotiate(_endpoint):
        return window
    return asyncio.run(cb.prime_budget("http://engine", negotiate))


def _module(chars: int) -> str:
    """Python source of about *chars* characters, every line distinct."""
    lines, size, i = [], 0, 0
    while size < chars:
        line = f"def f_{i}(x):\n    return x + {i}\n"
        lines.append(line)
        size += len(line)
        i += 1
    return "".join(lines)


def _prompt(tmp_path, *files):
    for name, text in files:
        (tmp_path / name).write_text(text, encoding="utf-8")
    ctx = OperationContext.create(target_files=tuple(n for n, _t in files),
                                  description="change it", op_id="op-snapshot")
    return providers._build_codegen_prompt(ctx, repo_root=tmp_path)


def test_a_target_the_window_can_carry_is_shown_whole(tmp_path):
    text = _module(2 * providers._MAX_TARGET_FILE_CHARS)
    budget = _negotiated(32768)
    assert not cb.exceeds_ceiling(text)          # the swarm gate would decline it as fitting
    prompt = _prompt(tmp_path, ("m.py", text))
    shown = diff_apply.source_from_prompt(prompt, "m.py")
    assert shown is not None and shown.complete and shown.text == text
    assert cb.estimate_tokens(prompt) <= budget.ingest_ceiling_tokens


def test_an_unmeasured_window_keeps_the_legacy_cap(tmp_path):
    text = _module(2 * providers._MAX_TARGET_FILE_CHARS)
    prompt = _prompt(tmp_path, ("m.py", text))
    shown = diff_apply.source_from_prompt(prompt, "m.py")
    assert shown is not None and not shown.complete
    assert providers._render_with_truncation(
        text, providers._MAX_TARGET_FILE_CHARS, providers._TARGET_FILE_HEAD_CHARS,
        providers._TARGET_FILE_TAIL_CHARS, numbered=True) in prompt


def test_a_floor_budget_is_not_a_measurement(tmp_path):
    """A negotiation that found nothing primes a floor; sizing by it would
    cut a file the served window carries."""
    text = _module(2 * providers._MAX_TARGET_FILE_CHARS)
    assert not _negotiated(None).negotiated
    prompt = _prompt(tmp_path, ("m.py", text))
    assert providers._render_with_truncation(
        text, providers._MAX_TARGET_FILE_CHARS, providers._TARGET_FILE_HEAD_CHARS,
        providers._TARGET_FILE_TAIL_CHARS, numbered=True) in prompt


def test_an_operator_pinned_cap_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_CODEGEN_MAX_FILE_CHARS", str(providers._MAX_TARGET_FILE_CHARS))
    _negotiated(32768)
    shown = diff_apply.source_from_prompt(
        _prompt(tmp_path, ("m.py", _module(2 * providers._MAX_TARGET_FILE_CHARS))), "m.py")
    assert shown is not None and not shown.complete


def test_a_target_larger_than_the_window_is_cut_to_fit_it(tmp_path):
    budget = _negotiated(32768)
    text = _module(4 * budget.ingest_ceiling_tokens * cb.chars_per_token())
    prompt = _prompt(tmp_path, ("m.py", text))
    shown = diff_apply.source_from_prompt(prompt, "m.py")
    assert shown is not None and not shown.complete
    assert cb.estimate_tokens(prompt) <= budget.ingest_ceiling_tokens
    # Both ends of the file, at their real line numbers.
    file_lines = text.splitlines()
    assert shown.lines[1] == file_lines[0]
    assert shown.lines[len(file_lines)] == file_lines[-1]


def test_the_window_is_shared_smallest_files_whole_first():
    small, large = _module(1_000), _module(50_000)
    allowance = 20_000
    small_out, large_out = providers._render_target_snapshots([small, large], allowance, bg_route=False)
    assert small_out == providers._render_with_truncation(small, len(small) + 1, numbered=True)
    assert "\n[TRUNCATED: " in large_out
    marker = large_out[large_out.index("\n[TRUNCATED: "):].split("]\n", 1)[0]
    assert len(small_out) + len(large_out) - len(marker) <= allowance


def test_without_an_allowance_every_file_renders_as_before():
    text = _module(3 * providers._MAX_TARGET_FILE_CHARS)
    assert providers._render_target_snapshots([text], None, bg_route=True) == [
        providers._render_with_truncation(
            text, providers._BG_MAX_TARGET_FILE_CHARS, providers._BG_TARGET_FILE_HEAD_CHARS,
            providers._BG_TARGET_FILE_TAIL_CHARS, numbered=True)]


def test_one_negotiation_serves_the_swarm_gate_and_the_prompt(monkeypatch):
    """The lane primes through the shared function; the generator's method
    is the same negotiation."""
    from backend.core.ouroboros.governance import candidate_generator as cg

    async def model_bytes(_endpoint, **_kw):
        return 18 * 1024 ** 3
    monkeypatch.setattr(cg, "_resolve_served_model_bytes", model_bytes)
    monkeypatch.setattr(cg, "_awakened_vram_bytes", lambda: 32 * 1024 ** 3)
    monkeypatch.setattr(cg, "local_lane_endpoint", lambda: "http://engine")

    async def served(_endpoint, **_kw):
        return "m:30b"
    monkeypatch.setattr(cg, "_resolve_served_model", served)

    class _Stub:
        pass

    direct = asyncio.run(cg.negotiate_num_ctx("http://engine"))
    via_method = asyncio.run(cg.CandidateGenerator._negotiate_num_ctx(_Stub(), "http://engine"))
    budget = asyncio.run(cg.prime_local_lane_budget())
    assert direct and direct == via_method == budget.window_tokens
    assert budget.negotiated and budget.served_model == "m:30b"
    assert cb.measured_ingest_ceiling_tokens() == budget.ingest_ceiling_tokens
