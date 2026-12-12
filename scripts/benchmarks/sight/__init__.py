"""The sight benchmark: what JARVIS's sight costs and how fast it is, level by level.

    python -m scripts.benchmarks.sight level0 --condition quiet|working [--scene NAME ...]
    python -m scripts.benchmarks.sight level1 | level2 | level3 | end-to-end --condition ...
    python -m scripts.benchmarks.sight summary RUN.jsonl

Level 0 capture, 1 notice, 2 read, 3 understand (a model is asked: paid, capped), and
``end-to-end``: all of them at once on a changing test window. A paid run started from a
worktree names the checkout's env file with ``JARVIS_ENV_FILE`` (read by
``env_bootstrap``, never sourced).

The spec is ``reports/2026-12-11-sight-benchmark-spec.md``. Every setting is
the policy's ``sight_bench`` section; rows are ``sight_bench.v1``
(:mod:`rows`), one file per run, 0600, under ``<data>/bench/sight``.

What a run may look at
----------------------
Its own test window (:mod:`testwindow`), drawn from a script (:mod:`scenes`),
so the ground truth is exact and nothing of the operator's screen is in a
frame. The whole display only for the levels the policy names
(``full_display.levels``: never level 3 or end-to-end, whose pictures leave the machine)
and only when the operator passes ``--allow-full-display``.

What a run never does
---------------------
Move, hide or use the cursor. Run beside a comparison engine or a live
JARVIS (:mod:`guards`: refused, naming which). Spend past its caps
(:mod:`budget`: the shared spend ledger's own transaction).
"""
