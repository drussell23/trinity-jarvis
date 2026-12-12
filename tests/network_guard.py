"""No unit test reaches a paid model provider.

A test that let a client go out found Anthropic with a placeholder key
(2026-11-23: the CU planner's tests mocked an attribute the planner never
read, and every run sent a real request that came back 401). With a real key
in ``.env`` the same test would have spent money.

The guard is an audit hook on name resolution (``socket.getaddrinfo``, the
event every client raises before it connects -- aiohttp's, httpx's, the
standard library's): a lookup of a paid provider's host is refused, and the
test that tried fails, whatever the code under it did with the refusal.
The hosts are the ones the code itself would reach: the Anthropic SDK's own
base URL, DoubleWord's configured one, and any override in the environment.

Live tests opt in with ``JARVIS_LIVE_TESTS=1``. A test that reaches a real
outside service (Google, Gmail) or the operator's own clipboard, speaker or
desktop is marked ``live_service`` and runs only then (``live_refusal``,
applied at setup by tests/conftest.py): a credentials file on disk is not
consent, and on the operator's Mac it is always there.

GitHub, too, is never asked from a unit test: a ``gh`` the test did not make
itself (one outside the system's temporary directory, where a test's own
stand-in ``gh`` lives) is refused at ``subprocess.Popen``. The code under
test then sees what it would with GitHub unreachable -- an answer it must
handle anyway (``github_cli``: ``(None, why)``). Unlike a paid lookup, that
refusal does not fail the test: it spends nothing, and the refusal alone
keeps the test off the network.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import FrozenSet, List, Optional, Sequence
from urllib.parse import urlparse

from tests import derived_cache

LIVE_ENV = "JARVIS_LIVE_TESTS"
LIVE_MARK = "live_service"
EVENTS = frozenset({"socket.getaddrinfo"})
SPAWN = "subprocess.Popen"
_TEMP = os.path.realpath(tempfile.gettempdir())


@dataclass(frozen=True)
class Attempt:
    test: Optional[str]
    host: str


_ATTEMPTS: List[Attempt] = []
_installed = False
_hosts: Optional[FrozenSet[str]] = None


def allowed() -> bool:
    return (os.environ.get(LIVE_ENV, "") or "").strip().lower() in ("1", "true", "yes")


_DW_MODULE = "backend/core/ouroboros/governance/doubleword_provider.py"
_SETTINGS = ("ANTHROPIC_BASE_URL", "DOUBLEWORD_BASE_URL")


def _hosts_key(root: Path) -> list:
    """What the hosts are read from: the two settings, the Anthropic SDK that
    is installed, DoubleWord's module as it is now, and this reader."""
    from importlib import metadata
    try:
        sdk = metadata.version("anthropic")
    except metadata.PackageNotFoundError:
        sdk = ""
    return ["provider_hosts", 1, [os.environ.get(name, "") for name in _SETTINGS], sdk,
            derived_cache.stamp(root / _DW_MODULE), derived_cache.content(Path(__file__)), sys.version_info[:2]]


def _read_hosts() -> FrozenSet[str]:
    """The hosts, from the clients themselves (this imports both)."""
    urls = [os.environ.get(name, "") for name in _SETTINGS]
    try:
        import anthropic
        urls.append(str(anthropic.Anthropic(api_key="network-guard").base_url))
    except Exception:  # noqa: BLE001
        pass
    try:
        from backend.core.ouroboros.governance import doubleword_provider
        urls.append(str(getattr(doubleword_provider, "_DW_BASE_URL", "")))
    except Exception:  # noqa: BLE001
        pass
    hosts = ((urlparse(url).hostname or "").lower() for url in urls if url)
    return frozenset(host for host in hosts if host and host not in ("localhost", "127.0.0.1", "::1"))


def _kept_hosts(name: str, key: list) -> Optional[FrozenSet[str]]:
    kept = derived_cache.load(name, key)
    if isinstance(kept, list) and kept and all(isinstance(host, str) and host for host in kept):
        return frozenset(kept)
    return None


