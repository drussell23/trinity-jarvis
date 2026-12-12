"""Part 5 live session, PR 1 (2026-11-16): what the first live test of the
Ghost Workspace showed, fixed at the root.

* "show me" had no capability: ``ghost_task.show_me`` was never callable by
  the brain, which used a Space switch -- the window stayed JARVIS's.
* An app's name as speech hears it: "text edit" is TextEdit. The consent
  judge refused the user's explicit "move the text edit window" because its
  quote did not hold the app's name as one word.
* The ghost display's mode on every boot, not only the one that created it.
* The health loop's status check asked BetterDisplay's name search and
  ``system_profiler`` every cycle; it asks the reconciler, which says an
  unchanged inventory once.
"""
from __future__ import annotations

import asyncio
import logging
import types

import pytest

from backend.core import action_contract as ac


# ---------------------------------------------------------------- "show me" is a capability
def test_show_me_is_declared_bound_and_named_in_the_lease_note():
    from backend.core import agent_bindings, runtime_task_orchestrator as rto
    declared = ac.declared_actions(rto.RuntimeTaskOrchestrator)
    assert "show_me" in declared
    contract = declared["show_me"]
    assert "app_name" in contract.optional and contract.confirms == {"app_name": "app"}
    assert "Space switch" in contract.summary                 # steered away from switch_to_app
    binding = next(b for b in agent_bindings._DEFAULT_BINDINGS if b.get("agent_id") == "ghost_workspace")
    assert binding["route"] == "ghost_workspace" and binding["capabilities"] == ["show_me"]
    assert rto.RuntimeTaskOrchestrator._DESKTOP_ROUTES["ghost_workspace"] == "_dispatch_to_ghost_workspace"
    import inspect
    from backend.core import ghost_task
    assert "with show_me when they say" in inspect.getsource(ghost_task.lease_notes)


@pytest.mark.asyncio
async def test_show_me_runs_the_full_hand_back(monkeypatch):
    from backend.core import ghost_task, runtime_task_orchestrator as rto

    asked = []

    async def show_me(app=None, **_):
        asked.append(app)
        return ghost_task.TaskOutcome(ghost_task.SHOWN, app or "TextEdit", "show me", "TextEdit is back.")
    monkeypatch.setattr(ghost_task, "show_me", show_me)
    orch = rto.RuntimeTaskOrchestrator.__new__(rto.RuntimeTaskOrchestrator)
    out = await orch._dispatch_desktop_route("ghost_workspace", "show me",
                                             {"capability": "show_me", "args": {"app_name": "TextEdit"}})
    assert asked == ["TextEdit"] and out["success"] and out["app"] == "TextEdit" and out["ended"] == "shown"
    out = await orch._dispatch_desktop_route("ghost_workspace", "show me", {"capability": "show_me", "args": {}})
    assert asked[-1] is None and out["success"]                   # no app: what JARVIS finished last


# ---------------------------------------------------------------- names as they are said
@pytest.mark.parametrize("asked, got, same", [
    ("text edit", "TextEdit", True), ("textedit", "TextEdit", True), ("TextEdit", "Text Edit", True),
    ("whats app", "WhatsApp", True), ("‎WhatsApp", "whatsapp", True), ("PDFExpert", "PDF Expert", True),
    ("Chrome", "Google Chrome", True), ("Safari", "Safari.app", True), ("safari", ["Notes", "Safari"], True),
    ("Notes", "Footnotes", False), ("Xcode", "Code", False), ("TextEdit", "Notes", False), ("", "Notes", False),
    ("Edit", "TextEdit", False), ("text", "TextEdit", False),       # a piece of a name is not the name
])
def test_names_match_however_the_name_was_split(asked, got, same):
    assert ac.names_match(asked, got) is same
    if not isinstance(got, list):
        assert ac.names_match(got, asked) is same                  # symmetric


def test_a_sentence_mentions_an_app_only_when_a_run_of_its_words_is_the_name():
    assert ac.mentions("move the text edit window to your display", "TextEdit")
    assert ac.mentions("background my textedit window", "TextEdit")
    assert ac.mentions("take Visual Studio Code to your screen", "visual studio code")
    assert not ac.mentions("open my footnotes app", "Notes")       # a word must BE the name
    assert not ac.mentions("edit the text in Notes", "TextEdit")   # not consecutive in that order
    assert not ac.mentions("move it", "")
    assert ac.name_key("Text Edit") == ac.name_key("TextEdit") == ac.name_key("text-edit") == "textedit"


