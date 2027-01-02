"""
Pytest configuration and shared fixtures for JARVIS AI Agent tests.

This file contains:
- Shared fixtures available to all tests
- Test hooks and configuration
- Common test utilities
"""

import asyncio
import logging as _logging
import pytest
import re
import sys
import os
import tempfile
from pathlib import Path

# The one shared thing a test session keeps using: the native-product cache
# (backend.core.native_build). Products are built from the tree's sources by
# the machine's toolchain and kept by content; a session that isolated it
# would rebuild, in every fresh worktree, a daemon this machine already has
# (~10 minutes each). Where this machine keeps it is LOOKED UP before the
# session's own folders replace the operator's -- read-only (state_dirs.peek:
# nothing is pinned or created), and only when the machine has decided its
# layout. An outer setting wins.
if not os.environ.get("JARVIS_NATIVE_CACHE_DIR"):
    try:
        from backend.core.state_dirs import peek as _peek_layout
        _machine = _peek_layout()
        if _machine is not None:
            os.environ["JARVIS_NATIVE_CACHE_DIR"] = str(_machine.cache_dir / "native-products")
    except Exception:  # noqa: BLE001 -- no shared cache: the session builds what it needs
        pass

# The other shared thing: what each governance source file says
# (governance/meta/source_facts.py). Records are kept by the file's content
# and the extractor's own source, as plain JSON rows, so a session can only
# ever read a record that is true of the bytes it holds; isolating it would
# make every test process parse the ~1,400-file governance tree again (the
# comparison runs one process per test file). Looked up the same read-only
# way, and an outer setting wins.
if not os.environ.get("JARVIS_SOURCE_FACTS_CACHE_DIR"):
    try:
        from backend.core.state_dirs import peek as _peek_layout
        _machine = _peek_layout()
        if _machine is not None:
            os.environ["JARVIS_SOURCE_FACTS_CACHE_DIR"] = str(_machine.cache_dir / "source-facts")
    except Exception:  # noqa: BLE001 -- no shared cache: each test's own folder is used
        pass

# No test run writes this machine's layout record (backend.core.state_dirs
# pins the first layout it decides): a test session records its own, in a
# folder of its own. Set before any backend module is imported.
os.environ.setdefault("JARVIS_LAYOUT_FILE", os.path.join(tempfile.mkdtemp(prefix="jarvis-tests-layout-"),
                                                         "layout.json"))

# Nor writes the operator's folders. A module that builds its default folder
# once, at import (a module-level constant), is imported while tests are
# COLLECTED -- before any per-test fixture runs -- so the session's own
# folders are set here, before any backend module is imported, in the
# single-folder shape the operator's machine has. _isolate_jarvis_state_vfs
# then gives each test folders of its own. An outer setting wins, as always.
_SESSION_DATA = Path(tempfile.mkdtemp(prefix="jarvis-tests-data-")) / ".jarvis"
# The LOG folder among them (2026-11-22): it was the one folder left where
# the operator keeps it, so every turn a test ran through the voice loop was
# appended to the operator's own ~/Library/Logs/JARVIS/turn-traces.jsonl --
# 62 of its 193 records were tests'.
_SESSION_FOLDERS = {"JARVIS_DATA_DIR": _SESSION_DATA, "JARVIS_CONFIG_DIR": _SESSION_DATA / "config",
                    "JARVIS_CACHE_DIR": _SESSION_DATA / "cache", "JARVIS_MODELS_DIR": _SESSION_DATA / "models",
                    "JARVIS_RUNTIME_DIR": _SESSION_DATA, "JARVIS_LOG_DIR": _SESSION_DATA / "logs"}
_OUTER_FOLDERS = {var for var in _SESSION_FOLDERS if os.environ.get(var)}
for _var, _folder in _SESSION_FOLDERS.items():
    os.environ.setdefault(_var, str(_folder))

from tests import hermetic_state as _hermetic  # noqa: E402 -- after the session's folders are set
from tests import quiet_host as _quiet_host  # noqa: E402

#: No test makes this machine speak or play sound (tests/quiet_host.py).
_QUIET = _quiet_host.Quiet()

# Register additional fixture modules
pytest_plugins = [
    "tests.conftest_gmd_ferrari",
    "tests.ouroboros_pytest_plugin",
    "tests.intake_fixture",
]

# Add project root to Python path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / "backend"))


@pytest.fixture(scope="session")
def project_root_path():
    """Return the project root directory path."""
    return project_root


@pytest.fixture(scope="session")
def backend_path():
    """Return the backend directory path."""
    return project_root / "backend"


@pytest.fixture(scope="session")
def frontend_path():
    """Return the frontend directory path."""
    return project_root / "frontend"


@pytest.fixture(scope="function")
def mock_env_vars(monkeypatch):
    """Fixture to set mock environment variables for testing."""
    test_vars = {
        "ANTHROPIC_API_KEY": "test_api_key_placeholder",
        "JARVIS_ENV": "test",
    }
    for key, value in test_vars.items():
        monkeypatch.setenv(key, value)
    return test_vars


@pytest.fixture(scope="session")
def docker_daemon():
    """A Docker daemon that answers -- or the test is skipped, saying so.

    Asked once per session, when the first test that needs it runs, by the
    backend's ONE probe (``container_runtime.daemon_responsive``: bounded,
    never starts Docker). Five files each probed for themselves (``docker
    version`` in four, ``docker info`` in one) AT IMPORT, so collecting them
    started a process (``tests/desktop_guard.py`` refuses that) and none of
    their tests ran, Docker or not."""
    import asyncio

    from backend.core import container_runtime

    if not asyncio.run(container_runtime.daemon_responsive()):
        pytest.skip("needs a Docker daemon that answers (container_runtime.daemon_responsive)")


@pytest.fixture(scope="function")
def temp_test_dir(tmp_path):
    """Provide a temporary directory for test file operations."""
    return tmp_path


def _empty_env_file(root: Path) -> Path:
    f = root / ".env"
    f.write_text("# the test process loads no operator .env\n", encoding="utf-8")
    return f


def _empty_posture_dir(root: Path) -> Path:
    return root / "posture"          # never created: an absent dir reads as "no posture"


def _empty_sessions_dir(root: Path) -> Path:
    return root / "sessions"         # created on first write, by the session log


def _empty_weight_cache(root: Path) -> Path:
    return root / "fastembed_cache"  # created by the embedder; offline, it stays empty


def _offline_model_hub(root: Path) -> str:
    return "1"


def _progress_board_cache(root: Path) -> Path:
    return root / "progress_board_cache.json"


#: backend.core.state_dirs.WORKSPACE_REDIRECT_ENV (not imported: this file
#: declares folders before anything of the tree is loaded).
_WORKSPACE_REDIRECT = "JARVIS_OV_WORKSPACE_REDIRECT"


def _checkout_kept_in(folder: Path) -> str:
    """This checkout's state, for a reader that names no checkout, is under *folder*."""
    return f"{Path(__file__).resolve().parents[1]}{os.pathsep}{folder / 'checkout'}"


#: The organism's on-disk state a test process must never read, each by the
#: knob its OWN resolver honours -- so redirecting it here redirects every
#: reader at once, with no per-module patching.
#:
#: * ``JARVIS_ENV_FILE`` -- ``scripts/ouroboros_battle_test.py`` calls
#:   ``load_env_once`` at import and ``test_single_flight_incumbent.py``
#:   imports it at module scope, so COLLECTING that file hydrated the
#:   operator's ``.env`` (``JARVIS_PAID_LANES_ENABLED=false`` among it) before
#:   the first test ran; a per-test restore cannot help a leak that precedes
#:   every snapshot.
#: * ``JARVIS_POSTURE_DIR`` -- the posture triplet lived at ``cwd/.jarvis``
#:   for every reader, so a run from the repo saw the live daemon's posture:
#:   with the organism in HARDEN, eleven render tests collapsed tool bodies.
#: * ``JARVIS_SESSION_LOG_DIR`` -- /session logs and their sealed seeds; a
#:   test must neither write into the live repo's ``.jarvis/sessions`` nor
#:   rebuild a real operator session from it.
#: * ``JARVIS_FASTEMBED_CACHE_DIR`` + ``HF_HUB_OFFLINE`` -- the shared
#:   embedder (``semantic_index.shared_embedder``; the voice memory embeds
#:   every turn a test records) loads its weights from ``<repo>/.jarvis``, and
#:   DOWNLOADS them there when absent: a fresh worktree fetched 64 MB from the
#:   model hub mid-test (~/paper-work/wt/baseline, 2026-11-15 08:49), on the
#:   memory's worker thread. A tree that had the weights ran the real model
#:   and one without did not, so the same test meant different things in
#:   different trees. Offline, with a cache this
#:   session owns, no tree downloads and none loads them: the embedder reports
#:   itself unavailable at once, and recall works by words, as it does on any
#:   host without the model. A test of the model itself sets these.
#: * ``JARVIS_PROGRESS_BOARD_CACHE_PATH`` -- the progress board keeps its last
#:   reading (about 1 MB, from a scan of the whole tree) in the checkout's
#:   ``.jarvis``, written from a worker thread that outlives the test which
#:   started it. One cache for the session: a cache per test would repeat the
#:   scan in every test that draws a cockpit.
#: * ``JARVIS_OV_WORKSPACE_REDIRECT`` -- every reader that asks
#:   ``backend.core.state_dirs`` for "the workspace" and names no checkout
#:   (``workspace_dir()``, ``checkout_path()``) means the working folder: the
#:   checkout the tests run from. Its state is kept in the session's folder
#:   here, and in each test's own by ``_isolate_jarvis_state_vfs``. A test
#:   that changes its working folder is not moved.
_HERMETIC_STATE = {
    "JARVIS_ENV_FILE": _empty_env_file,
    "JARVIS_POSTURE_DIR": _empty_posture_dir,
    "JARVIS_SESSION_LOG_DIR": _empty_sessions_dir,
    "JARVIS_FASTEMBED_CACHE_DIR": _empty_weight_cache,
    "HF_HUB_OFFLINE": _offline_model_hub,
    "JARVIS_PROGRESS_BOARD_CACHE_PATH": _progress_board_cache,
    _WORKSPACE_REDIRECT: _checkout_kept_in,
}
#: The seams THIS session declared. An outer setting wins (a run that
#: deliberately tests against real state) and is then left untouched.
_OWNED_STATE: dict = {}