def _kept_or_read(root: Path) -> FrozenSet[str]:
    """The hosts for the checkout at *root*: the kept answer when it was read
    from what is there now, else the clients' own (which is then kept)."""
    name = f"provider_hosts-{derived_cache.digest(str(root))}"
    try:
        key = _hosts_key(root)
    except OSError:                          # DoubleWord's module is not there to vouch for a kept answer
        return _read_hosts()
    found = _kept_hosts(name, key)
    if found is None:
        found = _read_hosts()
        derived_cache.store(name, key, sorted(found))
    return found


def live_refusal(item: object) -> Optional[str]:
    """Why *item* does not run here: it is marked ``live_service`` and live
    tests were not asked for. None: it runs."""
    if getattr(item, "get_closest_marker")(LIVE_MARK) is None or allowed():
        return None
    return f"reaches a real outside service or the operator's own devices; set {LIVE_ENV}=1 to run it"


def provider_hosts() -> FrozenSet[str]:
    """The hosts a paid call would reach, read from the clients' own
    configuration. Kept between sessions under what they were read from
    (:func:`_hosts_key`), so a session whose settings, SDK and DoubleWord
    module are the ones already read does not import the clients to ask again.
    A kept answer that names no host is never believed: it would switch the
    guard off for good."""
    global _hosts
    if _hosts is None:
        _hosts = _kept_or_read(Path(__file__).resolve().parents[1])
    return _hosts


def _current_test() -> Optional[str]:
    current = os.environ.get("PYTEST_CURRENT_TEST")
    return current.rsplit(" (", 1)[0] if current else None


def _real_gh(executable: object, argv: object, env: object) -> bool:
    """Whether the process about to start is a ``gh`` the test did not make."""
    program = executable if executable else (argv[0] if isinstance(argv, (list, tuple)) and argv else argv)
    if not program or os.path.basename(os.fsdecode(program)) != "gh":
        return False
    path = env.get("PATH") if isinstance(env, dict) else None
    found = shutil.which(os.fsdecode(program), path=path) if os.sep not in os.fsdecode(program) else os.fsdecode(program)
    if not found:
        return False                                  # nothing would start: gh is not there
    return not os.path.realpath(found).startswith(_TEMP + os.sep)


def _hook(event: str, args: tuple) -> None:
    if event == SPAWN and not allowed() and len(args) >= 4 and _real_gh(args[0], args[1], args[3]):
        raise PermissionError("unit tests may not ask GitHub: the code sees GitHub unreachable "
                              f"(tests/network_guard.py; {LIVE_ENV}=1 opts in)")
    if event not in EVENTS or allowed() or not args:
        return
    host = args[0]
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = str(host or "").lower().rstrip(".")
    if host and host in provider_hosts():
        _ATTEMPTS.append(Attempt(_current_test(), host))
        raise PermissionError(f"unit tests may not reach a paid provider ({host}): give the code a stand-in at "
                              f"the seam (voice_brain_lane), or run live tests with {LIVE_ENV}=1")


def install() -> None:
    """Once per process (an audit hook cannot be removed)."""
    global _installed
    if not _installed:
        provider_hosts()                     # resolved now, before the hook can see its own lookups
        sys.addaudithook(_hook)
        _installed = True


def take(test: str) -> List[Attempt]:
    mine = [a for a in _ATTEMPTS if a.test == test]
    for attempt in mine:
        _ATTEMPTS.remove(attempt)
    return mine


def failure_text(attempts: Sequence[Attempt]) -> str:
    hosts = ", ".join(sorted({a.host for a in attempts}))
    return (f"This test tried to reach a paid model provider ({hosts}) -- tests/network_guard.py. Give the code a "
            f"stand-in at the seam (voice_brain_lane.claude_client / provider_for), or opt in with {LIVE_ENV}=1.")
