"""phase0 -- what Tier 1 sight is built on, measured before any of it is built.

The Tier 1 spec (reports/2026-12-27-sight-tier1-spec.md) names what must be
known first. Each is one probe here (``python -m scripts.benchmarks.sight
phase0 <probe> --condition quiet``), and every number a probe uses is the
policy's (``sight_bench.phase0``):

``coords``   one rectangle followed through every space a frame passes: the
             window's points (Accessibility), the delivered buffer's pixels
             (the capture source's dirty rects), the ring's pixels, a crop,
             and the recogniser's bottom-left unit boxes -- at each ring scale.
             The two suspected scale defects come out as exact numbers.
``layouts``  what three ways of holding the screen cost (CPU still, CPU at
             video rate, footprint): a ring at points, a ring at the display's
             pixels, and a ring at points beside ONE live surface at the
             display's pixels that crops are cut from.
``ocr``      word and character error rate, latency (p50/p95/p99) and which
             compute device the recogniser used, over text set as each
             allowed app sets it, light and dark.
``ax``       how long Accessibility takes to say a focus changed and to say
             whether the focused field is a secret one, per allowed app.
``browser``  what Accessibility says about a browser's page, and how fast,
             WITHOUT a pixel: no capture is started and nothing a page says
             (its address, its title) is written.
``desktop``  what capturing the whole desktop costs beside today's allow-list
             filter, and how much oftener and more of it changes. The one
             probe that looks past the test window: ``--allow-full-display``.
``observers`` what hearing every app on screen costs, up to a pool of so many,
             and how late the news is.
``memory``   Apple Vision's own memory, a video encoder's buffers for a small
             filmstrip, and which process the shared pictures are charged to.
``overlays`` which process owns a notification banner, a password prompt and an
             autofill popover, from the window list, WITHOUT a pixel or a
             title. The operator brings each up, or skips it.

Nothing here is production code and nothing here runs beside a live JARVIS
or another benchmark (``guards``). ``AXManualAccessibility`` is never set.
"""
