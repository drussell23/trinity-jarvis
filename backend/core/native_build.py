"""native_build - the kernel builds its own native parts when their sources changed.

``python unified_supervisor.py`` owns two processes that are compiled, not
interpreted: the Mac audio daemon (``jarvis-audiod``, a Swift package) and
the HUD, JARVIS's face (an Xcode app). Until now the kernel refused to build
either -- "not built" was a reason that named a command for a person to run
(``swift build -c release`` in JARVIS-Apple/JARVISKit;
``scripts/hud/build_hud.sh``), and a change to the Swift sources did nothing
until someone remembered to. The refusal had a reason: a boot that waits on
a compiler can hang on one.

So the build is the kernel's, and the boot still never waits on it:

* **whether** -- an artifact is built when its product is missing or its
  sources are not the ones it was built from. "The same sources" is a
  fingerprint of their CONTENT (sha256 over every source file, in order),
  kept beside the product when a build succeeds -- not a comparison of
  modification times, which a checkout, a stash or a merge rewrites without
  changing a byte (and which says nothing when a file is deleted).
  ``JARVIS_NATIVE_BUILD`` (off | auto | on; unset: auto; a typo: off, logged)
  turns it off: then nothing is built and the owner reports what is missing,
  as before.
* **where** -- off the boot path. Each owner (``mac_audio_daemon``,
  ``ui/hud_face``) awaits its artifact inside its own background task,
  before it starts its process; the rest of the boot goes on.
* **yielding** -- a compiler is the heaviest thing this machine runs, and the
  boot runs beside it. The first live boot with this module (2026-11-14,
  16 GB, 8 cores) compiled the daemon and the HUD at the same time, each
  with a job per core and ``nice`` (which macOS barely honours): CPU 99.7%,
  memory "critical", event-loop stalls up to 6.4 s, and the kernel's own
  pressure monitors reacting to the compilers as if JARVIS were overloaded.
  So: ONE compiler at a time (across artifacts, and across processes);
  as many parallel jobs as the cores and the free memory allow, measured
  when the build starts (:func:`build_jobs`); and on macOS the background
  scheduling policy (``taskpolicy -b``: low CPU and I/O priority, the
  efficiency cores on Apple silicon), ``nice`` elsewhere
  (``JARVIS_NATIVE_BUILD_PRIORITY``).
* **once** -- one build of an artifact at a time: callers in this process
  share one flight, and a lock in the runtime lock directory keeps a second
  kernel (or :func:`main`, the same build by hand) from compiling the same
  tree at the same moment.
* **bounded** -- ``JARVIS_NATIVE_BUILD_TIMEOUT_S``; a build that exceeds it,
  or whose owner is cancelled (the kernel stopping), has its whole process
  group ended -- and so does one whose owner is gone without stopping
  (SIGKILL, ``os._exit``): the build runs tethered to it
  (``backend.core.tethered_run``) and ends its own group.
* **reused** -- a product is a function of its sources, its build command
  and the toolchain that ran it: built once, it is kept in a content-
  addressed cache (``<cache_dir>/native-products``, :func:`cache_key`), and a
  tree whose sources fingerprint the same -- another worktree, a checkout
  switched back -- has it restored instead of compiled (2026-11-19: every
  fresh worktree spent ~10 minutes compiling a daemon identical to one already
  built). Every file is checked against its recorded sha256 when restored.
  Each entry records the parts its key was made of (:func:`key_parts`), so a
  machine that finds no entry for its own key can say which part differs.
* **prebuilt only, where asked** -- ``JARVIS_CI_FORBID_NATIVE_REBUILD`` names
  the products a machine only restores (comma-separated; ``1``: every one): a
  CI test machine, handed the products its run built once. Such a product
  that cannot be restored is never compiled; the builder answers at once with
  :class:`MissingPrebuiltArtifactError`, naming the key parts that differ
  from what the cache holds, instead of spending the file's whole timeout
  in a compiler (2026-12-12: the first file of every macOS CI shard did).
* **honest** -- a failed build is said (with the log to read) and never
  replaces what was there: a product built from older sources still runs,
  and its owner says it is stale. Without a toolchain (no ``swift``, no
  Xcode) nothing can be built, and that is the reason given.

The compiler's output goes to ``<log_dir>/build-<name>.log``. The terminal
shows one line when a build starts and one when it ends
(``backend/core/console_view``).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from backend.core.module_identity import unify as _unify_module_identity
from backend.core.owned_process import MODE_OFF, float_env, mode_from_env
from backend.core.system_telemetry import cpu_percent as machine_cpu_percent

_unify_module_identity(__name__)

logger = logging.getLogger("JARVIS.NativeBuild")

MODE_ENV = "JARVIS_NATIVE_BUILD"
#: One compiler at a time on this machine, whichever process asks.
COMPILER_LOCK = "native-build-compiler"
#: Directory names that hold build products, never sources.
_PRODUCT_DIRS = frozenset({".build", "DerivedData", "build", ".swiftpm", "xcuserdata"})


def build_mode() -> str:
    """``JARVIS_NATIVE_BUILD``: off | on | auto (unset: auto; a typo: off)."""
    return mode_from_env(MODE_ENV, log=logger)


def timeout_s() -> float:
    """The longest one build may run (``JARVIS_NATIVE_BUILD_TIMEOUT_S``)."""
    return float_env("JARVIS_NATIVE_BUILD_TIMEOUT_S", 1800.0, 1.0, log=logger)


def lock_wait_s() -> float:
    """How long to wait for another process's build of the same artifact
    (``JARVIS_NATIVE_BUILD_LOCK_WAIT_S``; unset: the build timeout)."""
    return float_env("JARVIS_NATIVE_BUILD_LOCK_WAIT_S", timeout_s(), 0.1, log=logger)


def niceness() -> int:
    """How far below the kernel's priority the compiler runs where it is
    ``nice``d (``JARVIS_NATIVE_BUILD_NICE``, 0-19)."""
    return int(min(19.0, float_env("JARVIS_NATIVE_BUILD_NICE", 10.0, 0.0, log=logger)))


PRIORITY_ENV = "JARVIS_NATIVE_BUILD_PRIORITY"
_PRIORITIES = ("background", "nice", "normal")


def priority() -> str:
    """``JARVIS_NATIVE_BUILD_PRIORITY``: background (unset; macOS's
    background policy where ``taskpolicy`` exists, else nice), nice, or
    normal. Another value is the default, logged."""
    raw = (os.environ.get(PRIORITY_ENV) or "").strip().lower()
    if raw and raw not in _PRIORITIES:
        logger.warning("[NativeBuild] %s=%r is not one of %s; using background", PRIORITY_ENV, raw,
                       "|".join(_PRIORITIES))
    return raw if raw in _PRIORITIES else "background"


def priority_prefix() -> List[str]:
    """What the build command runs under, for :func:`priority`."""
    chosen = priority()
    if chosen == "background" and shutil.which("taskpolicy"):
        return ["taskpolicy", "-b"]
    if chosen in ("background", "nice") and niceness() and shutil.which("nice"):
        return ["nice", "-n", str(niceness())]
    return []


def build_jobs() -> int:
    """How many compile jobs one build may run in parallel, measured now:
    ``JARVIS_NATIVE_BUILD_JOBS`` when set; else the cores not already busy,
    no more than the free memory holds at ``JARVIS_NATIVE_BUILD_JOB_MEMORY_GB``
    a job, and at least one."""
    explicit = (os.environ.get("JARVIS_NATIVE_BUILD_JOBS") or "").strip()
    if explicit:
        try:
            return max(1, int(explicit))
        except ValueError:
            logger.warning("[NativeBuild] JARVIS_NATIVE_BUILD_JOBS=%r is not a number; measuring", explicit)
    cores = os.cpu_count() or 1
    try:
        import psutil
        busy = machine_cpu_percent() / 100.0
        free_cores = max(1, int(cores * (1.0 - busy)))
        per_job = float_env("JARVIS_NATIVE_BUILD_JOB_MEMORY_GB", 1.0, 0.1, log=logger) * (1024 ** 3)
        by_memory = max(1, int(psutil.virtual_memory().available // per_job))
    except Exception:  # noqa: BLE001 -- unmeasured: half the cores, the conservative share
        return max(1, cores // 2)
    return max(1, min(free_cores, by_memory))


@dataclass(frozen=True)
class Artifact:
    """One compiled thing the kernel owns.

    * ``product`` answers where the built executable is (None: not there);
    * ``sources`` are the files and directories it is built from (every file
      under a directory with one of ``suffixes``, product directories
      skipped);
    * ``command`` is the build, run in ``cwd``; ``tools`` are the programs it
      needs on PATH, ``modules`` the Python packages it imports from the
      interpreter running JARVIS (the one it builds for).
    """
    name: str
    title: str
    product: Callable[[], Optional[Path]]
    sources: Tuple[Path, ...]
    command: Tuple[str, ...]
    cwd: Path
    tools: Tuple[str, ...] = ()
    modules: Tuple[str, ...] = ()
    suffixes: Tuple[str, ...] = (".swift",)
    env: Dict[str, str] = field(default_factory=dict)
    #: How the build is told its job count: an option put after the command
    #: (``("-j",)`` -> ``-j N``), or the environment variable its script reads.
    jobs_option: Tuple[str, ...] = ()
    jobs_env: str = ""
    #: What to tell the operator when one of ``tools`` or ``modules`` is not installed.
    tools_hint: str = "install Xcode's command line tools"
    #: Where the product is once built (whether or not it is there now): where
    #: a cached product is restored to. None: found only after it is built
    #: (the HUD, by searching its products), so it is never restored.
    expected: Optional[Callable[[], Path]] = None
    #: The identifier a bare executable is signed as, with the machine's
    #: developer identity (``backend.core.code_signing``), so every build is
    #: the same program to macOS: a Keychain item it was allowed into stays
    #: allowed. '' leaves the build's own signature.
    signing_identifier: str = ""

    def invocation(self, jobs: int) -> Tuple[List[str], Dict[str, str]]:
        """The command and environment for one build with *jobs* parallel jobs."""
        argv = list(self.command) + ([*self.jobs_option, str(jobs)] if self.jobs_option else [])
        env = dict(os.environ, **self.env)
        if self.jobs_env:
            env[self.jobs_env] = str(jobs)
        return argv, env

    def stamp_path(self) -> Optional[Path]:
        """Where the fingerprint of the sources the product was built from is
        kept: beside the product (a build directory, never the source tree)
        -- beside its BUNDLE when the product is inside one. A bundle is
        sealed by its code signature: a file added inside makes the next
        signing fail ("code object is not signed at all ... In subcomponent"),
        and the product it leaves is unsigned, which macOS kills at launch.
        The HUD's first REbuild did exactly that (2026-11-16: exit 65, then
        -9 five times). None while there is no product."""
        product = self.product()
        return sealed_root(product).parent / self._stamp_name() if product is not None else None

    def stray_stamps(self) -> List[Path]:
        """Fingerprints an earlier kernel left where they must not be (inside
        the product's bundle): removed before a build, or it cannot be signed."""
        product = self.product()
        if product is None:
            return []
        keep = self.stamp_path()
        inside = [directory / self._stamp_name() for directory in product.parents
                  if sealed_root(product) in (directory, *directory.parents)]
        return [path for path in inside if path != keep and path.is_file()]

    def _stamp_name(self) -> str:
        return f".{self.name}.sources.sha256"

    def lock_name(self) -> str:
        """The build's lock, in the runtime lock directory (never in the
        source tree): one per artifact per checkout."""
        where = hashlib.sha256(str(self.cwd.resolve()).encode("utf-8", "replace")).hexdigest()[:12]
        return f"native-build-{self.name}-{where}"


@dataclass(frozen=True)
class BuildResult:
    ok: bool                 # the product is there and built from these sources
    built: bool              # a build ran (and succeeded)
    reason: str              # why it did or did not, as a person reads it
    seconds: float = 0.0
    log: Optional[Path] = None


def bundle_suffixes() -> Tuple[str, ...]:
    """Directory suffixes macOS treats as one signed unit
    (``JARVIS_NATIVE_BUNDLE_SUFFIXES``, comma-separated)."""
    raw = (os.environ.get("JARVIS_NATIVE_BUNDLE_SUFFIXES") or "").strip() or ".app,.framework,.bundle,.appex,.xpc,.plugin"
    return tuple(s if s.startswith(".") else f".{s}" for s in (part.strip().lower() for part in raw.split(",")) if s)


def sealed_root(product: Path) -> Path:
    """The outermost bundle *product* is inside, or *product* itself when it
    is in none: what a code signature seals, and nothing is added to."""
    suffixes = bundle_suffixes()
    outermost = product
    for ancestor in product.parents:
        if ancestor.suffix.lower() in suffixes:
            outermost = ancestor
    return outermost


def source_files(artifact: Artifact) -> List[Path]:
    """Every source file of *artifact*, sorted (so the fingerprint is stable)."""
    found: List[Path] = []
    for root in artifact.sources:
        if root.is_file():
            found.append(root)
        elif root.is_dir():
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in _PRODUCT_DIRS)
                found.extend(Path(dirpath) / name for name in filenames
                             if name.endswith(artifact.suffixes))
    return sorted(set(found))