def _declare_hermetic_state(config) -> None:
    """Point every state seam at a directory this session owns. Runs in
    ``pytest_configure``, before collection, so even an import-time read
    sees it. NEVER blocks a session."""
    try:
        import tempfile
        root = Path(tempfile.mkdtemp(prefix="jarvis-test-state-"))
        for knob, build in _HERMETIC_STATE.items():
            if os.environ.get(knob, "").strip():
                continue
            path = build(root)
            os.environ[knob] = str(path)
            _OWNED_STATE[knob] = path
        # Every variable whose default is a `.jarvis` path, for the WHOLE
        # session as well as per test (_isolate_jarvis_state_vfs): a worker
        # thread that outlives its test, and anything read while tests are
        # imported, ran after or before the per-test folder existed and fell
        # back to the default -- the checkout's own state (2026-12-03:
        # lesson_memory's recorder thread wrote <repo>/.jarvis/failure_mode_memory
        # "outside any test").
        for knob, default in _state_vars().items():
            if os.environ.get(knob, "").strip():
                continue
            path = root / "session_vfs" / _hermetic.kept_tail(default)
            os.environ[knob] = str(path)
            _OWNED_STATE[knob] = path
    except Exception:  # noqa: BLE001 — never block a session over this
        pass


@pytest.fixture(autouse=True)
def _every_oracle_a_test_builds_is_released():
    """An Oracle's store is a NON-daemon thread until it is closed. A test
    that builds one and does not release it left that thread running, and
    after the last test the interpreter waited on it forever: the file never
    exited (``test_oracle_cache_atomic``, ``test_oracle_cache_symmetry`` and
    others hung every run that included them). The Oracle keeps a register of
    the live ones (``oracle.live_oracles``); whatever a test left is released
    here. Costs nothing for a test that never imported the Oracle."""
    yield
    module = sys.modules.get("backend.core.ouroboros.oracle")
    if module is None or not module.live_oracles():
        return
    loop = asyncio.new_event_loop()                  # its own: the test's loop is not ours to run
    try:
        loop.run_until_complete(module.release_all())
    finally:
        loop.close()


def release_shared_embedder_client() -> None:
    """Close this process's embedder client, if a test made one, and forget it."""
    module = sys.modules.get("backend.core.embedder.shared")
    left = getattr(module, "_client", None)
    if left is not None:
        module._client = None
        left.close()


@pytest.fixture(autouse=True)
def _the_shared_embedder_client_is_released():
    """The client keeps a thread from its first question on. A test that asked
    for vectors left it running, and a later test that counts the embedder's
    threads failed for it. Costs nothing where nobody asked."""
    yield
    release_shared_embedder_client()


@pytest.fixture(autouse=True)
def _a_declared_host(request):
    """Every test sees a declared calm host at the local-model admission's
    live readers (tests/host_guard.py): no outcome depends on how loaded the
    Mac running the suite is. ``@pytest.mark.live_host("memory" |
    "contention")`` or ``JARVIS_LIVE_HOST_TESTS=1`` keeps the real ones.

    Its OWN patch context, not the test's ``monkeypatch``: requesting that
    shared fixture from an autouse one moved its teardown after every other
    fixture's, so a test's own patch (a clock, say) was still in place while
    they tore down."""
    from tests import host_guard

    with pytest.MonkeyPatch.context() as patches:
        host_guard.pin(patches, host_guard.live_dimensions(request.node))
        yield


@pytest.fixture(autouse=True)
def _no_tainted_field_left_by_another_test():
    """Tainted fields outlive a turn by design (backend/core/tainted_fields.py),
    so one test's must not reach the next. Only if the module is loaded."""
    yield
    mod = sys.modules.get("backend.core.tainted_fields")
    if mod is not None:
        mod.reset_for_tests()


@pytest.fixture(autouse=True)
def _no_shutdown_asked_for_by_another_test():
    """The request to end is one flag for the whole process. A test that
    drives the harness's signal handler leaves it set, and then every later
    operation, cooldown and wait in the run ends at once."""
    yield
    shutdown = sys.modules.get("backend.core.ouroboros.governance.cooperative_shutdown")
    if shutdown is not None:
        shutdown.reset()


@pytest.fixture(autouse=True)
def _no_cache_floor_learned_from_another_test():
    """What size of prompt prefix a provider caches is learned from what its
    answers report (``dw_cache_economics.CacheFloorLearner``). A stand-in
    provider reports no cache at all, and one test's stand-in would teach the
    next test's that nothing is cached. Only the learner already loaded is
    cleared: this imports nothing."""
    yield
    mod = sys.modules.get("backend.core.ouroboros.governance.dw_cache_economics")
    if mod is not None and getattr(mod, "_FLOOR", None) is not None:
        mod.reset_cache_floor_learner()


@pytest.fixture(autouse=True)
def _hermetic_memory_pressure(monkeypatch):
    """No test reads the host's memory pressure through a lease watch
    (backend/core/lease_watch.py): its one reading, ``memory_rank``, is pinned
    to the gate's OK level, so a busy test machine at CRITICAL can never
    preempt a test's Sight streams. A test that drives pressure patches
    ``memory_rank`` itself (its patch comes later and wins); the real reader
    stays reachable as ``memory_rank.real``. The module is stdlib-only at
    import, so loading it here costs nothing."""
    from backend.core import lease_watch

    real = getattr(lease_watch.memory_rank, "real", lease_watch.memory_rank)

    def pinned_ok() -> int:
        from backend.core.ouroboros.governance import memory_pressure_gate as mpg
        return mpg._LEVEL_RANK[mpg.PressureLevel.OK]
    pinned_ok.real = real  # type: ignore[attr-defined]
    monkeypatch.setattr(lease_watch, "memory_rank", pinned_ok)
    yield


@pytest.fixture(autouse=True)
def _hermetic_posture(request, monkeypatch):
    """Each test gets its OWN posture directory and a fresh posture store
    singleton, so a test that records a posture cannot be read by the next.
    Only when this session owns the seam."""
    base = _OWNED_STATE.get("JARVIS_POSTURE_DIR")
    if base is None:
        yield
        return
    import hashlib
    digest = hashlib.sha256(request.node.nodeid.encode("utf-8", "replace")).hexdigest()[:16]
    monkeypatch.setenv("JARVIS_POSTURE_DIR", str(Path(base) / digest))
    _reset_posture_singleton()
    yield
    _reset_posture_singleton()


def _reset_posture_singleton() -> None:
    """Only if the module is already loaded -- never import it for this."""
    mod = sys.modules.get("backend.core.ouroboros.governance.posture_observer")
    reset = getattr(mod, "reset_default_store", None) if mod is not None else None
    if callable(reset):
        try:
            reset()
        except Exception:  # noqa: BLE001
            pass


def pytest_configure(config):
    """Configure pytest with custom settings."""
    # Arm the live-state tripwire ONCE, at the top of the session. An audit
    # hook cannot be removed, so it must not be installed per-test.
    _arm_live_state_guard(Path(__file__).resolve().parents[1])
    _QUIET.install()
    # No test starts a process that acts on the operator's desktop
    # (tests/desktop_guard.py owns the rule; pytest_runtest_makereport fails
    # the test that tried).
    from tests import desktop_guard
    desktop_guard.install()
    # ...nor reaches a paid model provider (tests/network_guard.py; JARVIS_LIVE_TESTS=1 opts in).
    from tests import network_guard
    network_guard.install()
    _declare_hermetic_state(config)
    # Markers are declared in pytest.ini, the one registry
    # (tests/test_collection_integrity.py).