class _App:
    def __init__(self, pid, name, bundle=None, regular=True):
        self._pid, self._name, self._bundle, self._regular = pid, name, bundle, regular

    def localizedName(self):
        return self._name

    def bundleURL(self):
        return self._bundle

    def activationPolicy(self):
        return 0 if self._regular else 1

    def processIdentifier(self):
        return self._pid

    def isActive(self):
        return False


def test_the_running_app_is_found_by_its_name_as_heard(monkeypatch):
    from backend.ghost_hands import running_apps as ra
    apps = [_App(11, "Notes"), _App(12, "TextEdit"), _App(13, "TextEdit Helper", regular=False)]
    monkeypatch.setattr(ra, "running", lambda: apps)
    assert ra.pid_for("text edit") == 12 and ra.pid_for("TextEdit") == 12 and ra.pid_for("textedit") == 12
    assert ra.pid_for("notes") == 11 and ra.pid_for("Mail") is None


def test_an_apps_names_come_from_its_own_bundle():
    """CFBundleDisplayName / CFBundleName read off the app (here macOS's own
    TextEdit), never a list kept in the code."""
    import os
    from backend.ghost_hands import running_apps as ra
    path = "/System/Applications/TextEdit.app"
    if not os.path.isdir(path):
        pytest.skip("no TextEdit bundle on this host")
    from Foundation import NSURL
    names = ra.names_of(_App(12, "TextEdit", NSURL.fileURLWithPath_(path)))
    assert names[0] == "textedit" and len(names) == len(set(names))
    assert all(ac.name_key(n) == "textedit" for n in names)          # every form is the one name


@pytest.mark.asyncio
async def test_the_consent_judge_accepts_the_users_explicit_words_as_heard(monkeypatch):
    from backend.core import intent_audit as ia
    from backend.ghost_hands import running_apps as ra
    said = "jarvis move the text edit window to your display and make a new document"
    quote = {"q": "move the text edit window to your display"}

    async def judged(tool, system, user, brain):
        return {"directs": True, "quote": quote["q"], "reason": "explicit"}
    monkeypatch.setattr(ia, "_judged", judged)
    monkeypatch.setattr(ra, "names_for", lambda app: [app])
    assert (await ia.window_directive("TextEdit", said)).directs is True
    quote["q"] = "move the window to your display"                    # the app is not in the quote
    refused = await ia.window_directive("TextEdit", "move the window to your display")
    assert refused.directs is False and "do not name the app" in refused.reason


@pytest.mark.asyncio
async def test_the_judge_knows_an_app_by_any_of_its_bundle_names(monkeypatch):
    from backend.core import intent_audit as ia
    from backend.ghost_hands import running_apps as ra

    async def judged(tool, system, user, brain):
        return {"directs": True, "quote": "background my code window", "reason": "explicit"}
    monkeypatch.setattr(ia, "_judged", judged)
    monkeypatch.setattr(ra, "names_for", lambda app: [app, "visual studio code", "code"])
    assert (await ia.window_directive("Visual Studio Code", "background my code window")).directs


# ---------------------------------------------------------------- the ghost display's mode, every boot
def _manager():
    from backend.system import phantom_hardware_manager as phm
    phm.PhantomHardwareManager._instance = None
    phm._phantom_manager_instance = None
    return phm, phm.get_phantom_manager()


async def _listed_at_a_corner():
    """macOS lists the ghost display, clear of the user's screen (what
    ``PhantomHardwareManager._attach_async`` waits to read)."""
    return 21, (1440, 900, 1920, 1080), ((0, 0, 1440, 900),)


@pytest.mark.asyncio
async def test_a_display_that_already_exists_is_put_in_the_configured_mode(monkeypatch):
    phm, m = _manager()
    found = phm.VirtualDisplayInfo(name="JARVIS_GHOST", is_active=True, is_jarvis_ghost=True)
    applied = []

    async def probe():
        return found

    async def apply(cli=None):
        applied.append(cli)
        return True

    async def cli():
        return "/opt/bdcli"
    monkeypatch.setattr(m, "_probe_existing_ghost", probe)
    monkeypatch.setattr(m, "apply_display_mode_async", apply)
    monkeypatch.setattr(m, "_discover_cli_path_async", cli)
    monkeypatch.setattr(m, "_attached_reading", _listed_at_a_corner)
    ok, err = await m._ensure_ghost_display_exists_impl(wait_for_registration=False, max_wait_seconds=1.0)
    assert (ok, err) == (True, None) and applied == ["/opt/bdcli"] and m._ghost_display_info is found
    assert found.display_id == 21                             # recorded as macOS lists it