def fingerprint(artifact: Artifact) -> str:
    """The content of *artifact*'s sources as one sha256: each file's path
    (relative to the build directory) and bytes, in order. '' when there are
    no sources to read."""
    files = source_files(artifact)
    if not files:
        return ""
    digest = hashlib.sha256()
    for path in files:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        try:
            label = str(path.relative_to(artifact.cwd))
        except ValueError:
            label = str(path)
        digest.update(label.encode("utf-8", "replace") + b"\0" + str(len(data)).encode() + b"\0")
        digest.update(data)
    return digest.hexdigest()


def stamped(artifact: Artifact) -> str:
    """The fingerprint *artifact*'s product was built from ('' when unknown)."""
    path = artifact.stamp_path()
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def stale_reason(artifact: Artifact, current: Optional[str] = None) -> str:
    """Why *artifact* needs building, or '' when its product is there and was
    built from the sources as they are now. A read: builds nothing."""
    product = artifact.product()
    if product is None:
        return "not built"
    current = fingerprint(artifact) if current is None else current
    if not current:
        return ""                       # no sources here (a deployed product): nothing to compare
    built_from = stamped(artifact)
    if not built_from:
        return "built outside the kernel, sources not recorded"
    return "" if built_from == current else "its sources changed since it was built"


def missing_tools(artifact: Artifact) -> List[str]:
    """The tools and Python modules *artifact*'s build needs that are not here."""
    import importlib.util
    return ([tool for tool in artifact.tools if shutil.which(tool) is None]
            + [module for module in artifact.modules if importlib.util.find_spec(module) is None])