def _apply_path_markers(items):
    """Path-derived markers (`unit`, `vision`, `slow`, ...).

    WAS a `pytest_collection_modifyitems` hook and therefore DEAD: a second
    definition of that name later in this module rebound it at import time,
    so Python kept only the last one and pytest never saw this body. Every
    path marker below has been silently absent -- `-m unit` selected nothing.
    Now a named helper called from the single composed hook, which is the
    only arrangement in which adding a third concern cannot delete a second."""
    # Add markers based on test location
    for item in items:
        # Add markers based on path
        test_path = str(item.fspath)

        if "/unit/" in test_path:
            item.add_marker(pytest.mark.unit)
        if "/integration/" in test_path:
            item.add_marker(pytest.mark.integration)
        if "/functional/" in test_path:
            item.add_marker(pytest.mark.functional)
        if "/performance/" in test_path:
            item.add_marker(pytest.mark.performance)
            item.add_marker(pytest.mark.slow)
        if "/e2e/" in test_path:
            item.add_marker(pytest.mark.e2e)
            item.add_marker(pytest.mark.slow)

        # Component markers
        if "/vision/" in test_path:
            item.add_marker(pytest.mark.vision)
        if "/voice/" in test_path:
            item.add_marker(pytest.mark.voice)
        if "/backend/" in test_path:
            item.add_marker(pytest.mark.backend)


def pytest_report_header(config):
    """Add custom header to pytest report."""
    return [
        "JARVIS AI Agent Test Suite",
        f"Project Root: {project_root}",
    ]


def _report_live_state_writes(terminalreporter) -> None:
    """Name every change to live state the session made or tried, and by
    which test (tests/hermetic_state.py). NEVER raises.

    Reported rather than merely counted, for the same reason the skip summary
    below exists: a leak nobody can see is how `chat_spend.json` reached
    `spent_usd: 1.0` across six runs, and how two parity tests' rejected
    approvals sat in the operator's `/memory` for five months.
    """
    try:
        if _QUIET.tried:
            terminalreporter.write_sep("=", "SPEECH REFUSED TO TESTS")
            for said in dict.fromkeys(s.said() for s in _QUIET.tried):
                terminalreporter.write_line(f"  {said}")
        watch = _LIVE_STATE.get("session")
        seen = watch.lines() if watch is not None else []
        if not seen:
            return
        refused = watch.guard.strict
        terminalreporter.write_sep("=", "LIVE STATE " + ("REFUSED TO TESTS" if refused else "WRITTEN BY TESTS"))
        for line in seen:
            terminalreporter.write_line(f"  {line}")
        if not refused:
            terminalreporter.write_line(
                f"  {_hermetic.MODE_ENV}=report: recorded only. Unset it to refuse these and fail their tests.")
    except Exception:  # noqa: BLE001 — a report must never break the summary
        pass


def _report_env_leaks(terminalreporter) -> None:
    """Name every test that changed ``os.environ`` outside ``monkeypatch``.
    The change was undone by ``_hermetic_environ``; this says who made it, so
    the writer can be fixed rather than merely contained. NEVER raises."""
    try:
        if not _ENV_LEAKS:
            return
        terminalreporter.write_sep("=", "ENVIRONMENT CHANGED BY TESTS (restored)")
        for nodeid, keys in sorted(_ENV_LEAKS.items()):
            terminalreporter.write_line(f"  {nodeid}: {', '.join(sorted(keys)[:8])}"
                                        + (" …" if len(keys) > 8 else ""))
    except Exception:  # noqa: BLE001 — a report must never break the summary
        pass


def _live_state_verdict(session) -> None:
    """A change to live state that no test can be failed for -- tried while
    tests were imported or collected, or made by another process between
    tests -- fails the SESSION (tests/hermetic_state.py). NEVER raises."""
    try:
        watch = _LIVE_STATE.get("session")
        if watch is None:
            return
        if watch.finish() and session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    except Exception as exc:  # noqa: BLE001
        print(f"[conftest] live-state verdict: {type(exc).__name__}: {exc}", file=sys.stderr)
    try:
        if _QUIET.unowned() and session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    except Exception as exc:  # noqa: BLE001
        print(f"[conftest] live-state verdict: {type(exc).__name__}: {exc}", file=sys.stderr)


def pytest_sessionfinish(session, exitstatus):
    """Close the process-wide stores this run opened, as the kernel does at
    its shutdown: the one list, ``backend.core.process_stores`` (which the
    process would also close at interpreter shutdown; here it is done while
    the session can still report what did not close).

    Each store holds a worker thread -- an aiosqlite connection is a
    non-daemon thread -- that keeps the interpreter alive at exit until it is
    closed (2026-11-14: 28 minutes after tests/audio/test_mac_audio_link.py;
    2026-11-19: every run of tests/voice/test_asr_context.py). Only stores
    whose modules this run loaded are touched: closing never imports one."""
    import asyncio as _asyncio
    import sys as _sys

    _live_state_verdict(session)
    try:
        from backend.core.process_stores import close_process_stores
        results = _asyncio.run(close_process_stores())
    except Exception as exc:  # noqa: BLE001
        print(f"[conftest] closing process-wide stores: {type(exc).__name__}: {exc}", file=_sys.stderr)
        return
    for name, outcome in results.items():
        if outcome not in ("closed", "not open"):
            print(f"[conftest] {name}: {outcome}", file=_sys.stderr)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """Say out loud when the terminal-dependent suite did not run.

    Thirty-one tests — the whole proof that the cockpit answers a keystroke —
    skip when ``pty.openpty()`` raises, which it does in every sandboxed or
    containerised runner. The run then reports green, and the cockpit's
    interactive behaviour gets described as "never verified" while a suite
    proving it sits in the repository passing in 80 seconds on any machine
    with a terminal.

    A skip is an honest answer. A skip nobody can see is not, and this repo has
    already paid for that once: a suite that cannot collect reports no
    failures. So the summary states the count, the consequence, and the way to
    make it fatal.
    """
    # FIRST — the PTY summary below returns early in the common case, and a
    # leak report that only prints when a terminal was missing is a leak
    # report nobody reads.
    _report_live_state_writes(terminalreporter)
    _report_env_leaks(terminalreporter)
    _report_isolation_events(terminalreporter)
    _report_native_products(terminalreporter)
    _report_desktop_refusals(terminalreporter)

    try:
        from tests.pty_gate import (
            DISABLE_ENV_VAR, REQUIRED_ENV_VAR, SKIPPED, UNDECIDABLE,
            automark_enabled,
        )
    except Exception:  # noqa: BLE001 — a reporting aid must never break a run
        return

    write = terminalreporter.write_line

    # A DISARMED detector is louder than a skip, because a skip at least
    # names itself. If automarking is off, every terminal-driving test in the
    # repository is ungated and the run says nothing about it -- which is the
    # precise state this whole mechanism exists to make impossible.
    if not automark_enabled():
        write("")
        write(f"⚠️  pty auto-detection is DISABLED ({DISABLE_ENV_VAR}) — "
              f"terminal-driving tests are UNGATED.", yellow=True, bold=True)

    # "We could not read the file" is not "the file needs no terminal".
    # Reported separately from skips so an unreadable path can never be
    # mistaken for a clean verdict.
    if UNDECIDABLE:
        write("")
        write(f"⚠️  {len(UNDECIDABLE)} file(s) could not be inspected for pty "
              f"affinity — gating status UNKNOWN, not clear.",
              yellow=True, bold=True)
        for path, why in sorted(set(UNDECIDABLE))[:10]:
            write(f"   {path}: {why}", yellow=True)

    if not SKIPPED:
        return
    write("")
    write(f"⚠️  {len(SKIPPED)} terminal-dependent test(s) DID NOT RUN — "
          f"no pseudo-terminal was available.", yellow=True, bold=True)
    write("   The cockpit's interactive behaviour is UNPROVEN by this run: "
          "keybindings, mouse", yellow=True)
    write("   negotiation, alt-screen handling and the slash palette were all "
          "skipped, not passed.", yellow=True)
    write(f"   Make this fatal where a terminal is expected:  "
          f"{REQUIRED_ENV_VAR}=1", yellow=True)
    reasons = {reason for _, reason in SKIPPED}
    for reason in sorted(reasons):
        write(f"   cause: {reason}", yellow=True)
    write("")


@pytest.fixture(autouse=True)
def _isolate_fsm_checkpoint_dir(tmp_path, monkeypatch):
    """Point the FSM suspend/resume checkpoint ledger at a per-test tmp dir.

    The REAL ``.ouroboros/checkpoints`` (the CWD-relative default) can hold
    live PENDING checkpoints between soak windows; any test that starts an
    intake router would otherwise hydrate + CONSUME them (``mark_resumed``
    deletes the file) and re-inject heavy resume ops into the test's router --
    the exact contamination that ate window-2's pending checkpoints and hung
    the intake suite on 2026-07-01. Tests that need a specific dir still
    override via their own ``monkeypatch.setenv`` (applied after this
    autouse fixture).
    """
    monkeypatch.setenv(
        "JARVIS_CHECKPOINT_DIR", str(tmp_path / "_fsm_checkpoints"),
    )
    # Same isolation for the cross-run latency-physics ledger (Amnesia Cure):
    # tests must never read/poison the repo's real measured physics.
    monkeypatch.setenv(
        "JARVIS_LATENCY_LEDGER_PATH", str(tmp_path / "_latency_physics.json"),
    )


