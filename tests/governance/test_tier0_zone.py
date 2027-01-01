"""Tier 0 is declared where the engine cannot edit it (Memory Sovereign lock 1, operator 2026-12-03).

"Tier 0 never shed (declared in ``protected_zones.yaml``, O+V cannot edit):
jarvis-audiod, CoreML voice models (VAD/ECAPA), active turn, ``ov`` control,
Swift governor, Aegis wall, owned_process watchdog."

The ``tier0`` zone names those seven (``components``: what the shed ladder,
``memory_sovereign.ladder``, will read as Tier 0) and holds the code of each
that no other zone already holds. Over the repository as git lists it:

1. the zone's list is the operator's, in the lock's order;
2. every path of the zone matches a tracked file that no other zone holds,
   and the zone holds only what the lock names;
3. each component is held -- here, or by the zone that already held it -- or
   is said in its own comment to be not built;
4. the engine's gates refuse a change to it: before planning, at its edit
   tools and before a commit. A new test of a Tier 0 module is still the
   engine's to land.

The change gate is asked about a git repository made for the test; nothing
here touches the repository it runs in, and no process of JARVIS's is started.
"""
from __future__ import annotations

import asyncio
import functools
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core.ouroboros.governance import protected_zones as pz  # noqa: E402
from tests.governance.test_protected_zones import git, repo  # noqa: E402,F401 -- repo is a fixture

ZONE = "tier0"
LOCKED_ON = "2026-12-03"
#: The operator's list, in the lock's order. For each component: files of it
#: that git tracks today, and the zone that holds each. No file: it is not built.
LOCK: Dict[str, Dict[str, str]] = {
    "jarvis_audiod": {
        "backend/audio/mac_audio_daemon.py": ZONE,
        "backend/audio/mac_audio_link.py": ZONE,
        "backend/core/daemon_link.py": ZONE,               # its framing and handshake, shared with the sight daemon
        "backend/core/ouroboros/cli/audio_daemon_reflex.py": ZONE,
        "JARVIS-Apple/JARVISKit/Sources/jarvis-audiod/main.swift": "owner_authority",
        "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemon.swift": "owner_authority",
    },
    "coreml_voice_models": {
        "scripts/voice/audio_models.json": ZONE,
        "scripts/voice/setup_audio_models.py": ZONE,
        "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/ModelStore.swift": "owner_authority",
    },
    "active_turn": {
        "backend/core/voice_activity.py": ZONE,
        "backend/core/live_session.py": ZONE,
    },
    "ov_control": {
        "backend/core/ouroboros/cli/ov.py": ZONE,
        "backend/core/ouroboros/battle_test/cockpit_attach.py": "owner_authority",
    },
    "swift_governor": {},
    "aegis_wall": {
        "backend/core/ouroboros/aegis/daemon.py": ZONE,
        "backend/core/ouroboros/aegis/budget_state_machine.py": ZONE,
        "backend/core/ouroboros/governance/aegis_provider_bridge.py": "spend_and_routing",
    },
    "owned_process_watchdog": {
        "backend/core/owned_process.py": ZONE,
    },
}
#: How a component's comment begins in the manifest: its name, then the lock's date.
_NOTE = re.compile(r"# (\w+) \(lock (\d{4}-\d{2}-\d{2})\)\.")


def _zone() -> pz.Zone:
    found = pz.manifest()
    assert not found.unreadable, found.unreadable
    return next(z for z in found.zones if z.name == ZONE)