def operator_built() -> Tuple[str, ...]:
    """Artifacts only the operator builds and signs, never the organism (policy
    ``owner_authority.operator_built_artifacts``, Item 6 decision 7)."""
    from backend.core import policy_file
    raw = policy_file.section("owner_authority").get("operator_built_artifacts")
    return tuple(str(name) for name in raw) if isinstance(raw, (list, tuple)) else ()


def built_on_this_system() -> bool:
    """Whether this system is one native parts are built on at all: the Mac."""
    return sys.platform == "darwin"


def can_build(artifact: Artifact) -> str:
    """Why the kernel cannot build *artifact* here, or '' when it can."""
    if artifact.name in operator_built():
        return "the operator builds and signs it (owner_authority.operator_built_artifacts)"
    if build_mode() == MODE_OFF:
        return f"{MODE_ENV}=off"
    if not built_on_this_system():
        return "native parts are built on the Mac"
    if not artifact.cwd.is_dir() or not source_files(artifact):
        return f"its sources are not here ({artifact.cwd})"
    missing = missing_tools(artifact)
    if missing:
        return f"{', '.join(missing)} not found ({artifact.tools_hint})"
    return ""


def log_path(artifact: Artifact) -> Path:
    from backend.core.host_platform import log_dir
    return log_dir() / f"build-{artifact.name}.log"


def _run_build(artifact: Artifact, deadline_s: float, stopping: Callable[[], bool]) -> Tuple[Optional[int], str]:
    """Run the build to its end on this (worker) thread. Returns
    ``(exit code, '')``, or ``(None, why)`` when it could not start, ran past
    *deadline_s* or the caller is stopping -- its process group ended."""
    from backend.core.bounded_subprocess import reap_process_group
    from backend.core.ouroboros.cli.audio_daemon_reflex import spawn_detached
    from backend.core.owned_process import bound_to
    from backend.core.tethered_run import command as tethered

    argv, env = artifact.invocation(build_jobs())
    # Tethered to this process: an owner that ends with no teardown (SIGKILL,
    # os._exit) cannot reap the build below, so the build's side ends its own
    # group when this process is gone (backend.core.tethered_run).
    proc = spawn_detached(tethered(priority_prefix() + argv), cwd=artifact.cwd, env=bound_to(env),
                          log=log_path(artifact))
    if proc is None:
        return None, "the build could not be started"
    end = time.monotonic() + deadline_s
    try:
        while True:
            try:
                return proc.wait(timeout=min(1.0, max(0.05, end - time.monotonic()))), ""
            except Exception:  # noqa: BLE001 -- subprocess.TimeoutExpired: still building
                if stopping():
                    reap_process_group(proc)
                    return None, "stopped with the kernel"
                if time.monotonic() >= end:
                    reap_process_group(proc)
                    return None, f"exceeded {deadline_s:.0f}s"
    except BaseException:
        reap_process_group(proc)
        raise