@pytest.fixture(autouse=True)
async def _cancel_pending_async_tasks():
    """
    Cancel any tasks left pending after each async test completes.

    Prevents tests that spawn background asyncio tasks (audio capture,
    socket listeners, etc.) from hanging the process indefinitely.
    This is the structural fix for zombie pytest processes.
    """
    yield
    # Root-cause of the intermittent ``Task ... is bound to a different event
    # loop`` flake in the VALIDATE/VERIFY scoped runner: under ``asyncio_mode =
    # auto`` pytest-asyncio runs each test in its OWN loop, but the deprecated
    # ``asyncio.get_event_loop()`` can return a DIFFERENT (stale/default) loop
    # than the one actually running this teardown. Gathering tasks bound to that
    # other loop from inside the running loop then raises cross-loop — which, in
    # a teardown, wedges pytest until the runner's timeout fires (empty JSON
    # report → ``validation failed``). ``get_running_loop()`` is the canonical,
    # always-correct answer inside a coroutine; the guard keeps a teardown edge
    # (no running loop) from ever failing an otherwise-green test.
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    tasks = [
        t for t in asyncio.all_tasks(loop)
        if not t.done() and t is not asyncio.current_task()
    ]
    if tasks:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture(autouse=True)
def _isolate_durable_sensor_state(tmp_path, monkeypatch):
    """Keep test runs out of the operator's real ``.jarvis/`` state.

    The voice-intent WAL is durable, it lives under `.ouroboros/intents/`, and
    `unfinished()` is a replay queue -- so a test run against the real path
    could hand the operator's next boot a queue of synthetic commands to
    resume. (``CUExecutionSensor``'s journal was the first such hazard: a full
    run wrote 29KB of synthetic failures into the operator's
    `.jarvis/cu_failure_journal.jsonl`. That sensor and its journal are gone:
    the hands' sense reads the kernel's structure-only ledger.)

    Fixed HERE rather than in the module: a production module that behaves
    differently under pytest is the kind of shortcut that makes green
    meaningless. Test isolation is the test layer's job. PER TEST, not per
    session: durable state is reset on the same cadence as what it belongs to.
    """
    monkeypatch.setenv(
        "JARVIS_INTENT_JOURNAL_PATH",
        str(tmp_path / "intents" / "journal.jsonl"),
    )
    yield


# ---------------------------------------------------------------------------
# Global state VFS — tests must never touch the operator's live `.jarvis/`
# ---------------------------------------------------------------------------
#
# The fixture above is the right idea enumerated twice by hand, and the hazard
# it names kept recurring in state it did not cover. Two instances found on
# 2026-08-08 alone:
#
#   * `.jarvis/chat_spend.json` — the chat cost breaker's REAL ledger. Six
#     suite runs drove it to `spent_usd: 1.0, trips: 6`; the breaker then
#     correctly fail-closed and two tests started failing in a way that read
#     exactly like a Claude wiring bug. Pointing `JARVIS_CHAT_SPEND_LEDGER` at
#     a temp file → 51/51 green.
#   * `.jarvis/provider_liquidity.json` — carried `recorded_unix: 1010.0`
#     (→ 1969-12-31) and `tokens_remaining: 5000000`, the exact fixture pair
#     from `test_header_refresh_never_clears_quota_state`, left by a run
#     predating that test's isolation. It silently poisoned every reset-horizon
#     subtraction that read it, and cost a wrong root-cause diagnosis
#     ("monotonic/epoch mismatch") before the residue was identified.
#
# So this is DISCOVERED, not listed — the same discipline the module docstring
# already states for root-test collection: "The rule is computed, not a
# hand-maintained denylist, so it stays correct as files are added or gutted."

#: Bounded scan roots. A full sweep of backend/ is ~23k files; state lives in
#: these. Bounded for speed, not correctness — the audit tripwire below is what
#: makes coverage gaps loud rather than silent.
_STATE_SCAN_ROOTS = ("backend/core/ouroboros", "backend/core/secret_manager.py")

#: Seed set — vars the regex CANNOT find, because their `.jarvis` default is a
#: module constant rather than a literal inside `environ.get(...)`:
#:
#:     _DEFAULT_LEDGER = ".jarvis/chat_spend.json"
#:     ...
#:     explicit = os.environ.get(LEDGER_PATH_ENV_VAR, "")     # <- regex misses
#:
#: Verified empirically, not guessed: with discovery alone,
#: `test_chat_repl_claude_executor` still read the operator's real
#: `chat_spend.json` (`spent_usd: 1.0, trips: 6`) and two tests failed in a way
#: that reads exactly like a Claude wiring bug.
#:
#: A seed alongside discovery is the same shape FlagRegistry uses (52 curated
#: entries against a discovered universe). The seed is for what discovery
#: provably cannot reach — NOT a substitute for it.
_STATE_VAR_SEED = {
    "JARVIS_CHAT_SPEND_LEDGER": ".jarvis/chat_spend.json",
    "JARVIS_PROVIDER_LIQUIDITY_PATH": ".jarvis/provider_liquidity.json",
    # Resolved beside the learning database (``voiceprint_ledger.voiceprint_dir``),
    # not a `.jarvis` literal. It holds the operator's voiceprint ledger and
    # the impostor inbox: a test that boots the voice authority (the Mac voice
    # loop's ``install`` does) would otherwise read the live ledger and
    # consume a batch the operator queued.
    "JARVIS_VOICEPRINT_DIR": ".jarvis/voiceprint",
    # What JARVIS remembers across sessions (backend.core.voice_memory): every
    # command a test runs through the processor would be kept in it.
    "JARVIS_VOICE_MEMORY_PATH": ".jarvis/voice_memory/memory.db",
    # The provider response cache's default is a tuple of path parts, not a
    # literal inside environ.get: a test that generated wrote the checkout's
    # cache, and a later run was served that answer (2026-12-03).
    "JARVIS_PROVIDER_CACHE_PATH": ".jarvis/provider_response_cache/trajectories.jsonl",
    # A default held in a constant written over several lines.
    "JARVIS_AUTOBIOGRAPHY_LEDGER_PATH": ".jarvis/adversarial_autobiography_ledger.jsonl",
    # A variable whose NAME is composed (prefix + "_LEDGER_PATH").
    "JARVIS_KAREN_VOICE_LEDGER_PATH": ".jarvis/karen_voice_lane.json",
    # A default handed to a helper (_env_path(name, default=...)).
    "JARVIS_TOPOLOGY_SENTINEL_STATE_DIR": ".jarvis",
    # Defaults built by a function from the checkout's root.
    "JARVIS_CAUSAL_WAL_PATH": ".jarvis/causal_graph_wal.jsonl",
    "JARVIS_CAUSAL_SNAPSHOT_PATH": ".jarvis/causal_graph_snapshot.json",
    # Not a default at all: with the variable unset, dumps go to
    # <working folder>/.ouroboros/parse_failures whenever that folder exists
    # -- and a checkout's always does (it holds tracked files).
    "JARVIS_PARSE_FAILURE_DUMP_DIR": ".ouroboros/parse_failures",
}


_STATE_VARS: "Optional[dict]" = None


def _state_vars() -> dict:
    """Every ``JARVIS_*`` env var whose DEFAULT names a `.jarvis` path.

    Computed once per session by reading source — never executed, so a scan
    cannot itself trigger a write.
    """
    global _STATE_VARS
    if _STATE_VARS is not None:
        return _STATE_VARS
    found: dict = dict(_STATE_VAR_SEED)
    try:
        found = _hermetic.scanned_state_defaults(Path(__file__).resolve().parents[1], _STATE_SCAN_ROOTS, found)
    except Exception:  # noqa: BLE001 — discovery must never break collection
        pass
    _STATE_VARS = found
    return found


@pytest.fixture(scope="session")
def _discovered_state_vars():
    return _state_vars()


@pytest.fixture(autouse=True)
def _no_real_betterdisplay_launch(monkeypatch):
    """No test can start the operator's BetterDisplay (starting it restores
    its virtual screens on the live Mac): the bundle id it would be launched
    by names no app, so an accidental launch fails. A test of the launch
    path fakes the process runner.

    Nor can one leave anything behind that acts on the operator's displays:
    a manager in a test starts no process holding the real ``set
    -connected=off`` (``PhantomHardwareManager._hold_for_owner`` -- it would
    run when pytest exits), and a keeper moves no display through
    CoreGraphics (``user_screens``). A test of either switches it on and
    passes its own spawner or placer."""
    monkeypatch.setenv("JARVIS_BETTERDISPLAY_BUNDLE_ID", "invalid.jarvis-tests.betterdisplay")
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_LEAVES_WITH_JARVIS", "false")
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_KEEP_APART", "false")


@pytest.fixture(autouse=True)
def _no_real_pointer_worker(monkeypatch):
    """No test reaches the real CGEvent worker through the cursor-free seam
    (``backend.core.cursor_free``): it reads the operator's live windows and
    posts clicks to their apps. Unnamed, the seam's worker here refuses
    everything; a test of the seam passes its own ``actuator``."""
    from backend.core import cursor_free

    class _NoDesktop:
        async def request(self, cmd, **_kw):
            return {"ok": False, "error": "tests have no desktop worker"}
    monkeypatch.setattr(cursor_free, "_default_worker", lambda: _NoDesktop())


