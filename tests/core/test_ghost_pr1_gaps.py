"""What Part 5 PR 1 (#70889) left: the gaps in its own four fixes.

* An app's name as speech hears it ("text edit") was matched everywhere but
  where an app is LAUNCHED: ``open -a`` asks LaunchServices, which knows
  "TextEdit" and not "text edit" (asked on this Mac, 2026-11-17), and the
  fallback looked in /Applications, which does not hold TextEdit. The consent
  key and the ghost task's memory compared names by case-folding alone.
* A ghost display re-attached by the reconciler kept whatever mode macOS had
  stored (its caller at boot set it; the reconcile itself did not).
* The health check read the status twice per healthy cycle, asked the CLI and
  the app twice per read, spawned ``systemextensionsctl`` every read, and
  warned every 30 s that the same thing was still wrong.
"""
from __future__ import annotations

import asyncio
import logging
import plistlib
import types
from pathlib import Path
from typing import Any, List

import pytest

from backend.ghost_hands import installed_apps as ia


# -- the app the user meant ----------------------------------------------------------

def _bundle(root: Path, stem: str, **info: str) -> Path:
    bundle = root / f"{stem}.app"
    (bundle / "Contents").mkdir(parents=True)
    with open(bundle / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundlePackageType": "APPL", **info}, f)
    return bundle


@pytest.fixture
def apps(monkeypatch, tmp_path):
    system, utilities, mine = tmp_path / "System", tmp_path / "System" / "Utilities", tmp_path / "Mine"
    for d in (system, utilities, mine):
        d.mkdir(parents=True, exist_ok=True)
    made = {
        "textedit": _bundle(system, "TextEdit"),
        "monitor": _bundle(utilities, "Activity Monitor"),
        "code": _bundle(mine, "Visual Studio Code", CFBundleName="Code"),
        "wrangler": _bundle(mine, "TextWrangler"),
    }
    monkeypatch.setattr(ia, "application_dirs", lambda: [system, utilities, mine])
    monkeypatch.setattr(ia, "_running_bundles", lambda: [])
    monkeypatch.setattr(ia, "_cache", ((), []))
    return types.SimpleNamespace(root=tmp_path, system=system, mine=mine, **made)


@pytest.mark.parametrize("heard, which", [
    ("text edit", "textedit"), ("TextEdit", "textedit"), ("Text Edit", "textedit"), ("textedit.app", "textedit"),
    ("activity monitor", "monitor"),                         # in a Utilities folder
    ("code", "code"),                                        # its bundle's own name for itself
    ("visual studio code", "code"), ("text wrangler", "wrangler"),
])
def test_the_app_is_found_however_its_name_was_heard(apps, heard, which):
    assert ia.find(heard) == getattr(apps, which)


@pytest.mark.parametrize("heard", ["edit", "text", "activity graph", "", "zzz"])
def test_a_word_that_is_not_the_name_finds_nothing(apps, heard):
    """A wrong app launched is worse than "not found": no guessing."""
    assert ia.find(heard) is None


def test_the_app_whose_name_it_is_wins_over_one_named_by_one_of_its_words(apps):
    """An app called "Edit" holds a word of "text edit"; TextEdit IS "text
    edit" however it was split. The same name first, then the shortest that
    holds every word -- never the other way round."""
    edit = _bundle(apps.mine, "Edit")
    assert ia.find("text edit") == apps.textedit and ia.find("edit") == edit


def test_the_running_app_is_meant_before_an_installed_one(apps, monkeypatch):
    elsewhere = _bundle(apps.root / "Elsewhere", "TextEdit")
    monkeypatch.setattr(ia, "_running_bundles", lambda: [(elsewhere, ("TextEdit",))])
    assert ia.find("text edit") == elsewhere


def test_an_app_installed_meanwhile_is_found(apps):
    assert ia.find("notes") is None
    _bundle(apps.system, "Notes")
    assert ia.find("notes") == apps.system / "Notes.app"


def test_macos_own_application_folders_include_the_system_ones():
    dirs = {str(d) for d in ia.application_dirs()}
    assert "/System/Applications" in dirs and "/Applications" in dirs and "/System/Applications/Utilities" in dirs


@pytest.mark.asyncio
async def test_the_launcher_opens_the_bundle_it_found_and_asks_launchservices_only_otherwise(monkeypatch):
    from backend.core import desktop_open as do
    ran: List[List[str]] = []
    answers: List[int] = []

    async def run(argv, timeout):
        ran.append(list(argv))
        return (answers.pop(0) if answers else 0), ""
    monkeypatch.setattr(do, "_run", run)
    monkeypatch.setattr(ia, "find", lambda name: Path("/System/Applications/TextEdit.app") if "edit" in name else None)

    async def no_worker(bundle, *, activate):         # the system's launcher is asked first (in the hands' worker;
        return None, "no worker here"                 # tests/core/test_app_readiness.py): here it is not there
    monkeypatch.setattr(do, "_launch_native", no_worker)

    out = await do._open_app_macos("text edit", background=True)
    assert ran == [["open", "-g", "-a", "/System/Applications/TextEdit.app"]]
    assert out.ok and out.target == "text edit" and out.resolved == "TextEdit" and out.method == "open -g -a"
    ran.clear()
    out = await do._open_app_macos("Some App Elsewhere")
    assert ran == [["open", "-a", "Some App Elsewhere"]] and out.ok          # not in a folder: LaunchServices
    ran.clear()
    answers[:] = [1, 0]                                                    # the bundle would not open
    out = await do._open_app_macos("text edit")
    assert [a[-1] for a in ran] == ["/System/Applications/TextEdit.app", "text edit"] and out.ok


def test_every_name_match_is_the_one_rule():
    from backend.core import desktop_open as do
    from backend.core import ghost_task as gt

    assert gt._consent_key("s1", "text edit") == gt._consent_key("s1", "TextEdit") == gt._consent_key("s1", "Text Edit")
    assert gt._consent_key("s1", "TextEdit") != gt._consent_key("s1", "TextWrangler")
    assert do.best_match("text edit", ["TextWrangler", "TextEdit", "Edit"]) == "TextEdit"
    import inspect
    for fn in (gt.what_finished, gt.show_me):
        assert ".lower() in" not in inspect.getsource(fn)                  # no substring match of names


@pytest.mark.asyncio
async def test_the_inventory_finds_an_app_by_the_same_rule(apps):
    from backend.neural_mesh.agents import app_inventory_service as inv
    found = await inv._filesystem_check("text edit")
    assert found["found"] and found["path"] == str(apps.textedit) and found["app_name"] == "TextEdit"
    assert (await inv._filesystem_check("edit"))["found"] is False


# -- the mode, on every way the display comes back ------------------------------------

def _manager():
    from backend.system import phantom_hardware_manager as phm
    phm.PhantomHardwareManager._instance = None
    phm._phantom_manager_instance = None
    return phm, phm.get_phantom_manager()


@pytest.mark.asyncio
async def test_a_display_the_reconciler_re_attached_is_put_in_its_mode(monkeypatch):
    phm, m = _manager()
    applied = []

    class Rec:
        def __init__(self, report):
            self.report = report

        async def reconcile(self):
            return dict(self.report)

    async def ready(launch=False):
        return None

    async def apply(cli=None):
        applied.append(cli)
        return True
    monkeypatch.setattr(m, "_ensure_cli_ready", ready)
    monkeypatch.setattr(m, "apply_display_mode_async", apply)
    monkeypatch.setattr(m, "_get_reconciler", lambda: Rec({"acted": True, "reconnected": [153]}))
    report = await m.reconcile_ghost_displays_async()
    assert report["mode_applied"] is True and applied == [None]
    monkeypatch.setattr(m, "_get_reconciler", lambda: Rec({"acted": False, "reconnected": []}))
    report = await m.reconcile_ghost_displays_async()
    assert "mode_applied" not in report and applied == [None]               # nothing came back: nothing to set


# -- the health check, once ---------------------------------------------------------

@pytest.mark.asyncio
async def test_a_status_read_asks_each_thing_once_and_driverkit_only_when_it_could_have_changed(monkeypatch):
    phm, m = _manager()
    asked = {"cli": 0, "app": 0, "sysext": 0}
    approved = {"now": False}

    async def cli():
        asked["cli"] += 1
        return "/opt/bdcli"

    async def app():
        asked["app"] += 1
        return True

    async def probe():
        return phm.VirtualDisplayInfo(name="JARVIS_GHOST", is_active=True, is_jarvis_ghost=True)

    async def exec_(*argv, **kw):
        assert argv[0] == "systemextensionsctl"
        asked["sysext"] += 1
        state = "activated enabled" if approved["now"] else "waiting for user"
        return types.SimpleNamespace(stdout=f"pro.betterdisplay BetterDisplay [{state}]".encode(), stderr=b"",
                                     returncode=0)
    clock = [1000.0]
    monkeypatch.setattr(phm.time, "monotonic", lambda: clock[0])
    monkeypatch.setenv("JARVIS_GHOST_DRIVERKIT_RECHECK_S", "300")
    monkeypatch.setattr(m, "_discover_cli_path_async", cli)
    monkeypatch.setattr(m, "_check_app_running_async", app)
    monkeypatch.setattr(m, "_probe_existing_ghost", probe)
    monkeypatch.setattr(m, "_exec", exec_)

    status = await m.get_status_async()
    assert asked == {"cli": 1, "app": 1, "sysext": 1} and status.permissions_ok and status.driverkit_approved is False
    clock[0] += 30                                                         # the next health cycle
    await m.get_status_async()
    assert asked["sysext"] == 1                                            # not approved yet, asked recently
    approved["now"] = True
    clock[0] += 301
    assert (await m.get_status_async()).driverkit_approved is True and asked["sysext"] == 2
    clock[0] += 86_000
    await m.get_status_async()
    assert asked["sysext"] == 2                                            # an approval stands
    perms = await m.check_permissions_async()                              # asked alone, it asks for itself
    assert perms["all_ok"] and asked["cli"] == 5 and asked["app"] == 5


def _kernel_health_loop():
    import unified_supervisor as us
    return us.JarvisSystemKernel._ghost_display_health_loop


@pytest.mark.asyncio
async def test_the_health_loop_reads_once_a_cycle_and_says_a_failure_when_it_changes(monkeypatch, caplog):
    loop_fn = _kernel_health_loop()
    statuses = [
        types.SimpleNamespace(ghost_display_active=True, cli_available=True, app_running=True, permissions_ok=True),
        types.SimpleNamespace(ghost_display_active=False, cli_available=True, app_running=True, permissions_ok=True),
        types.SimpleNamespace(ghost_display_active=False, cli_available=True, app_running=True, permissions_ok=True),
        types.SimpleNamespace(ghost_display_active=False, cli_available=True, app_running=False, permissions_ok=False),
        types.SimpleNamespace(ghost_display_active=True, cli_available=True, app_running=True, permissions_ok=True),
    ]
    reads, published = [], []
    stop = asyncio.Event()

    class Mgr:
        async def get_display_status_async(self):
            reads.append(1)
            st = statuses[len(reads) - 1]
            if len(reads) == len(statuses):
                stop.set()
            return st

    async def publish(mgr=None, status=None):
        published.append(status)

    kernel = types.SimpleNamespace(
        _shutdown_event=stop, logger=logging.getLogger("test.ghost.health"), _current_startup_phase="running",
        _publish_ghost_display_state=publish, _update_component_status=lambda *a, **k: None,
        _display_pressure_controller=None)
    monkeypatch.setenv("JARVIS_GHOST_HEALTH_INTERVAL", "0.001")
    monkeypatch.setenv("JARVIS_GHOST_MAX_HEALTH_FAILURES", "9")
    with caplog.at_level(logging.DEBUG, logger="test.ghost.health"):
        await asyncio.wait_for(loop_fn(kernel, Mgr()), timeout=10)
    assert len(reads) == len(statuses)                                     # one read per cycle
    assert published == [statuses[0], statuses[4]]                        # ...and the publish reuses it
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG and "Health check failed" in r.getMessage()]
    assert len(warned) == 2 and "display_active=False" in warned[0] and "app_running=False" in warned[1]
    assert len(debug) == 1                                                 # the same news again: quiet
    assert any("Healthy again after 3 failed check(s)" in r.getMessage() for r in caplog.records)