class NativeBuilder:
    """Builds artifacts, one flight per artifact."""

    def __init__(self) -> None:
        self._flights: Dict[str, "asyncio.Future[BuildResult]"] = {}
        # One compiler at a time in this process (the file lock below holds
        # it across processes): made for the loop that first builds.
        self._compiler: Optional[asyncio.Lock] = None

    async def ensure(self, artifact: Artifact) -> BuildResult:
        """Make *artifact*'s product current: build it if it is missing or
        its sources changed, else say it is current. Concurrent callers share
        one build. NEVER raises (cancellation aside)."""
        loop = asyncio.get_running_loop()
        flight = self._flights.get(artifact.name)
        if flight is not None and not flight.done() and flight.get_loop() is loop:
            return await asyncio.shield(flight)
        flight = loop.create_future()
        self._flights[artifact.name] = flight
        try:
            result = await self._ensure(artifact)
        except asyncio.CancelledError:
            if not flight.done():
                flight.cancel()
            raise
        except MissingPrebuiltArtifactError as exc:
            logger.error("[NativeBuild] %s", exc)
            result = BuildResult(artifact.product() is not None, False, f"{type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            logger.exception("[NativeBuild] %s: %s", artifact.name, exc)
            result = BuildResult(artifact.product() is not None, False, f"build error: {exc}")
        if not flight.done():
            flight.set_result(result)
        return result

    async def _ensure(self, artifact: Artifact) -> BuildResult:
        current = await asyncio.to_thread(fingerprint, artifact)
        why = stale_reason(artifact, current)
        if not why:
            # Current here: offered to the cache, so a tree with the same
            # sources (a new worktree) restores it rather than compiling it.
            await asyncio.to_thread(sign_product, artifact)
            await asyncio.to_thread(offer_to_cache, artifact, current)
            return BuildResult(True, False, "current")
        present = artifact.product() is not None
        blocked = can_build(artifact)
        if blocked:
            return BuildResult(present, False, f"{why}; not built here: {blocked}")
        from backend.core.robust_file_lock import RobustFileLock
        lock = RobustFileLock(artifact.lock_name(), source="jarvis-kernel")
        if not await lock.acquire(timeout_s=lock_wait_s()):
            return BuildResult(present, False, f"{why}; another build of it did not finish in time")
        try:
            # Another process may have built it while this one waited.
            if not stale_reason(artifact, current):
                return BuildResult(True, False, "built by another process")
            return await self._compile_or_restore(artifact, why, current, present)
        finally:
            await lock.release()

    async def _compile_or_restore(self, artifact: Artifact, why: str, current: str, present: bool) -> BuildResult:
        """Holding the artifact's lock: take the compiler (one per machine),
        then restore the product from the cache, else build it -- unless
        rebuilding is forbidden here (:func:`refuse_rebuild`)."""
        from backend.core.robust_file_lock import RobustFileLock
        if self._compiler is None:
            self._compiler = asyncio.Lock()
        async with self._compiler:
            compiler = RobustFileLock(COMPILER_LOCK, source="jarvis-kernel")
            if not await compiler.acquire(timeout_s=lock_wait_s()):
                return BuildResult(present, False, f"{why}; another build kept the compiler past the wait")
            try:
                # ...and again: it may have been built while this one queued.
                if not stale_reason(artifact, current):
                    return BuildResult(True, False, "built by another process")
                restored = await asyncio.to_thread(restore_from_cache, artifact, current)
                if restored:
                    await asyncio.to_thread(sign_product, artifact)
                    from backend.core.console_view import narrate
                    narrate(f"Restored {artifact.title} from the build cache", "done", suffix=restored)
                    return BuildResult(True, False, f"restored from the build cache ({restored})")
                refuse_rebuild(artifact, why, current)
                return await self._build(artifact, why, current)
            finally:
                await compiler.release()

    async def _build(self, artifact: Artifact, why: str, current: str) -> BuildResult:
        from backend.core.console_view import narrate, seconds
        log = log_path(artifact)
        jobs = build_jobs()
        narrate(f"building {artifact.title}: {why}", "note", suffix=f"{jobs} job{'s' if jobs != 1 else ''}, {priority()}")
        logger.info("[NativeBuild] %s: %s -- %s (%d jobs, %s; log: %s)", artifact.name, why,
                    " ".join(artifact.command), jobs, priority(), log)
        for stray in artifact.stray_stamps():
            try:
                stray.unlink()
                logger.info("[NativeBuild] %s: removed %s (a record left inside the signed product)",
                            artifact.name, stray)
            except OSError as exc:
                logger.warning("[NativeBuild] %s: %s is inside the signed product and could not be removed (%s)",
                               artifact.name, stray, exc)
        began = time.monotonic()
        # The compiler runs on a worker thread, which a cancelled await does
        # not stop: the owner's task being cancelled (the kernel stopping)
        # sets this, and the worker ends the build's process group.
        abandoned = threading.Event()
        try:
            code, problem = await asyncio.to_thread(_run_build, artifact, timeout_s(), abandoned.is_set)
        except asyncio.CancelledError:
            abandoned.set()
            raise
        took = time.monotonic() - began
        present = artifact.product() is not None
        if code == 0 and present:
            # Signed before it is recorded or cached: what the cache keeps is
            # the product as it runs.
            await asyncio.to_thread(sign_product, artifact)
            # Recorded only now, and for the sources as they were read BEFORE
            # the build: an edit made while it compiled is a change still to build.
            try:
                stamp = artifact.stamp_path()
                if stamp is not None:
                    stamp.write_text(current + "\n", encoding="utf-8")
            except OSError as exc:
                logger.warning("[NativeBuild] %s: built, but its sources could not be recorded (%s)",
                               artifact.name, exc)
            await asyncio.to_thread(offer_to_cache, artifact, current)
            narrate(f"Built {artifact.title}", "done", suffix=seconds(took))
            return BuildResult(True, True, "built", took, log)
        reason = problem or (f"exit {code}" if code else "the build left no product")
        logger.warning("[NativeBuild] %s: build failed (%s); log: %s", artifact.name, reason, log)
        narrate(f"Building {artifact.title} failed: {reason}", "failed",
                body=f"log: {log}" + ("\nthe previous build still runs" if present else ""))
        return BuildResult(present, False, f"build failed: {reason}", took, log)


# ---------------------------------------------------------------------------
# The product cache: a product is a function of its sources, its build and the
# toolchain that ran it -- built once, restored wherever those are the same.
# ---------------------------------------------------------------------------

CACHE_SCHEMA = "native_cache.1"
_TOOL_IDS: Dict[str, str] = {}
_TOOL_IDS_LOCK = threading.Lock()


def cache_root() -> Path:
    """``JARVIS_NATIVE_CACHE_DIR``, else ``<cache_dir>/native-products`` (``StateDirs``)."""
    raw = (os.environ.get("JARVIS_NATIVE_CACHE_DIR") or "").strip()
    if raw:
        return Path(raw).expanduser()
    try:
        from backend.core.state_dirs import get as _state_dirs
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
    return _state_dirs().cache_dir / "native-products"


def cache_keep() -> int:
    """Products kept per artifact, newest first (``JARVIS_NATIVE_CACHE_KEEP``;
    0 turns the cache off)."""
    return int(float_env("JARVIS_NATIVE_CACHE_KEEP", 3, minimum=0, log=logger))


def tool_identity(tool: str) -> str:
    """What *tool* says it is (``--version``, else ``-version``: xcodebuild),
    once per process; '' when it says nothing -- and then nothing it builds is
    cached, since a product is only the same when its toolchain is."""
    with _TOOL_IDS_LOCK:
        if tool in _TOOL_IDS:
            return _TOOL_IDS[tool]
    import subprocess
    found = ""
    path = shutil.which(tool)
    if path:
        for flag in ("--version", "-version"):
            try:
                done = subprocess.run([path, flag], capture_output=True, text=True,
                                      timeout=float_env("JARVIS_NATIVE_TOOL_VERSION_TIMEOUT_S", 30.0, minimum=1.0,
                                                        log=logger))
            except (OSError, subprocess.SubprocessError):
                continue
            text = (done.stdout or done.stderr or "").strip()
            if done.returncode == 0 and text:
                found = f"{path}\n{text}"
                break
    with _TOOL_IDS_LOCK:
        _TOOL_IDS[tool] = found
    return found


def _portable(value: str, artifact: Artifact) -> str:
    """*value* with the tree it was built in made relative: the same build in
    another worktree has the same key."""
    for base in (artifact.cwd, repo_root()):
        try:
            text = str(base.resolve())
        except OSError:
            continue
        value = value.replace(text, "<tree>" if base == repo_root() else "<cwd>")
    return value


def key_parts(artifact: Artifact, current: str) -> Dict[str, object]:
    """Everything the product's identity is made of: the sources' fingerprint,
    the build command and environment (paths in the tree made relative), each
    tool's version, the machine (architecture and OS release), and the signer.
    A part this machine cannot name is '' (see :func:`unknown_parts`)."""
    import platform
    parts: Dict[str, object] = {
        "schema": CACHE_SCHEMA, "name": artifact.name, "sources": current,
        "command": [_portable(a, artifact) for a in artifact.command],
        "env": {k: _portable(v, artifact) for k, v in sorted(artifact.env.items())},
        "cwd": _portable(str(artifact.cwd), artifact),
        "tools": {t: tool_identity(t) for t in artifact.tools} if current else {},
        "machine": platform.machine(), "os": f"{sys.platform} {platform.mac_ver()[0] or platform.release()}"}
    if artifact.signing_identifier:
        # Signed by another team (or ad hoc) it is another program to macOS.
        parts["signed"] = [artifact.signing_identifier, signer_team(artifact)]
    return parts


def _flat(parts: Dict[str, object], prefix: str = "") -> Dict[str, str]:
    """*parts* as one level: ``tools.swift``, ``env.CC``; each value as JSON."""
    import json
    out: Dict[str, str] = {}
    for name, value in parts.items():
        if isinstance(value, dict) and name in ("tools", "env"):
            out.update(_flat(value, f"{prefix}{name}."))
        else:
            out[f"{prefix}{name}"] = json.dumps(value, sort_keys=True)
    return out


def unknown_parts(parts: Dict[str, object]) -> List[str]:
    """The parts this machine could not name -- no sources, a tool that said
    nothing: with any of them, nothing is cached or restored."""
    missing = [] if parts.get("sources") else ["sources"]
    tools = parts.get("tools")
    return missing + sorted(f"tools.{t}" for t, said in (tools.items() if isinstance(tools, dict) else ()) if not said)


def key_of(parts: Dict[str, object]) -> str:
    """The key *parts* make: their sha256 ('' when any part is unknown)."""
    import json
    if unknown_parts(parts):
        return ""
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


def cache_key(artifact: Artifact, current: str) -> str:
    """The product's identity (:func:`key_parts`, hashed). '' when any part is
    unknown -- then nothing is cached or restored."""
    if not current:
        return ""
    return key_of(key_parts(artifact, current))


def signer_team(artifact: Artifact) -> str:
    """The team *artifact*'s product is signed by ('' for a build's own
    signature): part of the product's identity in the cache."""
    if not artifact.signing_identifier:
        return ""
    from backend.core.code_signing import resolve
    identity = resolve().identity
    return identity.team if identity is not None else ""


def sign_product(artifact: Artifact) -> str:
    """Sign *artifact*'s product as its ``signing_identifier``
    (``backend.core.code_signing.ensure_signed``), when it names one and the
    product is a bare executable (a bundle is signed by its own build).
    What happened; '' when there was nothing to sign. NEVER raises."""
    product = artifact.product()
    if not artifact.signing_identifier or product is None:
        return ""
    if sealed_root(product) != product:
        logger.warning("[NativeBuild] %s: %s is inside a bundle, which its own build signs",
                       artifact.name, product)
        return ""
    from backend.core.code_signing import ensure_signed
    outcome = ensure_signed(product, artifact.signing_identifier)
    log = logger.warning if outcome.startswith("ad hoc (") and "asks for ad hoc" not in outcome else logger.info
    log("[NativeBuild] %s: %s", artifact.name, outcome)
    return outcome


def runtime_suffixes() -> Tuple[str, ...]:
    """What a product can load beside it at run time: the bundles macOS loads
    as a unit (:func:`bundle_suffixes`) and dynamic libraries
    (``JARVIS_NATIVE_RUNTIME_LIBRARY_SUFFIXES``, comma-separated). Object
    files and static archives are inputs to the link, never loaded."""
    raw = (os.environ.get("JARVIS_NATIVE_RUNTIME_LIBRARY_SUFFIXES") or "").strip() or ".dylib,.so"
    libs = tuple(x if x.startswith(".") else f".{x}" for x in (part.strip().lower() for part in raw.split(",")) if x)
    return bundle_suffixes() + libs


def closure(product: Path) -> List[Path]:
    """What the product needs beside it to run: the signed bundle it is in
    (whole), or itself and every loadable sibling it names -- a resource
    bundle it loads by name (``Bundle.module``), a library it loads from its
    own folder (``@loader_path``) -- found by the sibling's name appearing in
    the product's bytes."""
    root = sealed_root(product)
    if root != product:
        return [root]
    try:
        data = product.read_bytes()
    except OSError:
        return [product]
    loadable = runtime_suffixes()
    out = [product]
    try:
        siblings = sorted(product.parent.iterdir())
    except OSError:
        siblings = []
    for entry in siblings:
        if entry == product or entry.name.startswith(".") or entry.suffix.lower() not in loadable:
            continue
        if entry.name.encode("utf-8", "replace") in data:
            out.append(entry)
    return out


def _files(entries: Sequence[Path]) -> List[Path]:
    """Every regular file under *entries* (an entry may be one file), sorted."""
    out: List[Path] = []
    for entry in entries:
        out += [entry] if entry.is_file() and not entry.is_symlink() else \
            sorted(p for p in entry.rglob("*") if p.is_file() and not p.is_symlink())
    return out


def _modes(base: Path, entries: Sequence[Path]) -> Dict[str, int]:
    """The permission bits of every file under *entries*, keyed as
    :func:`_digests` keys them. Kept in the manifest because a product's
    modes are part of it (an executable is one only with its execute bit),
    and not every way a cache travels keeps them: a GitHub artifact does not
    (the shards' restored jarvis-audiod could not run, 2026-12-12)."""
    import stat
    return {str(f.relative_to(base)): stat.S_IMODE(f.stat().st_mode) for f in _files(entries)}


def _digests(base: Path, entries: Sequence[Path]) -> Dict[str, str]:
    """sha256 of every file under *entries*, keyed by its path relative to *base*."""
    out: Dict[str, str] = {}
    for f in _files(entries):
        h = hashlib.sha256()
        with f.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        out[str(f.relative_to(base))] = h.hexdigest()
    return out


def _copy(src: Path, dst: Path) -> None:
    if src.is_dir() and not src.is_symlink():
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)