@pytest.mark.asyncio
async def test_the_re_check_path_applies_the_mode_too(monkeypatch):
    """STEP 3 (BetterDisplay was still starting at STEP 0) finds it: the same settle."""
    phm, m = _manager()
    found = phm.VirtualDisplayInfo(name="JARVIS_GHOST", is_active=True, is_jarvis_ghost=True)
    answers = iter([None, found])
    applied = []

    async def probe():
        return next(answers)

    async def apply(cli=None):
        applied.append(cli)
        return True

    async def ready():
        m._cli_ready = True
        m._cached_cli_path = "/opt/bdcli"

    async def cli():
        return "/opt/bdcli"
    monkeypatch.setattr(m, "_probe_existing_ghost", probe)
    monkeypatch.setattr(m, "apply_display_mode_async", apply)
    monkeypatch.setattr(m, "_ensure_cli_ready", ready)
    monkeypatch.setattr(m, "_discover_cli_path_async", cli)
    monkeypatch.setattr(m, "_attached_reading", _listed_at_a_corner)
    ok, _ = await m._ensure_ghost_display_exists_impl(wait_for_registration=False, max_wait_seconds=1.0)
    assert ok and applied == ["/opt/bdcli"]


@pytest.mark.asyncio
async def test_the_status_check_asks_the_reconciler_and_never_system_profiler(monkeypatch):
    phm, m = _manager()
    spawned = []
    real = asyncio.create_subprocess_exec

    async def watch(*argv, **kw):
        spawned.append(argv)
        if "system_profiler" in " ".join(map(str, argv)):
            raise AssertionError("system_profiler was run")
        return await real(*argv, **kw)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", watch)
    monkeypatch.setattr(phm.asyncio, "create_subprocess_exec", watch)

    async def probe():
        return phm.VirtualDisplayInfo(name="JARVIS_GHOST", is_active=False, is_jarvis_ghost=True)

    async def no(*_a, **_k):
        return None
    monkeypatch.setattr(m, "_probe_existing_ghost", probe)
    monkeypatch.setattr(m, "_discover_cli_path_async", no)
    monkeypatch.setattr(m, "_check_app_running_async", no)
    monkeypatch.setattr(m, "check_permissions_async", lambda **_known: asyncio.sleep(0, {"all_ok": True}))
    status = await m.get_status_async()
    assert status.ghost_display_info is not None and status.ghost_display_active is False   # defined, detached
    assert not hasattr(m, "_find_existing_ghost_display_async")
    assert not hasattr(m, "_find_display_via_system_profiler")


@pytest.mark.asyncio
async def test_an_unchanged_inventory_is_reported_once(monkeypatch, caplog):
    from backend.system import ghost_display_reconciler as gdr
    from tests.unit.backend.test_ghost_display_reconciler import _FakeCli, _device, _identifiers
    monkeypatch.setenv("JARVIS_GHOST_RECONCILE_ENABLED", "true")
    monkeypatch.setenv("JARVIS_GHOST_TARGET_COUNT", "1")
    monkeypatch.setattr(gdr, "online_display_ids", lambda: None)
    monkeypatch.setattr(gdr, "online_display_count", lambda: None)
    one = _identifiers(_device("2", "1", "Built-in Display", "Display"), _device("153", "13"))
    two = _identifiers(_device("2", "1", "Built-in Display", "Display"), _device("153", "13"), _device("157", "14"))
    cli = _FakeCli({"-identifiers": (0, one), "-connected": (0, "on")})
    rec = gdr.GhostDisplayReconciler("JARVIS_GHOST", run_cli=cli)
    caplog.set_level(logging.DEBUG, logger="JARVIS.GhostDisplayReconciler")

    def said():
        return [r for r in caplog.records if "[Ghost] inventory:" in r.getMessage()]
    for _ in range(3):
        await rec.probe()
    assert [r.levelno for r in said()] == [logging.INFO, logging.DEBUG, logging.DEBUG]
    cli.responses["-identifiers"] = (0, two)                          # a change: said again
    await rec.probe()
    assert said()[-1].levelno == logging.INFO and "2 defined" in said()[-1].getMessage()
