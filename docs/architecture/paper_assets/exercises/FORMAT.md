# Authoring exercises (STRICT — the splicer, verifier and grader enforce this)

One folder per Part, named by its unit key: `part-i` … `part-xv`. Exercise numbers use the Part's
arabic number: Part VII → Exercise 7.1, 7.2, …; ids `ex-7-1`; files `ex_7_1_<slug>.py`.
`part-vii/exercises.html` and `part-vii/*7_1*` are the worked example — match them.

## What a Part's set contains

- **6 to 8 exercises.** At least 3 coding and at least 3 logic.
- **Levels**, graduate-leaning: ★ introductory, ★★ upper-level undergraduate, ★★★ graduate.
  At least half the set is ★★★; at most one ★.
- **Kinds.** Coding: reimplement a real mechanism the Part describes, usually as a data-structures
  or algorithms problem (heap, DAG and topological order, hash chain, LRU, ring buffer, state
  machine, interval or token bucket, compare-and-swap, append-only ledger, retry and backoff,
  rate limiter, consistent ordering). Logic, mixing across the set: proof of an invariant or
  property, counterexample (an input or interleaving that breaks a claim), decision or truth table
  (which rule fires, which tier results), complexity or time bound (worst case, budget arithmetic,
  queue growth), and design trade-off with a defended answer.
- **Grounded.** Every exercise is about the real code at the commit named in the intro
  (`file.py:LINE` citations, checked). Where the Part concerns J-Prime (`jarvis-prime/…`) or Reactor
  (`reactor-core/…`), include at least one exercise on that code. Never invent behaviour; a
  simplification is fine if the statement says what was left out.
- **Not a repeat** of the Part's existing quick checks, quizzes or problems.

## `exercises.html`

```html
<!-- EXERCISES part-vii -->
<div class="exercises" id="ex-part-vii">
<h4 class="ex-head">Exercises: PART VII — <exact Part title></h4>
<p class="ex-intro">(copy part-vii's intro, with this Part's commit)</p>
<div class="exercise" id="ex-7-1" data-kind="coding" data-level="2">
<p class="ex-title"><strong>Exercise 7.1</strong> · Coding · ★★ · Short title</p>
<p>Statement…</p>
<p class="ex-files">Starter <code data-role="starter" data-file="ex_7_1_slug.py">part-vii/ex_7_1_slug.py</code>, tests <code data-role="test" data-file="test_ex_7_1_slug.py">part-vii/test_ex_7_1_slug.py</code>, solution <code data-role="solution" data-file="solutions/ex_7_1_slug.py">part-vii/solutions/ex_7_1_slug.py</code>. Run <code>pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_1</code>.</p>
<details class="ex-hint"><summary>Hint</summary><p>…</p></details>
<details class="ex-sol"><summary>Solution</summary><p>…</p></details>
</div><!-- /exercise -->
<div class="exercise" id="ex-7-2" data-kind="logic" data-level="3">
<p class="ex-title"><strong>Exercise 7.2</strong> · Proof · ★★★ · Short title</p>
…statement, hint, solution; no ex-files line…
</div><!-- /exercise -->
</div>
<!-- END -->
```

Hard rules: no blank lines anywhere between the two marker comments; no dollar sign (write "US
dollars"); escape `&`, `<`, `>` in text; each exercise ends with exactly `</div><!-- /exercise -->`
on its own line; `data-kind` is `coding` or `logic`; `data-level` is 1, 2 or 3 and matches the stars;
the kind word in the title is one of Coding, Proof, Counterexample, Decision table, Bound,
Complexity, Design; every exercise has a hint and a solution. Logic solutions are complete: a proof
proves, a table is given in full (as an HTML `<table>` inside the solution), a bound is derived.
Never write the literal splice markers (`<!-- exercises:begin -->` etc.) anywhere.

## Coding files

- **Starter** `ex_<p>_<n>_<slug>.py`: module docstring naming the exercise, the section it comes from
  and the run command; every given constant copied from the real code; each function or method to
  write has its signature, a precise docstring (inputs, outputs, edge cases, complexity required)
  and the body `raise NotImplementedError`. Standard library only.
- `from __future__ import annotations` and dataclasses work in starters and solutions.
- **Solution** `solutions/ex_<p>_<n>_<slug>.py`: the same API, implemented. Standard library only.
  Clear, idiomatic, commented where the reasoning is not obvious.
- **Tests** `test_ex_<p>_<n>_<slug>.py`: `from _exlib import load` then `m = load("ex_<p>_<n>_<slug>")`.
  At least 6 tests: worked examples from the paper where there are any, every edge case the
  docstring names, and at least one property or randomized test against a simple model (seeded
  `random.Random`). Tests must fail against the starter and pass against the solution.
- **Oracle** (strongly encouraged): one or more `@pytest.mark.oracle` tests that import the real
  module with `pytest.importorskip(...)` and check that the exercise agrees with it — constants,
  enums, or the real function on the same inputs (with stubs, never touching real state, network or
  models). Oracle tests must pass against the solution when the real code is importable.

## Checks before you finish

    OV_EX_REPO=<jarvis checkout> python3 <exercises root>/grade.py <part>

must print `exercises ok`. Then confirm every `file.py:LINE` you cite against the named commit.
