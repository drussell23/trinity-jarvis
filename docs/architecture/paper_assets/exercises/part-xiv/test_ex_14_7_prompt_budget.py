"""Tests for Exercise 14.7. Run: pytest docs/architecture/paper_assets/exercises/part-xiv -k ex_14_7"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_14_7_prompt_budget")

TOOL_LOOP = (
    "You are O+V.\n"
    "## Human Instructions\nkeep it small\n"
    "## Task\nadd a test for parse()\n"
    "## Recent Episodes\nop-1 failed op-2 landed op-3 failed op-4 landed\n"
    "## Target: backend/x.py [SHA-256: ab12]\nline one\n"
    "## Strategic Direction\nprinciple one principle two principle three\n"
    "### not a section\nstill strategic\n"
    "## Output Schema — 2b.1-diff\n{\"diff\": \"...\"}\n"
)


def test_norm_reproduces_the_real_cut_including_its_hyphen_rule():
    assert m.norm("Target: backend/x.py [SHA-256: ab]") == "target"
    assert m.norm("  Output Schema — 2b.1 ") == "output schema"
    assert m.norm("Task (op 12)") == "task"
    assert m.norm("NEGATIVE CONSTRAINTS") == "negative constraints"
    assert m.norm("Function-level analysis: backend/x.py") == "function"
    assert m.is_protected("Fault Localization") and not m.is_protected("Recent Episodes")
    # The defect: two allowlisted names can never match, because the hyphen cuts them first.
    assert not m.is_protected("Function-level analysis")
    assert not m.is_protected("Auto-Generated Code Documentation (repair context)")


def test_split_sections_preamble_and_h3():
    pre, secs = m.split_sections(TOOL_LOOP)
    assert pre == "You are O+V.\n"
    assert [h for h, _ in secs] == ["Human Instructions", "Task", "Recent Episodes",
                                   "Target: backend/x.py [SHA-256: ab12]", "Strategic Direction",
                                   "Output Schema — 2b.1-diff"]
    assert "### not a section" in secs[4][1]
    assert pre + "".join(b for _, b in secs) == TOOL_LOOP
    assert m.split_sections("## A\nx\n\n## B\n") == ("", [("A", "## A\nx\n\n"), ("B", "## B\n")])
    assert m.split_sections("no headings at all") == ("no headings at all", [])


def test_fits_unchanged():
    text, rep = m.fit_prompt(TOOL_LOOP, 1000, m.words)
    assert text == TOOL_LOOP and rep.after == rep.before == m.words(TOOL_LOOP)
    assert rep.kept[0] == "## Human Instructions" and rep.dropped == [] and not rep.refused


def test_trims_ambient_in_order_never_cuts_a_section():
    core = m.words("You are O+V.\n") + sum(
        m.words(b) for h, b in m.split_sections(TOOL_LOOP)[1] if m.is_protected(h))
    episodes = m.words("## Recent Episodes\nop-1 failed op-2 landed op-3 failed op-4 landed\n")
    text, rep = m.fit_prompt(TOOL_LOOP, core + episodes, m.words)
    assert "## Recent Episodes" in text and "## Strategic Direction" not in text
    assert rep.dropped == ["## Strategic Direction"] and rep.after == core + episodes
    assert text.startswith("You are O+V.\n## Human Instructions")
    for _, body in m.split_sections(text)[1]:
        assert body in TOOL_LOOP                          # every kept section is whole


def test_refused_when_the_core_alone_does_not_fit():
    text, rep = m.fit_prompt(TOOL_LOOP, 5, m.words)
    assert rep.refused and text == TOOL_LOOP
    assert rep.dropped == ["## Recent Episodes", "## Strategic Direction"]
    assert rep.after > 5 and "## Task" in rep.kept


def test_task_group_key_ignores_ambient_memory():
    a = TOOL_LOOP
    b = TOOL_LOOP.replace("op-4 landed", "op-4 landed op-5 failed")       # memory advanced
    c = TOOL_LOOP.replace("line one", "line two")                         # different file content
    assert m.task_group_key(a) == m.task_group_key(b) != m.task_group_key(c)
    assert m.task_group_key(a, grouping=False) != m.task_group_key(b, grouping=False)
    assert m.task_group_key("  just prose\n") == "just prose"
    assert "You are O+V" not in m.task_group_key(a)


def test_norm_fixed_protects_every_allowlisted_heading():
    for h in m.PROTECTED_HEADINGS:
        for variant in (h, h + ": backend/x.py", h + " (repair context)", h + " — note"):
            assert m.norm_fixed(variant) == h.lower(), variant
    assert m.norm_fixed("Target: backend/x.py [SHA-256: ab]") == "target"
    assert m.norm_fixed("Recent Changes - last 3") == "recent changes"
    assert m.norm_fixed("Strategic Direction") == "strategic direction"


def test_raising_the_budget_can_drop_a_kept_section():
    text, small, large = m.non_monotone_example()
    assert small < large < m.words(text)
    _, r1 = m.fit_prompt(text, small, m.words)
    _, r2 = m.fit_prompt(text, large, m.words)
    assert not r1.refused and not r2.refused and r1.dropped and r2.dropped
    assert set(r1.kept) - set(r2.kept)


def _random_prompt(rng):
    names = ["Task", "Target: a.py", "Recent Episodes", "Manifesto", "Output Schema",
             "Structural Index", "Posture", "File: b.py", "Momentum", "Fault Localization"]
    out = "preamble words here\n" if rng.random() < 0.5 else ""
    for _ in range(rng.randint(1, 8)):
        out += f"## {rng.choice(names)}\n" + " ".join("w" for _ in range(rng.randint(0, 9))) + "\n"
    return out


def test_fit_properties_on_random_prompts():
    rng = random.Random(14)
    for _ in range(300):
        text = _random_prompt(rng)
        budget = rng.randint(0, 60)
        out, rep = m.fit_prompt(text, budget, m.words)
        if rep.refused:
            assert out == text
            continue
        assert rep.after <= budget or out == text and rep.before <= budget
        pre, secs = m.split_sections(out)
        kept_bodies = [b for _, b in secs]
        orig = [b for _, b in m.split_sections(text)[1]]
        it = iter(orig)
        assert all(any(b == o for o in it) for b in kept_bodies)              # an order-preserving subsequence
        assert all(b in kept_bodies for h, b in m.split_sections(text)[1] if m.is_protected(h))


@pytest.mark.oracle
def test_agrees_with_reactor_prompt_budget_and_group_key():
    from _reactor import training
    pb = training("prompt_budget")
    gp = training("grpo_pipeline")
    assert m.PROTECTED_HEADINGS == pb.PROTECTED_HEADINGS
    rng = random.Random(41)
    heads = list(m.PROTECTED_HEADINGS) + ["Function-level analysis: x.py", "Auto-Generated Code Documentation (r)",
                                          "Output Schema — 2b.1", "Recent Episodes", "Task(op)", "a-b"]
    for h in heads:
        assert m.norm(h) == pb._norm(h) and m.is_protected(h) == pb.is_protected(h)
    for _ in range(300):
        text = _random_prompt(rng)
        assert m.split_sections(text) == pb.split_sections(text)
        budget = rng.randint(0, 60)
        out, rep = m.fit_prompt(text, budget, m.words)
        rout, rrep = pb.fit_prompt(text, budget, m.words)
        assert out == rout
        assert (rep.before, rep.after, rep.kept, rep.dropped, rep.refused) == (
            rrep.before, rrep.after, rrep.kept, rrep.dropped, rrep.refused)
        assert m.task_group_key(text) == gp.task_group_key(text)
    text, small, large = m.non_monotone_example()
    k1 = pb.fit_prompt(text, small, m.words)[1].kept
    k2 = pb.fit_prompt(text, large, m.words)[1].kept
    assert set(k1) - set(k2)
