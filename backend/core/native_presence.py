"""
native_presence - a native part that is not built is said at boot, with what its absence costs.

WHY
---
Each of JARVIS's compiled parts (``backend.core.native_build``: the audio
daemon, the HUD, the screen capture extension, the audio DSP extension) has
something that stands in for it: Python does the DSP arithmetic, the Python
audio path keeps the microphone, the web app is the face, a look is a
``screencapture`` subprocess. Which one ran was said by the part's own loader
when it was first needed, at info (``[DSP] jarvis_dsp_core not in use (not
built): Python does the arithmetic``). Nothing at boot said a part was
missing, or what the stand-in costs: for the DSP, 37 ms of pure Python on the
event loop each time an utterance's audio is converted. The rule
(reports/2026-12-03-memory-sovereign-design.md, RC3): "A missing native
component must fail loudly at boot and say what is slower, never fall back
silently."

WHAT
----
* :func:`declared` -- the build manifest's parts (``native_build.ARTIFACTS``,
  the one list), each with what stands in for it (:data:`WITHOUT`: the words
  of the module that declares the stand-in, which each entry names).
* :func:`missing` -- the parts whose product is not on disk, each as one
  sentence: what is missing, why the manifest says it is not here, and what
  is slower or off without it. A read of the manifest and the disk: nothing
  is imported, loaded or built. An extension is never imported to learn
  whether it imports (some native libraries cannot share the kernel's
  process: ``backend.core.native_conflicts``), so a product that is there
  and then refuses to load is said by its own loader, not here.
* :func:`said_at_boot` -- the kernel's boot hook: one warning with every
  missing part's sentence, and one entry where the kernel collects its boot
  problems. Silent when every part is there. The boot goes on either way,
  and no stand-in is changed. A part that cannot be looked for (its product
  or the manifest unreadable) is never taken for present: the look raises,
  and the kernel's boot step says so.

Why a part is not here is the manifest's reason, given as it is
(``native_build.can_build``). A system native parts are not built on at all
(``native_build.built_on_this_system``: today every system but the Mac) is
not missing them: nothing is said there at boot, the startup health report
is not marked, and each part's loader still says its stand-in when it is
first needed, as before.

Python 3.9+. Stdlib only at import.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Optional, Sequence, Tuple

#: What stands in for each part of the build manifest: the words of the
#: module that declares the stand-in, named in each entry.
WITHOUT: Dict[str, str] = {
    "jarvis-audiod": "the Python audio path keeps the microphone, and where the kernel can build the daemon the "
                     "voice waits for that first build (backend/audio/mac_audio_daemon.py)",
    "jarvis-sightd": "JARVIS cannot see the screen: it owns the screen stream (backend/vision/sight_daemon.py), and "
                     "nothing stands in for it",
    "jarvis-hud": "the web app is shown instead where the HUD is the chosen face and cannot be built "
                  "(backend/core/ui_face.py)",
    "fast-capture-stream": "JARVIS cannot see the screen: the pictures the sight daemon writes are read with it "
                           "(backend/vision/shm_frame_reader.py), and nothing stands in for it",
    "jarvis-dsp-core": "an utterance's samples are levelled and converted to 16-bit PCM in pure-Python loops on the "
                       "event loop, for the raw tap, the processed tap and each barge-in onset (measured: 37 ms "
                       "each for a 5 s utterance, 0.4 ms with it; backend/audio/mac_voice_loop.py), and the "
                       "playback ring takes a lock between its writer and the output callback "
                       "(backend/audio/playback_ring_buffer.py)",
}
#: A part the manifest names and :data:`WITHOUT` does not.
_UNDECLARED = "what stands in for it is not written down (backend/core/native_presence.py, WITHOUT)"
#: Why a part the kernel can build here is not here yet.
_BUILDS_IT = "the kernel builds it when its owner starts"


def _always() -> bool:
    return True


@dataclass(frozen=True)
class Part:
    """One native part, as the check asks about it."""
    name: str                           # the manifest's name ("jarvis-dsp-core")
    title: str                          # as a person reads it ("the audio DSP extension")
    there: Callable[[], bool]           # its product is on disk (a read: nothing is imported)
    unbuildable: Callable[[], str]      # why the kernel cannot build it here ('' when it can)
    without: str                        # what stands in for it, and where that is declared
    here: Callable[[], bool] = _always  # this system is one the part is built on at all


@dataclass(frozen=True)
class Missing:
    """A part that is not there."""
    part: Part
    why: str                            # the manifest's reason: what would change it

    @property
    def sentence(self) -> str:
        """What is missing, why, and what is slower or off because of it."""
        text = f"{self.part.title} ({self.part.name}) is not built ({self.why}); without it, {self.part.without}."
        return text[:1].upper() + text[1:]


def without(name: str) -> str:
    """What stands in for the manifest's part *name*."""
    return WITHOUT.get(name, _UNDECLARED)


def _of_manifest(native_build: Any, artifact: Any) -> Part:
    """*artifact* as a part: there when its product is, and not built here
    for the manifest's own reason (its paths given from the repository)."""
    root = str(native_build.repo_root())

    def unbuildable() -> str:
        return native_build.can_build(artifact).replace(root + os.sep, "").replace(root, ".")

    return Part(artifact.name, artifact.title, lambda: artifact.product() is not None, unbuildable,
                without(artifact.name), native_build.built_on_this_system)


def declared() -> Tuple[Part, ...]:
    """The build manifest's parts (``native_build.ARTIFACTS``), in its order."""
    from backend.core import native_build

    return tuple(_of_manifest(native_build, make()) for make in native_build.ARTIFACTS.values())


def missing(parts: Optional[Iterable[Part]] = None) -> Tuple[Missing, ...]:
    """Every part that is not there (of *parts*; unset: the manifest's), in
    the order declared. A part this system is not one it is built on is not
    missing, and is not looked for. Reads the manifest and the disk, so it is
    called off the event loop (:func:`said_at_boot` does); imports no
    extension."""
    return tuple(Missing(part, part.unbuildable() or _BUILDS_IT)
                 for part in (declared() if parts is None else parts) if part.here() and not part.there())


def headline(found: Sequence[Missing]) -> str:
    """How many parts are missing and which, for a list of boot problems."""
    one = len(found) == 1
    return (f"{len(found)} native part{'' if one else 's'} {'is' if one else 'are'} not built: "
            + ", ".join(m.part.name for m in found))


def statement(found: Sequence[Missing]) -> str:
    """Every missing part's sentence, as one line for the log."""
    return "[NativeParts] " + " ".join(m.sentence for m in found)


async def said_at_boot(warn: Callable[[str], Any], collect: Callable[[str, str], Any],
                       parts: Optional[Iterable[Part]] = None) -> Tuple[Missing, ...]:
    """The kernel's boot hook: every missing part, said once. *warn* is given
    one line holding each part's sentence; *collect* (where the kernel gathers
    its boot problems) a headline and the manifest's reasons. Neither is
    called when every part is there. The parts are looked for off the loop."""
    from backend.core.async_offload import call_off_loop

    found = await call_off_loop(missing, parts)
    if found:
        warn(statement(found))
        collect(headline(found), "; ".join(dict.fromkeys(m.why for m in found)))
    return found


__all__ = ["Missing", "Part", "WITHOUT", "declared", "headline", "missing", "said_at_boot", "statement", "without"]
