"""
sovereign_observer -- JARVIS's memory recorder, in a process of its own.

The kernel starts it before its heavy imports (``launch.start``), so the
first sample shows the body before anything large has loaded, and it outlives
a kernel that crashes long enough to record what that left behind. It never
runs inside the kernel: a 5 s stall there would stop the recording at the
moment it matters, and a crash would end it.

The observer process imports only the standard library (it runs as
``python -I -S``), so it costs a few MB, and it never starts a child: every
reading is one call into the operating system (``darwin`` on macOS). An OS
with no backend yet records nothing and says so; JARVIS boots either way.

Its records are ``sovereign_sample.v1`` (``settings.SCHEMA``), the format the
Phase B native governor will write too (``memory_sovereign.observer.backend``).

Nothing is imported here: the observer loads this folder by path, and the
kernel imports only ``launch``.
"""