def offer_to_cache(artifact: Artifact, current: str) -> bool:
    """Keep *artifact*'s current product in the cache, if it is not there
    already. Written whole into a private folder and renamed into place; the
    oldest beyond ``cache_keep`` are removed. True when it is (now) kept.
    NEVER raises.

    "Already there" is decided first by what the entries record: one kept
    from these sources holding these exact files is this product, whatever
    toolchain name it was filed under, so a product restored from the cache
    (or kept by an earlier boot) costs no
    ``swift --version`` -- a process every boot started (2026-12-06, 11:02:51)
    only to name a key it did not need."""
    try:
        if cache_keep() == 0 or artifact.expected is None:
            return False
        product = artifact.product()
        if product is None or stale_reason(artifact, current):
            return False
        home = cache_root() / artifact.name
        entries = closure(product)
        if _held(home, entries, current):
            return True
        parts = key_parts(artifact, current)
        key = key_of(parts)
        if not key:
            return False
        if not (home / key / "manifest.json").is_file():
            _keep(home, key, parts, product, entries, current)
            _prune(home, keep=cache_keep(), spare=key)
            logger.info("[NativeBuild] %s: kept in the build cache (%s)", artifact.name, key[:12])
        return True
    except Exception as exc:  # noqa: BLE001 -- the cache is an economy, never a reason a build fails
        logger.debug("[NativeBuild] %s: not cached: %s", artifact.name, exc)
        return False


def _held(home: Path, entries: Sequence[Path], current: str) -> bool:
    """Does an entry in *home*, kept from sources *current*, hold exactly these files?"""
    import json
    if not home.is_dir():
        return False
    want = _digests(entries[0].parent, entries)
    for d in home.iterdir():
        try:
            manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            if manifest.get("sources") == current and manifest.get("files") == want:
                return True
        except (OSError, ValueError, AttributeError):
            continue                       # being written, or unreadable: not this product
    return False