@pytest.fixture(autouse=True)
def _no_shutdown_deadline(monkeypatch):
    """No test arms the process's shutdown deadline (``backend.core.
    shutdown_deadline``): armed, it ends the process -- pytest -- when it
    passes. A test of it builds its own :class:`Deadline` with its own end."""
    monkeypatch.setenv("JARVIS_SHUTDOWN_DEADLINE_ENABLED", "false")


@pytest.fixture(autouse=True)
def _no_real_model_in_the_plan_audit(monkeypatch):
    """No test reaches a real model through the plan audit
    (``backend.core.intent_audit``: every plan with a step that acts is
    judged before it runs). Its brain is a stand-in that judges every step a
    local change that reaches no one -- so a test of routing is not made to
    wait on an approval nobody gives (and costs nothing the user already
    has: ``intent_audit.DATA_IMPACTS``). A test of what ASKS injects its own
    auditor or brain."""
    import types

    from backend.core import intent_audit

    async def judged_local(messages, tools, **_call):    # the brain's whole signature (temperature, ...)
        listing = str(messages[-1].get("content") or "")
        count = sum(1 for line in listing.splitlines() if re.match(r"^\d+\. ", line))
        steps = [{"index": i, "effect": intent_audit.CHANGES_LOCAL, "data_impact": intent_audit.IMPACT_NONE,
                  "reason": "test stand-in"} for i in range(count)]
        call = types.SimpleNamespace(name=intent_audit.TOOL, parsed_arguments=lambda: {"steps": steps})
        return types.SimpleNamespace(tool_calls=[call])
    monkeypatch.setattr(intent_audit, "_default_brain", judged_local)


@pytest.fixture(autouse=True)
def _no_real_contacts(monkeypatch):
    """No test reads the operator's address book. The Contacts directory
    every recipient of a message is resolved against before anyone is asked
    (``recipient_resolution._directory``) is EMPTY here; a test of resolution
    sets the people it means (``tests.core.test_recipient_resolution``
    ``directory``). Patched there, not on ``backend.system.contact_resolver``:
    importing ``backend.system`` brings in its whole package (transformers
    among it) for every test."""
    from backend.core import recipient_resolution

    async def nobody():
        return ()
    monkeypatch.setattr(recipient_resolution, "_directory", nobody)


@pytest.fixture(autouse=True)
def _no_real_yabai(monkeypatch):
    """No test reaches the operator's yabai, and none restarts it. Every
    ``yabai -m`` message goes over its socket (backend.core.desktop_truth), so
    a test that stands in a process for yabai would otherwise read the live
    desktop (2026-11-15: an app_library test answered from the real window
    list); and an unanswered socket makes the truth restart yabai's service
    after a few reads -- which re-tiles the operator's windows. The socket here
    names nothing; a test of yabai passes its own (tests.core.test_desktop_truth
    FakeYabai, ``JARVIS_YABAI_SOCKET``) or its own ``ask``."""
    from backend.core import desktop_truth, yabai_service

    async def no_restart() -> bool:
        return False

    async def launchd_not_asked():
        return None
    monkeypatch.setenv("JARVIS_YABAI_SOCKET", "/var/empty/jarvis-tests-have-no-yabai.socket")
    monkeypatch.setattr(desktop_truth, "_restart_yabai_service", no_restart)
    # Nor is the operator's launchd asked about yabai's service (a test of
    # that passes its own answer: tests/core/test_yabai_service.py).
    monkeypatch.setattr(yabai_service, "service_loaded", launchd_not_asked)
    desktop_truth.reset_for_tests()
    yabai_service.reset_for_tests()
    yield
    desktop_truth.reset_for_tests()
    yabai_service.reset_for_tests()


@pytest.fixture(autouse=True)
def _no_real_desktop_watcher(monkeypatch):
    """No test starts the real desktop watcher process (backend.core.
    desktop_watch: it watches the operator's live desktop) -- the
    system event monitor and SAI each start it when they run.
    A test of the watch passes its own ``spawn`` (a stand-in process)."""
    monkeypatch.setenv("JARVIS_DESKTOP_WATCH_ENABLED", "false")
    for name in ("backend.core.ambient_context", "backend.core.ghost_guard", "backend.core.desktop_watch"):
        mod = sys.modules.get(name)
        if mod is not None:
            mod.reset_for_tests()
    yield
    for name in ("backend.core.ambient_context", "backend.core.ghost_guard", "backend.core.desktop_watch"):
        mod = sys.modules.get(name)
        if mod is not None:
            mod.reset_for_tests()


@pytest.fixture(autouse=True)
def _quiet_voice_surface():
    """Every test starts with nobody speaking (``voice_activity``: the voice
    surface's state is process-wide). A state left "hearing" or "speaking" by
    one test made the next one's narrator wait for a silence that only the
    state's staleness ended."""
    from backend.core import voice_activity

    voice_activity.reset()
    yield
    voice_activity.reset()


@pytest.fixture(autouse=True)
def _no_real_world_state(monkeypatch):
    """No test reads whether the operator's screen is locked. The world
    state's lock probe (``world_state._probe_screen_locked``) asks CGSession,
    then System Events through ``osascript`` (2026-11-17: two voice-router
    tests did, tests/desktop_guard.py); here it cannot tell, which is UNKNOWN:
    an unobservable world, which satisfies nothing and refutes nothing. A
    test of the world state registers its own probes."""
    from backend.system_control import world_state

    def cannot_tell():
        return None
    monkeypatch.setattr(world_state, "_probe_screen_locked", cannot_tell)
    world_state.reset_world_state()
    yield
    world_state.reset_world_state()


@pytest.fixture(autouse=True)
def _voiceprint_anchor_in_memory(monkeypatch):
    """The voiceprint ledger's anchor is the operator's Keychain and Secure
    Enclave (``voiceprint_anchor``). No test reaches either: every test's
    anchor is process memory, forgotten after it -- unless the test chose a
    backend itself."""
    if not os.environ.get("JARVIS_VOICEPRINT_ANCHOR"):
        monkeypatch.setenv("JARVIS_VOICEPRINT_ANCHOR", "memory")
    yield
    mod = sys.modules.get("backend.voice_unlock.voiceprint_anchor")
    if mod is not None:
        mod.reset_memory_anchor()


@pytest.fixture(autouse=True)
def _isolate_jarvis_state_vfs(tmp_path, monkeypatch, _discovered_state_vars):
    """Redirect every discovered state path into an ephemeral per-test VFS.

    PER TEST, matching the cadence of the singletons this state belongs to —
    a session-scoped dir was already tried for the CU journal above and was not
    enough, because durable state has to reset when its owner does.

    A test that sets one of these itself still wins: `monkeypatch` applies in
    fixture order and module-level fixtures run after this one, so suites that
    deliberately exercise real restarts keep working.
    """
    vfs = tmp_path / "_jarvis_vfs"
    # The folders backend.core.state_dirs names, redirected by its own
    # variables -- in the single-folder shape the operator's machine has, so
    # every path a module builds keeps its tail. Explicit, not discovered:
    # discovery reads literal "~/.jarvis" defaults out of the source, and as
    # modules move onto StateDirs those defaults are gone (2026-11-19: once
    # the last JARVIS_DATA_DIR default was rewritten, tests wrote the
    # operator's real ~/.jarvis).
    _data = vfs / ".jarvis"
    for var, folder in (("JARVIS_DATA_DIR", _data), ("JARVIS_CONFIG_DIR", _data / "config"),
                        ("JARVIS_CACHE_DIR", _data / "cache"), ("JARVIS_MODELS_DIR", _data / "models"),
                        ("JARVIS_RUNTIME_DIR", _data), ("JARVIS_LOG_DIR", _data / "logs")):
        if var not in _OUTER_FOLDERS:   # the session's own folder is replaced by this test's
            monkeypatch.setenv(var, str(folder))
    for var, default in (_discovered_state_vars or {}).items():
        if os.environ.get(var) and (var not in _OWNED_STATE or var in _HERMETIC_STATE):
            continue                     # an explicit outer setting wins, and a seam with its own fixture
        monkeypatch.setenv(var, str(vfs / _hermetic.kept_tail(default)))
    if _WORKSPACE_REDIRECT in _OWNED_STATE:          # the session's own declaration, not an outer one
        monkeypatch.setenv(_WORKSPACE_REDIRECT, _checkout_kept_in(vfs))
    # The layout (backend.core.state_dirs) is decided once per process; in a
    # test it is decided again from THIS test's folders, and forgotten after.
    _layout = sys.modules.get("backend.core.state_dirs")
    if _layout is not None:
        _layout.reset_for_tests()
    yield
    _layout = sys.modules.get("backend.core.state_dirs")
    if _layout is not None:
        _layout.reset_for_tests()


