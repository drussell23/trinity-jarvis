"""BetterDisplay's ways in from outside JARVIS's command line are said when
they take no token -- read from its settings in this process, never by
running anything, and said once per change, not on every start.

2026-11-30: its HTTP server (which listens on the network) and its
``betterdisplay://`` links were both on with no token on the operator's Mac,
and nothing in JARVIS, J-Prime or Reactor uses either. Settings here are a
dict the test hands in: nothing reads or changes the Mac's own.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

import pytest

from backend.system import phantom_hardware_manager as phm


def _reader(settings: Dict[str, Any], seen: Optional[List[tuple]] = None):
    def read(key: str, bundle: str) -> Any:
        if seen is not None:
            seen.append((key, bundle))
        return settings.get(key)
    return read


@pytest.mark.parametrize("settings, said", [
    ({}, ()),
    ({"integrationHTTP": True, "integrationURL": True, "integrationToken": "s3cret"}, ()),
    ({"integrationHTTP": True}, ("http",)),
    ({"integrationHTTP": True, "integrationHTTPPort": 6000}, ("http:6000",)),
    ({"integrationURL": True}, ("url",)),
    ({"integrationHTTP": True, "integrationURL": True, "integrationToken": ""}, ("http", "url")),
    ({"integrationHTTP": False, "integrationURL": 0}, ()),
])
def test_each_way_in_without_a_token_is_said(settings, said):
    found = phm.integration_exposure(_reader(settings))
    kinds = tuple(("http" + (f":{settings['integrationHTTPPort']}" if "port" in w else "")) if "HTTP" in w
                  else "url" for w in found)
    assert kinds == said
    for way_in in found:
        assert ("network" in way_in) if "HTTP" in way_in else ("betterdisplay://" in way_in)


def test_it_asks_betterdisplays_own_settings_by_its_bundle(monkeypatch):
    monkeypatch.setenv("JARVIS_BETTERDISPLAY_BUNDLE_ID", "example.other.Display")
    seen: List[tuple] = []
    phm.integration_exposure(_reader({"integrationHTTP": True, "integrationURL": True}, seen))
    assert {b for _, b in seen} == {"example.other.Display"}
    assert [k for k, _ in seen][0] == "integrationToken"                     # a token answers everything


def test_unreadable_settings_are_unknown_not_safe():
    def broken(key: str, bundle: str) -> Any:
        raise RuntimeError("no preferences")
    assert phm.integration_exposure(broken) is None


def test_the_settings_are_read_in_process_from_the_preferences_daemon(monkeypatch):
    import sys
    import types
    asked: List[tuple] = []
    fake = types.SimpleNamespace(CFPreferencesCopyAppValue=lambda k, b: asked.append((k, b)) or None)
    monkeypatch.setitem(sys.modules, "Foundation", fake)
    assert phm.integration_exposure() == ()
    assert asked == [("integrationToken", phm.betterdisplay_bundle_id()),
                     ("integrationHTTP", phm.betterdisplay_bundle_id()),
                     ("integrationURL", phm.betterdisplay_bundle_id())]


def _manager() -> Any:
    return object.__new__(phm.PhantomHardwareManager)


def _said(caplog) -> List[tuple]:
    return [(r.levelno, r.getMessage()) for r in caplog.records if "BetterDisplay" in r.getMessage()
            and ("token" in r.getMessage() or "outside" in r.getMessage())]


def test_it_is_said_once_per_change_and_once_when_it_clears(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=phm.logger.name)
    monkeypatch.delenv("JARVIS_BETTERDISPLAY_EXPOSURE_CHECK", raising=False)
    state = {"settings": {"integrationHTTP": True, "integrationURL": True}}
    monkeypatch.setattr(phm, "_read_preference", lambda k, b: state["settings"].get(k))
    manager = _manager()
    for _ in range(3):
        asyncio.run(manager._say_exposure())
    said = _said(caplog)
    assert [lvl for lvl, _ in said] == [logging.WARNING, logging.WARNING]
    assert all("Settings > Application > Integration" in m for _, m in said)
    state["settings"] = {"integrationURL": True}
    asyncio.run(manager._say_exposure())
    assert len(_said(caplog)) == 3 and "betterdisplay://" in _said(caplog)[-1][1]
    state["settings"] = {}
    asyncio.run(manager._say_exposure())
    asyncio.run(manager._say_exposure())
    assert _said(caplog)[-1] == (logging.INFO, "[v68.0] BetterDisplay no longer accepts anything from outside "
                                               "without a token")
    assert len(_said(caplog)) == 4


def test_a_machine_that_never_had_one_says_nothing(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=phm.logger.name)
    monkeypatch.setattr(phm, "_read_preference", lambda k, b: None)
    asyncio.run(_manager()._say_exposure())
    assert _said(caplog) == []


def test_unreadable_or_switched_off_says_nothing(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger=phm.logger.name)
    manager = _manager()
    monkeypatch.setattr(phm, "integration_exposure", lambda: None)
    asyncio.run(manager._say_exposure())
    assert _said(caplog) == [] and manager._exposure_said is None
    monkeypatch.setattr(phm, "integration_exposure", lambda: ("its HTTP server is on with no token",))
    monkeypatch.setenv("JARVIS_BETTERDISPLAY_EXPOSURE_CHECK", "off")
    asyncio.run(manager._say_exposure())
    assert _said(caplog) == []
    monkeypatch.setenv("JARVIS_BETTERDISPLAY_EXPOSURE_CHECK", "on")
    asyncio.run(manager._say_exposure())
    assert len(_said(caplog)) == 1


def test_a_read_that_hangs_never_holds_up_readiness(monkeypatch, caplog):
    import time
    monkeypatch.setenv("JARVIS_BETTERDISPLAY_PROBE_S", "0.2")
    monkeypatch.setattr(phm, "integration_exposure", lambda: time.sleep(1.5) or ("x",))
    manager = _manager()

    async def timed() -> float:
        began = time.monotonic()
        await manager._say_exposure()
        return time.monotonic() - began                   # the loop's own wait; the read finishes on its thread
    assert asyncio.run(timed()) < 1.0 and manager._exposure_said is None


def test_it_is_said_when_betterdisplay_first_answers(monkeypatch):
    source = __import__("inspect").getsource(phm.PhantomHardwareManager._ensure_cli_ready)
    assert source.index("self._cli_ready = True") < source.index("await self._say_exposure()")


@pytest.mark.parametrize("word, on", [("0", False), ("false", False), ("no", False), ("off", False),
                                      (" OFF ", False), ("", True), ("1", True), ("yes", True)])
def test_each_off_word_turns_the_check_off(monkeypatch, word, on):
    monkeypatch.setenv("JARVIS_BETTERDISPLAY_EXPOSURE_CHECK", word)
    assert phm.betterdisplay_exposure_check() is on
