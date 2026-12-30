"""body -- one measured run of a live JARVIS: memory, freezes, voice and sight, from one session.

``python -m scripts.benchmarks.body``:

* ``preflight``: is this Mac clean enough to measure on? Changes nothing.
* ``start``: the preflight, then JARVIS itself, in this terminal, with the finer instruments armed.
* ``guide``: in a second terminal: what to say and when; marks the phases.
* ``report``: one table per question, beside the baseline run.

Nothing is measured twice: memory is the observer's capture (``sovereign_observer``), a turn's stages are
``turn_trace``'s, collections are ``gc_timing``'s. What the run adds is every loop stall with its line
(``loop_timeline``), every import with its weight (``import_ledger``) and the phases. The policy's
``measured_run`` holds every number.
"""