# -- no test changes live state (tests/hermetic_state.py) --------------------------------
#
# The redirects above give a test folders of its own for every path they can
# FIND. What they cannot find -- a path built from the working folder or the
# checkout's root, with no variable -- is refused where it is written, and
# the test that tried fails. Fail-closed since 2026-12-03: for four months
# this only reported (and only an ``open()`` of an absolute path), and in
# that time two parity tests' rejected approvals reached the operator's
# ``/memory`` and a cached provider answer reached a later run.

#: How far below the checkout's live folders another process's changes are
#: looked for -- around each test, and over the session -- and at most how
#: many entries (a level that would pass the limit is left out whole).
_TEST_SNAPSHOT_DEPTH, _SESSION_SNAPSHOT_DEPTH, _SNAPSHOT_LIMIT = 2, 4, 4000
#: session: tests/hermetic_state.Session, once armed.
_LIVE_STATE: dict = {"session": None}


def _live_state_allowed(repo_root: Path, main: "Optional[Path]") -> list:
    """What a test run may change under a live root, each with its reason.
    There is no pattern here and no way for a test to add to it."""
    from tests import ouroboros_pytest_plugin as _results_plugin   # loaded by pytest_plugins, above
    allowed = [
        # backend.core.native_build: products are built from the tree's
        # sources by this machine's toolchain and kept by content; a session
        # that isolated them would rebuild a daemon the machine already has
        # (about ten minutes each). See the top of this file.
        _hermetic.Allowed(os.environ.get("JARVIS_NATIVE_CACHE_DIR")
                          or str(Path.home() / ".jarvis" / "cache" / "native-products"),
                          "the native-product cache is shared by design"),
        # Importing a module the interpreter has not compiled yet writes its
        # bytecode beside it; where the interpreter itself lives under a live
        # root (the Body's venv does), that is the interpreter, not a test.
        _hermetic.Allowed(sys.prefix, "the interpreter's own bytecode cache"),
    ]
    # What each governance source file says, kept by content (see the top of
    # this file). Allowed to that module's own code alone: nothing else in a
    # test may write there.
    if os.environ.get("JARVIS_SOURCE_FACTS_CACHE_DIR"):
        allowed.append(_hermetic.Allowed(
            os.environ["JARVIS_SOURCE_FACTS_CACHE_DIR"], "the source-fact cache is shared by design",
            by=str(repo_root / "backend/core/ouroboros/governance/meta/source_facts.py")))
    # tests/ouroboros_pytest_plugin.py: every session ends by writing the
    # results file O+V's TestFailureSensor reads, through a temporary file
    # beside it. That is the session's own report, not a test's write -- so it
    # is allowed to that file's code alone; and a pytest session a test
    # starts in this checkout writes the same file from its own process.
    allowed.append(_hermetic.Allowed(str(repo_root / ".jarvis"), "the session's own results file",
                                     by=str(_results_plugin.__file__)))
    for name in (_results_plugin._RESULTS_FILENAME, _results_plugin._STAGING_DIRNAME):
        allowed.append(_hermetic.Allowed(str(repo_root / ".jarvis" / name),
                                         "the results file of another pytest session in this checkout, "
                                         "or of one a test started", external_only=True))
    # The example plugins are tracked files under .ouroboros/plugins; importing
    # one writes its bytecode beside it. Allowed to the import system alone.
    allowed.append(_hermetic.Allowed(str(repo_root / ".ouroboros" / "plugins"),
                                     "bytecode of the tracked example plugins, written by the import system",
                                     by="<frozen importlib._bootstrap_external>"))
    for checkout in (repo_root, main):
        if checkout is not None:
            # The operator's grant CLI (commit_authority_cli) writes its
            # ledger here from another terminal while tests run. A test in
            # THIS process is still refused there.
            allowed.append(_hermetic.Allowed(str(Path(checkout) / ".jarvis" / "commit_authority"),
                                             "the operator's grant ledger, written by the grant CLI",
                                             external_only=True))
    return allowed


def _arm_live_state_guard(repo_root: Path) -> None:
    """Arm the guard ONCE, at the top of the session (an audit hook cannot be
    removed, so it is never installed per test). NEVER raises: a guard that
    cannot be armed says so and the session goes on unguarded, loudly."""
    try:
        if _LIVE_STATE["session"] is not None:
            return
        main = _hermetic.main_checkout_of(repo_root)
        allowed = _live_state_allowed(repo_root, main)
        guard = _hermetic.Guard(_hermetic.live_roots(repo_root, main_checkout=main), allowed,
                                strict=_hermetic.mode() == _hermetic.STRICT)
        # Another process is watched for on THIS checkout's folders only: the
        # operator's own programs write ~/.jarvis and the main checkout's.
        _LIVE_STATE["session"] = _hermetic.Session(
            guard, _hermetic.live_roots(repo_root)[:len(_hermetic.REPO_STATE)], allowed,
            test_depth=_TEST_SNAPSHOT_DEPTH, session_depth=_SESSION_SNAPSHOT_DEPTH, limit=_SNAPSHOT_LIMIT)
        guard.install()
    except Exception as exc:  # noqa: BLE001
        print(f"[conftest] the live-state guard could not be armed: {type(exc).__name__}: {exc}", file=sys.stderr)


#: nodeid -> the env keys it added, changed or removed outside monkeypatch.
_ENV_LEAKS: dict = {}


@pytest.fixture(autouse=True)
def _hermetic_environ(request):
    """Every test starts from, and leaves, the same ``os.environ``.

    ``monkeypatch`` undoes only what a test sets THROUGH it. Production code
    under test can write ``os.environ`` directly -- ``.env`` loading with
    ``override=True`` is the case that bit: one test hydrated the operator's
    ``.env`` (``JARVIS_PAID_LANES_ENABLED=false``) and three
    ``test_transport_narration_and_design`` local-tier tests failed only when
    run after it. ``patch.dict`` snapshots the whole mapping and restores it
    exactly on exit (added keys removed, changed and removed keys put back),
    whatever wrote them.

    A change made THROUGH ``monkeypatch`` is legitimate and is not reported
    (monkeypatch is torn down after this fixture, so its keys are still set
    here; they are excluded by the record monkeypatch keeps). Anything else
    that changed is a direct write: recorded in ``_ENV_LEAKS`` and named in
    the terminal summary so the writer can be fixed, not merely contained.
    """
    from unittest import mock
    before = dict(os.environ)
    with mock.patch.dict(os.environ):
        yield
        try:
            after = dict(os.environ)
            # PYTEST_CURRENT_TEST is pytest's own per-phase marker, not a leak.
            changed = {k for k in before.keys() | after.keys()
                       if before.get(k) != after.get(k) and not k.startswith("PYTEST_")}
            mp = request.node.funcargs.get("monkeypatch")
            # monkeypatch's per-key record: (mapping, key, previous value).
            via_mp = {key for (mapping, key, _old) in getattr(mp, "_setitem", ())
                      if mapping is os.environ}
            leaked = changed - via_mp
            if leaked:
                _ENV_LEAKS[request.node.nodeid] = leaked
        except Exception:  # noqa: BLE001 — the restore (patch.dict exit) is what matters
            pass


@pytest.fixture(autouse=True)
def _live_state_tripwire(request):
    """Fail the test that changed, or tried to change, live state
    (tests/hermetic_state.Session.end): in this process -- refused where it
    was tried, and failed here even when the code under test swallowed the
    refusal -- or through a process it started."""
    watch = _LIVE_STATE.get("session")
    spoken = _QUIET.begin(request.node.nodeid)
    began = watch.begin(request.node.nodeid) if watch is not None else None
    try:
        yield
    finally:
        try:
            _QUIET.end(spoken)               # tests/quiet_host.py: the same rule for speech
        finally:
            if watch is not None:
                watch.end(request.node.nodeid, began)


# ===========================================================================
# Git-aware collection boundary
# ===========================================================================
#
# THE ROOT CAUSE. Untracked OS artifacts bleed into the execution
# environment. Finder and iCloud resolve a name collision by appending
# " 2" — producing `tests/functional/vision 2/`, which the repository
# already refuses to track (`.gitignore: * [0-9].*`) but pytest happily
# walked, because pytest reads the FILESYSTEM and git reads the INDEX.
#
# The cost was never noise. A duplicate shares its BASENAME with the
# original, so importing `test_jarvis_vision` became ambiguous and pytest
# errored BOTH copies — the artifact deleted the real file's coverage.
#
# WHY NOT A STRING PATTERN. Two mechanisms were tried and both are
# structurally incapable:
#
#   * `norecursedirs` splits its value on WHITESPACE, so a pattern
#     containing a space is impossible to express — `* [0-9]` parsed as two
#     patterns, and the bare `*` matched every directory, collapsing
#     collection to zero tests.
#   * a regex hook encodes today's artifact spelling. " 2" is Finder's;
#     another tool picks another suffix and the filter silently stops
#     working, in the direction that looks like success.
#
# So the boundary is the INDEX ITSELF. "Is this file part of the
# repository" has exactly one authority, and it is git. That is exact
# rather than heuristic, immune to spaces and to any future artifact
# naming, and it needs no maintenance when the next tool invents a suffix.

_TRACKED_PATHS: "Optional[frozenset]" = None
_TRACKED_ROOT: "Optional[Path]" = None


