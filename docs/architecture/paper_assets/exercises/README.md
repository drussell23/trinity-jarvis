# Exercises for the O+V research paper

Each Part of `docs/architecture/OV_RESEARCH_PAPER_2026-04-16.md` ends with coding and logic exercises
(see the paper's Appendix F, "Exercises", and Appendix I for solutions). This folder holds the
runnable half.

    part-vii/
      exercises.html                      # the exercises as spliced into the paper
      ex_7_1_priority_queue.py            # starter: the file you edit
      test_ex_7_1_priority_queue.py       # its tests
      solutions/ex_7_1_priority_queue.py  # the reference solution

Work an exercise:

    pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_1

Check your work against the reference instead (what the grader does):

    OV_EX_SOLUTIONS=1 pytest docs/architecture/paper_assets/exercises/part-vii

Before publishing an edition, prove every solution passes and every untouched starter fails:

    python3 docs/architecture/paper_assets/exercises/grade.py

The folder has its own `pytest.ini`, so the repository's test settings do not apply. Starters and
solutions use only the standard library. Tests marked `oracle` compare a solution with the real code
in jarvis, J-Prime or Reactor and skip where that code cannot be imported.

Authoring rules are in `FORMAT.md`.