@functools.lru_cache(maxsize=1)
def _tracked() -> Tuple[str, ...]:
    out = subprocess.run(["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True, check=True)
    return tuple(line for line in out.stdout.splitlines() if line)


def _zone_lines() -> List[str]:
    """The manifest's own lines for the zone, comments included."""
    lines = pz.MANIFEST.read_text(encoding="utf-8").splitlines()
    body = lines[lines.index(f"  {ZONE}:") + 1:]
    end = next((i for i, line in enumerate(body) if line.strip() and not line.startswith("    ")), len(body))
    return body[:end]


def _notes() -> Dict[str, str]:
    """Each component's comment in the zone, by the name it begins with: the
    line that names it and the lock's date, and the comment lines after it."""
    notes: Dict[str, str] = {}
    name = ""
    for line in _zone_lines():
        text = line.strip()
        began = _NOTE.match(text)
        if began:
            name = began.group(1)
            notes[name] = ""
        elif not text.startswith("#"):
            name = ""
        if name:
            notes[name] += text.lstrip("#") + "\n"
    return notes


# -- the list -----------------------------------------------------------------------------------

def test_the_zone_names_the_operators_list_in_the_locks_order():
    zone = _zone()
    assert zone.components == tuple(LOCK) and zone.why


def test_every_path_of_the_zone_matches_a_tracked_file_that_no_other_zone_holds():
    tracked = _tracked()
    assert tracked, "git lists no file: the walk is broken, not the zone"
    for entry in _zone().paths:
        held = [rel for rel in tracked if pz._glob(entry).match(rel.casefold())]
        assert held, f"{ZONE} names {entry!r}, which matches no tracked file"
        assert [rel for rel in held if pz.zone_of_name(rel).zone != ZONE] == [], entry


def test_the_zone_holds_only_what_the_lock_names():
    """A path here that no component accounts for would make something Tier 0
    that the operator did not."""
    named = [rel for files in LOCK.values() for rel, zone in files.items() if zone == ZONE]
    named.append(Path(__file__).resolve().relative_to(REPO).as_posix())         # this test, which holds the list
    unnamed = [entry for entry in _zone().paths if not any(pz._glob(entry).match(rel.casefold()) for rel in named)]
    assert unnamed == []


def test_each_component_is_held_or_said_to_be_not_built():
    tracked, notes = set(_tracked()), _notes()
    assert list(notes) == list(LOCK)                       # each has its comment, in the list's order
    for component, files in LOCK.items():
        assert f"(lock {LOCKED_ON})" in notes[component], component
        if not files:
            assert "not built" in notes[component].casefold(), component
        for rel, zone in files.items():
            assert rel in tracked, rel
            hit = pz.zone_of_name(rel)
            assert hit is not None and hit.zone == zone, (component, rel)


# -- the engine's gates -------------------------------------------------------------------------

def test_the_operation_gate_reports_instead_of_planning_a_change_to_tier0():
    found = pz.pre_plan_violations(["backend/core/owned_process.py", "backend/core/app_hands.py",
                                    "backend/core/ouroboros/aegis/daemon.py"], REPO)
    assert [(v.path, v.zone) for v in found] == [("backend/core/owned_process.py", ZONE),
                                                 ("backend/core/ouroboros/aegis/daemon.py", ZONE)]


def test_the_engines_edit_tools_refuse_tier0():
    from backend.core.ouroboros.governance import tool_executor as te

    for rel in ("backend/core/owned_process.py", "backend/audio/mac_audio_daemon.py", "scripts/voice/audio_models.json",
                "backend/core/ouroboros/cli/ov.py", "Backend/Core/Voice_Activity.PY",
                "backend/core/ouroboros/aegis/a_door_not_yet_written.py"):
        assert f"protected zone {ZONE!r}" in (te._is_protected_path(rel) or ""), rel


def test_the_change_gate_refuses_a_change_to_tier0(repo):
    """What the engine's commit, its promotion and its pull request all ask first."""
    held = {"backend/core/owned_process.py": "HELD = 1\n",
            "backend/core/ouroboros/aegis/a_door_not_yet_written.py": "OPEN = True\n"}
    for rel, text in held.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    (repo / "docs/notes.md").write_text("changed\n")                             # an open file beside them
    git(repo, "add", "-A")
    stopped = asyncio.run(pz.gate_change(repo, "HEAD"))
    assert sorted(stopped) == sorted(f"{rel} (added): {ZONE} -- {_zone().why}" for rel in held)


def test_a_new_test_of_a_tier0_module_is_still_the_engines_to_land():
    """Most of what the engine lands is new tests (``tests_only``): the zone
    holds the modules, not a test written beside them."""
    new = ["tests/core/test_owned_process_more.py", "tests/audio/test_mac_audio_daemon_more.py",
           "tests/test_budget_state_machine.py"]
    assert [pz.zone_of_name(rel) for rel in new] == [None] * len(new)
    assert pz.is_production_code(new) == [] and pz.pre_plan_violations(new, REPO) == []