def _tracked_files(root: "Path") -> "Optional[frozenset]":
    """Every path git tracks, as repo-relative POSIX strings. NEVER raises.

    ONE subprocess per session, cached: the alternative — `git check-ignore`
    per collected path — is thousands of forks across a 50k-test suite.
    NUL-delimited (`-z`) because a path containing a space is the entire
    reason this exists, and a newline-delimited reader would corrupt on the
    first quoted name.

    ``None`` means "git could not answer" — no repository, git absent, a
    timeout. The caller then ABSTAINS and collects everything, because a
    test runner that silently collects nothing because git was unavailable
    is a far worse failure than one that collects an artifact.
    """
    global _TRACKED_PATHS, _TRACKED_ROOT
    if _TRACKED_PATHS is not None and _TRACKED_ROOT == root:
        return _TRACKED_PATHS
    try:
        import subprocess
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=str(root), timeout=60,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
        if out.returncode != 0:
            return None
        names = out.stdout.decode("utf-8", errors="replace").split("\0")
        tracked = frozenset(n for n in names if n)
    except Exception:  # noqa: BLE001 — collection must never die here
        return None
    if not tracked:
        return None
    _TRACKED_PATHS, _TRACKED_ROOT = tracked, root
    return tracked


def pytest_ignore_collect(collection_path=None, path=None, config=None):
    """Refuse anything git does not track. NEVER raises.

    Directories are kept when they CONTAIN a tracked file, so an untracked
    `__pycache__` sibling of real tests cannot prune the tests with it.

    Both parameter spellings are accepted: pytest renamed ``path`` to
    ``collection_path``, and hard-coding one name would disable this hook
    silently on the other version — failing in the direction that looks
    like everything is fine, which is the failure mode this whole hook
    exists to eliminate.
    """
    from pathlib import Path as _P

    target = collection_path if collection_path is not None else path
    if target is None or config is None:
        return None
    try:
        root = _P(str(config.rootpath))
        tracked = _tracked_files(root)
        if tracked is None:
            return None                      # git unavailable → abstain
        # `os.path.relpath` over REALPATHS, not `Path.relative_to`.
        #
        # This checkout exists twice — `JARVIS-AI-Agent.nosync` and a
        # symlinked `JARVIS-AI-Agent` — so `rootpath` and the collected path
        # can resolve through different links. `relative_to` raises on that
        # mismatch, the hook abstains, and every artifact is collected while
        # the code looks correct. `relpath` computes the relation without
        # requiring one to be a textual prefix of the other.
        import os as _os
        p = _P(str(target))
        rel = _os.path.relpath(_os.path.realpath(str(p)),
                               _os.path.realpath(str(root)))
        rel = _P(rel).as_posix()
        if rel.startswith(".."):
            return None                      # genuinely outside the repo
    except Exception:  # noqa: BLE001 — unresolvable
        return None
    if not rel or rel == ".":
        return None
    if p.is_dir():
        prefix = rel + "/"
        return None if any(t.startswith(prefix) for t in tracked) else True
    return None if rel in tracked else True


def _amputate_untracked(config, items):
    """Amputate untracked items after traversal. NEVER raises.

    `pytest_ignore_collect` above is the right hook and its logic is proven
    correct in isolation, but it was observed NOT to fire in this repo —
    plugin hierarchy or pluggy ordering preempts it. Rather than depend on a
    hook that may or may not be invoked, this runs at a point pytest
    guarantees: after the whole tree is walked, with the final item list in
    hand and mutable.

    Belt AND braces, deliberately. The two hooks are not redundant, they fail
    differently: `ignore_collect` prevents an untracked file from ever being
    IMPORTED (which is what stops a basename collision from erroring the real
    file), while this one guarantees nothing untracked EXECUTES even when the
    first hook is bypassed. Keeping only the second would leave the collision
    class open; keeping only the first leaves it dependent on hook wiring.

    Mutates `items` IN PLACE — pytest reads the same list object afterwards,
    so rebinding the name would be silently ignored.
    """
    if not items:
        return
    try:
        from pathlib import Path as _P
        import os as _os

        root = _P(str(config.rootpath))
        tracked = _tracked_files(root)
        if tracked is None:
            return                            # git unavailable → abstain
        real_root = _os.path.realpath(str(root))

        def _is_tracked(item) -> bool:
            try:
                raw = getattr(item, "path", None) or item.fspath
                rel = _os.path.relpath(_os.path.realpath(str(raw)), real_root)
                rel = _P(rel).as_posix()
                # Outside the repo entirely: not this hook's business. Keep,
                # so an intentional out-of-tree suite is never amputated.
                return True if rel.startswith("..") else rel in tracked
            except Exception:  # noqa: BLE001
                return True                   # unresolvable → keep
        keep = [i for i in items if _is_tracked(i)]
        dropped = len(items) - len(keep)
        if dropped:
            # MUTATE FIRST, report second. The reverse order cost this hook
            # its entire effect once already: `logger` was undefined in this
            # module, the NameError fired before the assignment, and the
            # blanket `except` below swallowed it — leaving a hook that ran,
            # failed, and reported nothing. Diagnostics must never sit on the
            # path of the thing they describe.
            items[:] = keep
            _logging.getLogger(__name__).warning(
                "[tests-conftest] dropped %d collected item(s) from untracked "
                "paths — OS artifacts are not part of the repository", dropped)
    except Exception:  # noqa: BLE001 — collection must never die here
        return


# ---------------------------------------------------------------------------
# The ONE collection hook
# ---------------------------------------------------------------------------


def pytest_collection_modifyitems(session, config, items):
    """The single `modifyitems` hook, composing every collection concern.

    THIS SHAPE IS THE FIX, NOT A STYLE CHOICE. This module previously defined
    `pytest_collection_modifyitems` TWICE at module scope. Python does not
    merge those -- the second binding replaced the first, so the path-marker
    pass (`unit`, `integration`, `vision`, `voice`, `slow`, ...) never ran and
    `-m unit` had been selecting nothing. Nothing reported it, because a hook
    that does not exist raises no error.

    A hook name that can be silently overwritten is a place where adding a
    feature deletes one. So there is exactly one definition, it delegates to
    named helpers, and the next concern is a fourth line here rather than a
    third `def` that eats the second.

    Order is deliberate:
      1. amputate untracked paths -- do not spend analysis on items that are
         about to be dropped;
      2. path markers -- pure string work on what survived;
      3. pty affinity -- the only pass that reads and parses files, so it runs
         on the smallest possible set;
      4. native products -- last, so only the items that will run decide what
         is built, and the build finishes before any test's clock starts.

    Each stage is independently fail-safe: a stage that raises is contained
    here, and the stages after it still run. Collection dying is worse than
    any one stage being skipped.
    """
    for stage, call in (
        ("amputate_untracked", lambda: _amputate_untracked(config, items)),
        ("path_markers", lambda: _apply_path_markers(items)),
        ("pty_affinity", lambda: _mark_pty_items(config, items)),
        ("native_products", lambda: _prepare_native_products(items)),
    ):
        try:
            call()
        except Exception:  # noqa: BLE001 — one bad stage must not kill collection
            _logging.getLogger(__name__).warning(
                "[tests-conftest] collection stage %r failed; continuing",
                stage, exc_info=True,
            )


def _mark_pty_items(config, items):
    """Tag terminal-driving tests so the gate can enforce them at setup.

    Delegates wholly to `tests.pty_gate`; this function owns no detection
    logic of its own, because a second opinion about what needs a terminal is
    how the first one drifts.
    """
    try:
        from tests.pty_gate import mark_pty_items
    except Exception:  # noqa: BLE001 — gate absent → no automarking, suite runs
        return
    marked = mark_pty_items(items)
    if marked:
        _logging.getLogger(__name__).debug(
            "[tests-conftest] pty affinity: marked %d item(s)", marked)


def _prepare_native_products(items):
    """Make the native artifacts the collected tests declare current
    (`tests.native_products`, which owns the rule)."""
    from tests.native_products import prepare
    prepare(items)


def _report_native_products(terminalreporter) -> None:
    """Name each native artifact the session ran, and any test that did not
    run for want of it. NEVER raises."""
    try:
        from tests.native_products import summary_lines
        lines = summary_lines()
        if lines:
            terminalreporter.write_sep("=", "NATIVE PRODUCTS")
            for line in lines:
                terminalreporter.write_line(line)
    except Exception:  # noqa: BLE001 — a report is never a reason to fail the session
        pass


# Importing a test module starts no process: one that does fails its
# collection, naming what it started (tests/desktop_guard.py owns the rule).
from tests.desktop_guard import pytest_make_collect_report  # noqa: E402,F401 -- a hook, found by name


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """A phase in which the test tried to act on the operator's desktop fails,
    whatever its own assertions said: the code under test usually swallows
    the refusal, and a test that passed while opening the operator's browser
    is how the 2026-11-17 Chrome crash went unexplained (tests/desktop_guard.py)."""
    outcome = yield
    from tests import desktop_guard, network_guard
    refusals = desktop_guard.take(item.nodeid)
    if refusals:
        report = outcome.get_result()
        report.outcome = "failed"
        report.longrepr = desktop_guard.failure_text(refusals)
    reached = network_guard.take(item.nodeid)
    if reached:
        report = outcome.get_result()
        report.outcome = "failed"
        report.longrepr = network_guard.failure_text(reached)