def _keep(home: Path, key: str, parts: Dict[str, object], product: Path, entries: Sequence[Path],
          current: str) -> None:
    """Write one entry whole into a private folder, then rename it into place;
    its manifest records the *parts* its key was made of."""
    import json
    import uuid
    base = entries[0].parent
    tmp = home / f".incoming-{uuid.uuid4().hex}"
    tmp.mkdir(parents=True, mode=0o700)
    try:
        for e in entries:
            _copy(e, tmp / e.name)
        kept = [tmp / e.name for e in entries]
        manifest = {"schema": CACHE_SCHEMA, "key": key, "parts": parts, "sources": current, "created": time.time(),
                    "entries": [e.name for e in entries], "product": str(product.relative_to(base)),
                    "files": _digests(tmp, kept), "modes": _modes(tmp, kept)}
        (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
        try:
            os.rename(tmp, home / key)
        except OSError:               # another process kept the same product first
            shutil.rmtree(tmp, ignore_errors=True)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _prune(home: Path, *, keep: int, spare: str) -> None:
    import json
    kept = []
    for d in home.iterdir():
        if d.is_dir() and not d.name.startswith("."):
            try:
                kept.append((json.loads((d / "manifest.json").read_text())["created"], d))
            except (OSError, ValueError, KeyError):
                kept.append((0.0, d))            # unreadable: the first to go
    for _created, d in sorted(kept, key=lambda c: c[0], reverse=True)[keep:]:
        if d.name != spare:
            shutil.rmtree(d, ignore_errors=True)


FORBID_REBUILD_ENV = "JARVIS_CI_FORBID_NATIVE_REBUILD"


class MissingPrebuiltArtifactError(RuntimeError):
    """A product had to be built where rebuilding is forbidden
    (:data:`FORBID_REBUILD_ENV`): no prebuilt product restores here."""


def rebuild_forbidden(name: str) -> bool:
    """Is *name* a product this machine only restores? :data:`FORBID_REBUILD_ENV`
    names them, comma-separated -- a CI run passes the artifacts it built once
    for its test machines -- or is ``1`` (every artifact); unset or ``0``: none."""
    raw = (os.environ.get(FORBID_REBUILD_ENV) or "").strip()
    if raw.lower() in ("", "0", "false", "no", "off"):
        return False
    return raw.lower() in ("1", "true", "yes", "on") or name in {n.strip() for n in raw.split(",")}


def _kept_parts(home: Path) -> List[Optional[Dict[str, object]]]:
    """The key parts each entry in *home* records (None: an entry kept before
    they were recorded, or unreadable)."""
    import json
    found: List[Optional[Dict[str, object]]] = []
    for d in sorted(home.iterdir()) if home.is_dir() else ():
        if d.name.startswith("."):
            continue
        try:
            parts = json.loads((d / "manifest.json").read_text(encoding="utf-8")).get("parts")
        except (OSError, ValueError, AttributeError):
            parts = None
        found.append(parts if isinstance(parts, dict) else None)
    return found


def _short(value: Optional[str]) -> str:
    """A part's value as a short digest: enough to tell two apart, nothing
    of what it says (a tool's path, an environment value)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:10] if value is not None else "absent"


def why_not_prebuilt(artifact: Artifact, current: str) -> str:
    """Why no kept product restores for *artifact* here: the key parts this
    machine cannot name, or those in which the nearest kept product differs
    (each as here/kept digests). Never prints a part's value."""
    here = key_parts(artifact, current)
    unknown = unknown_parts(here)
    if unknown:
        return f"this machine cannot name its key part(s): {', '.join(unknown)}"
    return _nearest(here, _kept_parts(cache_root() / artifact.name)) + _last_refusal(artifact.name)


def _last_refusal(name: str) -> str:
    """The check that refused the last restore here, if one ran (a refused
    entry may since be removed, so this is said whatever is kept now)."""
    return f"; the last restore here: {_REFUSED[name]}" if name in _REFUSED else ""


def _nearest(here: Dict[str, object], kept: List[Optional[Dict[str, object]]]) -> str:
    """How the kept product nearest to *here* differs from it."""
    recorded = [p for p in kept if p is not None]
    if not recorded:
        older = f" ({len(kept)} kept before key parts were recorded)" if kept else ""
        return f"the build cache holds no product of it with recorded key parts{older}"
    mine, flats = _flat(here), [_flat(p) for p in recorded]
    diffs = [sorted(n for n in set(mine) | set(f) if mine.get(n) != f.get(n)) for f in flats]
    nearest = min(diffs, key=len)
    if not nearest:
        return "a kept product has this key but did not restore"
    theirs = flats[diffs.index(nearest)]
    named = ", ".join(f"{n} (here {_short(mine.get(n))}, kept {_short(theirs.get(n))})" for n in nearest)
    return f"the nearest of {len(recorded)} kept product(s) differs in: {named}"


def refuse_rebuild(artifact: Artifact, why: str, current: str) -> None:
    """Raise :class:`MissingPrebuiltArtifactError` where rebuilding is forbidden."""
    if rebuild_forbidden(artifact.name):
        raise MissingPrebuiltArtifactError(
            f"{artifact.name} would be built ({why}), but {FORBID_REBUILD_ENV} forbids it and no prebuilt "
            f"product restores: {why_not_prebuilt(artifact, current)}")


def _record_parts(entry: Path, manifest: Dict[str, object], parts: Dict[str, object]) -> None:
    """An entry kept before key parts were recorded gets them from the first
    machine whose own parts make its key -- they are proven to be what the key
    was made of. Written whole and renamed into place."""
    import json
    if manifest.get("parts") == parts:
        return
    tmp = entry / f".manifest-{os.getpid()}-{threading.get_ident()}.json"
    tmp.write_text(json.dumps({**manifest, "parts": parts}, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, entry / "manifest.json")


class _NotRestored(Exception):
    """Why a kept product did not restore: the check that refused it."""


#: Per artifact, why the last restore here did not happen (said by
#: :func:`why_not_prebuilt`, which never guesses one).
_REFUSED: Dict[str, str] = {}


def _mismatch(entry: Path, names: Sequence[str], recorded: object) -> str:
    """The first file that differs from what was kept ('' when none)."""
    found = _digests(entry, [entry / n for n in names])
    kept = recorded if isinstance(recorded, dict) else {}
    for name in sorted(set(found) | set(kept)):
        if found.get(name) != kept.get(name):
            state = "missing" if name not in found else "not listed" if name not in kept else "changed"
            return f"{name} is {state}"
    return ""


def _verified_entry(artifact: Artifact, current: str) -> Tuple[Path, Dict[str, object]]:
    """The cache entry kept under this machine's key for these sources, with
    its manifest, every file checked against its recorded digest (one that
    fails is removed); its key parts recorded if it was kept without them.
    Raises :class:`_NotRestored` naming the check that refused it."""
    import json
    parts = key_parts(artifact, current)
    key = key_of(parts)
    entry = cache_root() / artifact.name / key if key else None
    if entry is None or not (entry / "manifest.json").is_file():
        raise _NotRestored("no product is kept under this key")
    manifest = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
    for field in ("schema", "key", "sources"):
        if manifest.get(field) != {"schema": CACHE_SCHEMA, "key": key, "sources": current}[field]:
            raise _NotRestored(f"its manifest records another {field}")
    names = list(manifest.get("entries") or [])
    differs = _mismatch(entry, names, manifest.get("files")) if names else "it lists no entries"
    if differs:
        logger.warning("[NativeBuild] %s: cached product %s: %s; building instead", artifact.name, key[:12], differs)
        shutil.rmtree(entry, ignore_errors=True)
        kept = " (and it could not be removed)" if entry.exists() else ""
        raise _NotRestored(f"its files do not match their digests: {differs}{kept}")
    _record_parts(entry, manifest, parts)
    return entry, manifest


def _set_modes(staged: Path, name: str, modes: Mapping[str, int]) -> None:
    """Give the files of the entry *name*, staged at *staged*, the permission
    bits the manifest recorded for them (an entry kept before modes were
    recorded keeps the ones it arrived with)."""
    for rel, mode in modes.items():
        head, _, rest = rel.partition("/")
        if head == name:
            os.chmod(staged / rest if rest else staged, int(mode))


def _place(entry: Path, names: Sequence[str], base: Path, modes: Mapping[str, int]) -> None:
    """Copy each of *names* from *entry* into *base*, with its recorded modes,
    each staged beside its target and renamed over it (what it replaces is
    removed after)."""
    import uuid
    base.mkdir(parents=True, exist_ok=True)
    for name in names:
        staged = base / f".{name}.restoring-{uuid.uuid4().hex}"
        _copy(entry / name, staged)
        _set_modes(staged, name, modes)
        target = base / name
        old = None
        if target.exists() or target.is_symlink():
            old = base / f".{name}.replaced-{uuid.uuid4().hex}"
            os.rename(target, old)
        os.rename(staged, target)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True) if old.is_dir() and not old.is_symlink() else old.unlink()


def _restore(artifact: Artifact, current: str) -> Dict[str, object]:
    """Place the verified product and stamp it; its manifest. Raises
    :class:`_NotRestored` naming the step that refused."""
    expected = artifact.expected()
    if expected is None:
        raise _NotRestored("its product has no expected place here")
    entry, manifest = _verified_entry(artifact, current)
    _place(entry, list(manifest.get("entries") or []), sealed_root(expected).parent,
           dict(manifest.get("modes") or {}))
    if artifact.product() is None:
        raise _NotRestored("it was placed, but its product is not found where it was placed")
    stamp = artifact.stamp_path()
    if stamp is not None:
        stamp.write_text(current + "\n", encoding="utf-8")
    stale = stale_reason(artifact, current)
    if stale:
        raise _NotRestored(f"it was placed, but is still not current: {stale}")
    return manifest


def restore_from_cache(artifact: Artifact, current: str) -> str:
    """Put the cached product for these sources where *artifact* expects it,
    every file verified against its recorded digest, and record its sources
    as a build would. What was restored ('' when nothing could be; why is
    kept for :func:`why_not_prebuilt`). NEVER raises."""
    closed = ("the build cache is off here" if cache_keep() == 0 else
              "it has no expected place" if artifact.expected is None else
              "only the operator builds it" if artifact.name in operator_built() else "")
    if closed:
        _REFUSED[artifact.name] = closed
        return ""
    try:
        manifest = _restore(artifact, current)
    except _NotRestored as why:
        _REFUSED[artifact.name] = str(why)
        return ""
    except Exception as exc:  # noqa: BLE001 -- a cache that cannot help leaves the build to run
        _REFUSED[artifact.name] = f"restoring failed: {type(exc).__name__}: {exc}"
        logger.debug("[NativeBuild] %s: not restored: %s", artifact.name, exc)
        return ""
    _REFUSED.pop(artifact.name, None)
    age = max(0.0, time.time() - float(manifest.get("created") or time.time()))
    return f"built {age / 3600:.1f} h ago from the same sources and toolchain"


_BUILDER: Optional[NativeBuilder] = None


def get_builder() -> NativeBuilder:
    global _BUILDER
    if _BUILDER is None:
        _BUILDER = NativeBuilder()
    return _BUILDER


def reset_builder() -> None:
    """Testing seam."""
    global _BUILDER
    _BUILDER = None


def building(artifact: Artifact) -> bool:
    """Is *artifact* being made current in this process now? A read."""
    flight = get_builder()._flights.get(artifact.name)
    return flight is not None and not flight.done()


async def ensure(artifact: Artifact) -> BuildResult:
    """Make *artifact* current through the process's builder."""
    return await get_builder().ensure(artifact)


# ---------------------------------------------------------------------------
# The kernel's artifacts
# ---------------------------------------------------------------------------

def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _swift_daemon(name: str, title: str, targets: Sequence[str], configuration_env: str,
                  extra: Sequence[str] = ()) -> Artifact:
    """A daemon of the Swift package in JARVIS-Apple/JARVISKit: the executable
    *name*, made of the package's *targets* (and *extra* parts of it), built in
    the configuration *configuration_env* names. Its sources are its own
    targets, so one daemon's change does not make another one stale."""
    package = repo_root() / "JARVIS-Apple" / "JARVISKit"
    configuration = (os.environ.get(configuration_env) or "").strip() or "release"

    def expected() -> Path:
        return package / ".build" / configuration / name

    def product() -> Optional[Path]:
        built = expected()
        return built if built.is_file() and os.access(built, os.X_OK) else None

    return Artifact(
        name=name, title=title, product=product,
        # Package.resolved is tracked and the build may only READ it
        # (--only-use-versions-from-resolved-file): every machine builds the
        # dependency versions it pins, and a manifest change that needs a new
        # resolution fails the build instead of resolving afresh. Once the
        # build wrote it (git-ignored), which made the first build's record
        # stale the moment that build finished; it no longer can.
        sources=(*(package / "Sources" / target for target in (*targets, name)), *(package / part for part in extra),
                 package / "Package.swift", package / "Package.resolved"),
        command=("swift", "build", "--only-use-versions-from-resolved-file", "-c", configuration, "--product", name),
        jobs_option=("-j",), cwd=package, tools=("swift",), expected=expected,
        suffixes=(".swift", ".h", ".c", ".m", ".mm", ".cpp", ".plist"),
        # The identifier the linker gives it: what macOS and the Keychain know
        # the program by, with its team.
        signing_identifier=name,
    )


def audio_daemon() -> Artifact:
    """``jarvis-audiod``. Vendor/: the ONNX Runtime bindings compiled into it
    (VENDORED.md). The Keychain's voiceprint ledger anchor (LedgerAnchor.swift)
    trusts it by its signing identifier."""
    return _swift_daemon("jarvis-audiod", "the audio daemon",
                         ("JARVISKit", "JARVISLink", "JARVISAudioRT", "JARVISAudio"),
                         "JARVIS_AUDIOD_BUILD_CONFIGURATION", extra=("Vendor",))


def sight_daemon() -> Artifact:
    """``jarvis-sightd``: the screen stream's owner, with the capture engine
    (CSightCapture) compiled into it."""
    return _swift_daemon("jarvis-sightd", "the sight daemon",
                         ("JARVISKit", "JARVISLink", "CSightCapture", "JARVISSight"),
                         "JARVIS_SIGHTD_BUILD_CONFIGURATION")


def hud() -> Artifact:
    """The HUD app, built by ``scripts/hud/build_hud.sh`` (the one build
    command, whoever runs it) into the products directory the kernel looks in."""
    from backend.ui import hud_face
    apple = hud_face.apple_root()
    script = repo_root() / hud_face.BUILD_COMMAND

    def product() -> Optional[Path]:
        bundle = hud_face.find_app()
        return bundle.executable if bundle is not None and bundle.runnable else None

    return Artifact(
        name="jarvis-hud", title="the HUD", product=product,
        sources=(apple / "JARVISHUD", apple / "Shared", apple / "JARVISKit" / "Sources" / "JARVISKit",
                 apple / "JARVISKit" / "Package.swift", apple / "JARVIS-Apple.xcodeproj" / "project.pbxproj", script),
        # No ``expected``: the app is found after it is built (the newest in
        # its products), so there is nowhere to restore it to; it is built.
        command=("bash", str(script)), cwd=repo_root(), tools=("xcodebuild",), jobs_env="JARVIS_HUD_BUILD_JOBS",
        suffixes=(".swift", ".plist", ".entitlements", ".pbxproj", ".sh", ".xcassets", ".json"),
    )


def capture_stream() -> Artifact:
    """The screen capture extension (``backend.native_extensions.fast_capture_stream``:
    ScreenCaptureKit -> a shared-memory ring), built for the interpreter
    running JARVIS -- its own ABI, ``sysconfig``'s EXT_SUFFIX -- into the
    package directory it is imported from. Its sources are exactly the ones
    CMake compiles into it."""
    import sysconfig
    ext = repo_root() / "backend" / "native_extensions"
    engine = repo_root() / "JARVIS-Apple" / "JARVISKit" / "Sources" / "CSightCapture"
    script = ext / "build_capture_stream.sh"
    built = ext / f"fast_capture_stream{sysconfig.get_config_var('EXT_SUFFIX') or '.so'}"

    def product() -> Optional[Path]:
        return built if built.is_file() else None

    return Artifact(
        name="fast-capture-stream", title="the screen capture extension", product=product,
        sources=(engine / "fast_capture_stream.mm", engine / "fast_capture_stream.h", engine / "shm_frame_bridge.h",
                 engine / "frame_change.h",
                 engine / "capture_filter_gate.h", engine / "capture_scope.h", engine / "window_info.h",
                 ext / "src" / "python_stream_bindings.cpp", ext / "include", ext / "CMakeLists.txt", script),
        # pybind11: CMakeLists.txt finds it through the interpreter it builds for.
        command=("bash", str(script)), cwd=ext, tools=("cmake",), modules=("pybind11",),
        tools_hint="install CMake, and the build's Python packages: pip install -r requirements-native-build.txt",
        env={"JARVIS_CAPTURE_PYTHON": sys.executable},
        jobs_env="JARVIS_CAPTURE_BUILD_JOBS", suffixes=(".mm", ".cpp", ".h", ".txt", ".sh"),
        expected=lambda: built,
    )


def dsp_core() -> Artifact:
    """The audio DSP extension (``jarvis_dsp_core``: Rust through PyO3, built
    by maturin; loaded by ``backend.audio.dsp_core``), built for the
    interpreter running JARVIS into the directory it is loaded from. It is
    built against Python's stable ABI, so its file name carries no interpreter
    version (``.abi3.so``). Its sources are the crate's own -- ``Cargo.lock``
    among them: the build takes exactly the dependencies it names."""
    ext = repo_root() / "backend" / "native_extensions"
    crate = ext / "jarvis_dsp_core"
    script = ext / "build_dsp_core.sh"
    built = ext / "jarvis_dsp_core.abi3.so"

    def product() -> Optional[Path]:
        return built if built.is_file() else None

    return Artifact(
        name="jarvis-dsp-core", title="the audio DSP extension", product=product,
        sources=(crate / "src", crate / "Cargo.toml", crate / "Cargo.lock", crate / "pyproject.toml", script),
        command=("bash", str(script)), cwd=ext, tools=("cargo", "maturin"),
        tools_hint="install Rust (rustup.rs), and maturin: pip install -r requirements-native-build.txt",
        env={"JARVIS_DSP_PYTHON": sys.executable}, jobs_env="JARVIS_DSP_BUILD_JOBS",
        suffixes=(".rs", ".toml", ".lock", ".sh"), expected=lambda: built,
    )


ARTIFACTS: Dict[str, Callable[[], Artifact]] = {"jarvis-audiod": audio_daemon, "jarvis-sightd": sight_daemon,
                                                "jarvis-hud": hud,
                                                "fast-capture-stream": capture_stream,
                                                "jarvis-dsp-core": dsp_core}


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``python -m backend.core.native_build [name ...]``: build the named
    artifacts (all of them when none is named) exactly as the kernel would --
    the same fingerprint, lock and log. Exit 0 when every one is current."""
    names: Iterable[str] = list(argv if argv is not None else sys.argv[1:]) or list(ARTIFACTS)
    unknown = [n for n in names if n not in ARTIFACTS]
    if unknown:
        print(f"unknown artifact(s): {', '.join(unknown)} (known: {', '.join(ARTIFACTS)})", file=sys.stderr)
        return 64
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    async def run() -> int:
        failed = 0
        for name in names:
            result = await ensure(ARTIFACTS[name]())
            print(f"{name}: {result.reason}" + (f" ({result.seconds:.0f}s)" if result.built else ""))
            failed += 0 if result.ok and "failed" not in result.reason else 1
        return 1 if failed else 0

    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["ARTIFACTS", "Artifact", "BuildResult", "FORBID_REBUILD_ENV", "MODE_ENV", "MissingPrebuiltArtifactError",
           "NativeBuilder", "cache_key", "key_of", "key_parts", "rebuild_forbidden", "unknown_parts",
           "why_not_prebuilt", "audio_daemon", "build_mode", "building",
           "capture_stream",
           "can_build", "operator_built", "sign_product", "signer_team", "dsp_core", "ensure", "fingerprint", "get_builder", "hud", "log_path", "reset_builder", "source_files",
           "stale_reason", "stamped"]