def _report_desktop_refusals(terminalreporter) -> None:
    """Name every attempt to act on the operator's desktop the session
    refused, by test. NEVER raises."""
    try:
        from tests.desktop_guard import summary_lines
        lines = summary_lines()
        if lines:
            terminalreporter.write_sep("=", "DESKTOP LAUNCHES REFUSED")
            for line in lines:
                terminalreporter.write_line(f"  {line}")
    except Exception:  # noqa: BLE001 — a report is never a reason to fail the session
        pass


def pytest_runtest_setup(item):
    """Enforce the terminal requirement BEFORE the test body allocates one.

    Placement is the whole point. `test_region_layout_mount.py` calls
    `pty.openpty()` in its own body, so on a machine without `/dev/ptmx` it
    ERRORED with a raw `OSError` while its gated neighbours skipped cleanly --
    one cause, two verdicts, and only the skips were legible. Deciding at
    setup makes the verdict identical for every terminal-driving test in the
    repository regardless of how each one happens to allocate.
    """
    from tests import network_guard
    refused = network_guard.live_refusal(item)      # a live test runs only when asked for
    if refused:
        pytest.skip(refused)
    try:
        from tests.pty_gate import gate_item
    except Exception:  # noqa: BLE001
        return
    gate_item(item)


@pytest.fixture(autouse=True)
def _isolate_live_inference_tiers(monkeypatch):
    """Unit tests never reach a live inference tier.

    The RT gate (``rt_gate.gate_completion``) makes the LOCAL model the
    PRIMARY tier whenever ``JARVIS_LOCAL_PRIME_ENABLED`` is true. The daemon
    loads that flag from ``.env`` and every pytest it spawns for VALIDATE
    inherits it — so a test that injects a fake provider and asserts on its
    text was answered by the 30B model on the busy GPU instead
    (``test_speech_provider.py`` on 2026-09-07: both tests red, or timed out
    while the soak was generating; every L3 unit for that file failed with
    ``"validation failed"`` for a full day). CI never showed it because CI
    has no local lane.

    Pinned HERE, not in the gate: a production tier that behaves differently
    under pytest is the shortcut that makes green meaningless. Tests that
    exercise the local lane set the flag themselves (``monkeypatch.setenv``
    applies after this autouse fixture) — ``test_local_lane_arc.py`` already
    does.
    """
    monkeypatch.setenv("JARVIS_LOCAL_PRIME_ENABLED", "false")


@pytest.fixture(autouse=True)
def _isolate_signed_roadmap(monkeypatch, tmp_path_factory):
    """Unit tests never sign as the operator and never resolve the operator's
    roadmap.

    ``operator_goal_sanction`` finds the roadmap from ITS OWN file location,
    not from a caller's tree, and signs with ``JARVIS_ROADMAP_READER_HMAC_
    SECRET``. The daemon loads that secret from ``.env`` and every pytest it
    spawns inherits it — the TestFailureSensor runs the tests covering any file
    that changes. So a test that reaches ``author_and_sign_goal`` without a
    ``path_override`` does not fail: it SUCCEEDS, against the live document.

    Seen 2026-09-20: a fixture repo containing ``backend/foo.py`` had
    ``ov-dag-testsynth-foo`` / ``ov-dag-repair-foo`` (and ``-bar``) signed into
    the operator's roadmap by a daemon-spawned run of
    ``test_work_order_sensor.py`` — four goals the Sentinel would have
    dispatched against the real repository. A developer shell never showed it,
    because a developer shell has no signing secret.

    Same shape as ``_isolate_live_inference_tiers``, and pinned HERE for the
    same reason: a signer that behaves differently under pytest would make its
    own tests meaningless. Tests that exercise signing set the secret and a
    path themselves — ``monkeypatch`` inside a test applies after this.
    """
    monkeypatch.delenv("JARVIS_ROADMAP_READER_HMAC_SECRET", raising=False)
    sandbox = tmp_path_factory.getbasetemp() / "isolated_roadmap"
    monkeypatch.setenv(
        "JARVIS_ROADMAP_PATH", str(sandbox / ".jarvis" / "roadmap.yaml"),
    )



@pytest.fixture(autouse=True)
def _isolate_context_budget(monkeypatch):
    """Every large-file limit now DERIVES from the served model's negotiated
    window (``context_budget``); the flat 300-line / 8000-token defaults are
    gone from the code. Two things follow for the suite:

    * the process cache of primed budgets must not leak between tests, and a
      unit test must never negotiate against the live node — so the cache is
      reset around every test;
    * the historical fixtures ("an 830-line file is big", "a 9k-token file
      exceeds the ceiling") were written against those old numbers. They keep
      them HERE, as the explicit operator overrides the code documents, so the
      intent lives in the test layer rather than in a production default.
      Tests of the derivation itself ``delenv`` these.
    """
    from backend.core.ouroboros.governance import context_budget as cb
    cb.reset_cache()
    monkeypatch.setenv("JARVIS_DW_BIG_FILE_LINE_THRESHOLD", "300")
    monkeypatch.setenv("JARVIS_DW_MAX_CONTEXT_TOKENS", "8000")
    yield
    cb.reset_cache()


# ===========================================================================
# Runner isolation — one test must not end the runner or poison the next
# ===========================================================================
#
# The mechanics live in tests/support/isolation_guard.py (and are tested
# there); this wires them in. Measured on unchanged main, 2026-09-26: a
# watchdog a failed test left armed `os._exit(75)`-ed the whole run minutes
# later; a process-group kill ended two runs at the same instant; a stale
# `.git/index.lock` from a killed git child failed later tests; and children
# spawned without their own session outlived the tests that made them.
#
# Mode follows the tripwire above: `report` (default) names every event in
# the terminal summary; JARVIS_TEST_ISOLATION_MODE=strict fails the test in
# whose window it happened. The FENCE itself is unconditional — a refused
# `os._exit` never ends the run in either mode.

from tests.support import isolation_guard as _iso

_FENCE = _iso.RunnerFence()
_ISOLATION_EVENTS: "list" = []          # (nodeid, kind, detail)
_GIT_ADMIN_DIRS: "Optional[list]" = None


@pytest.fixture(scope="session", autouse=True)
def _runner_fence():
    _FENCE.install()
    yield _FENCE
    _FENCE.uninstall()


@pytest.fixture(autouse=True)
def _test_isolation_guard(request, _runner_fence):
    """Per test: sweep stale git locks BEFORE it runs; after it, report any
    fenced call and reap the children it leaked."""
    global _GIT_ADMIN_DIRS
    if _GIT_ADMIN_DIRS is None:
        _GIT_ADMIN_DIRS = _iso.git_admin_dirs(project_root)
    nodeid = request.node.nodeid
    sweep = _iso.sweep_git_locks(_GIT_ADMIN_DIRS)
    for lock in sweep.removed:
        _ISOLATION_EVENTS.append((nodeid, "stale git lock removed (before)", lock))
    for lock in sweep.held:
        _ISOLATION_EVENTS.append((nodeid, "git lock held by a live process", lock))
    _runner_fence.drain()                # a prior test's late watchdog is not ours
    before = _iso.child_pids()
    yield
    events = [(nodeid, v.what + " REFUSED", v.render()) for v in _runner_fence.drain()]
    reap = _iso.reap_new_children(before, _runner_fence)
    events += [(nodeid, "leaked child reaped", r) for r in reap.reaped]
    _ISOLATION_EVENTS.extend(events)
    if events and _iso.isolation_mode() == "strict":
        pytest.fail("test isolation: " + "; ".join(f"{k}: {d}" for _, k, d in events))


def _report_isolation_events(terminalreporter) -> None:
    """Name every fenced call, reaped child and swept lock. NEVER raises."""
    try:
        if not _ISOLATION_EVENTS:
            return
        terminalreporter.write_sep("=", "TEST ISOLATION EVENTS")
        for nodeid, kind, detail in _ISOLATION_EVENTS[:200]:
            terminalreporter.write_line(f"  [{kind}] {nodeid}\n      {detail}")
        terminalreporter.write_line(
            f"  {len(_ISOLATION_EVENTS)} event(s). "
            "Set JARVIS_TEST_ISOLATION_MODE=strict to make these failures."
        )
    except Exception:  # noqa: BLE001 — a report must never break the summary
        pass


@pytest.fixture
def batch_plane_open(monkeypatch):
    """For tests of the DoubleWord batch plane, which is closed by default."""
    monkeypatch.setenv("JARVIS_DW_BATCH_PLANE_ENABLED", "true")


@pytest.fixture
def reactive_batch_ladder(batch_plane_open, monkeypatch):
    """For tests of the reactive force-batch ladder, which the transport hedge
    (default on since Slice 241) supersedes whenever it can race."""
    monkeypatch.setenv("JARVIS_DW_TRANSPORT_HEDGE_ENABLED", "false")

