"""One answer for "is this app's window ever read": the protected apps, asked by the screen gate too.

§114.8 defect 3 (paper edition 2026-12-08; walkthroughs s82, s88 §4). When
the O+V vision sensor was retired (``26eeb7499c``) its app denylist check
went with it, and the ghost-display observer asked only the screen gate,
whose ``sensitive_app_classes`` named credential managers but not Mail,
Messages or Signal. Their windows on JARVIS's display were OCR'd, redacted
and kept for a day, while ``protected_apps`` said their frames are dropped
before OCR. Two lists, disagreeing.

Now ``protected_apps.is_protected_app`` is the one answer -- its fixed
denylist, the policy's ``sensitive_app_classes`` and the user's
``forbidden_app`` memories -- and the gate's ``sensitive_app_class`` check
asks it. Whatever one says, the other says.

No screen, worker, OCR engine or stream is touched: the display, the worker
and OCR are stand-ins; files go to tmp_path.
"""
from __future__ import annotations

import asyncio
import logging
import types

import numpy as np
import pytest

from backend.core import frame_gate as fg
from backend.core import ghost_geometry, ghost_sight
from backend.core import ghost_watch_ladder as ladder
from backend.core import policy_file, preference_files, protected_apps
from backend.vision import ghost_observation as go

CLEAN_VIEW = {"ok": True, "truncated": False, "elements": [{"id": "e1", "label": "Inbox", "kind": "button"}]}
#: Apps only the policy's patterns name (not on the fixed denylist).
POLICY_ONLY = ("com.lastpass.LastPass", "com.dashlane.dashlanephonefinal", "org.keepassxc.keepassxc",
               "com.apple.Passwords")
NEUTRAL = ("com.apple.TextEdit", "com.apple.Notes", "com.microsoft.VSCode")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """The user's own memories never decide a test; nothing registered or tainted carries over."""
    from backend.core import tainted_fields
    monkeypatch.setenv("JARVIS_OV_STATE_DIR", str(tmp_path / "ws"))
    preference_files.reset_for_tests()
    protected_apps.register_provider(None)
    tainted_fields.reset_for_tests()
    ladder.reset_for_tests()
    yield
    preference_files.reset_for_tests()
    protected_apps.register_provider(None)
    tainted_fields.reset_for_tests()
    ladder.reset_for_tests()


def clean(bundle_id):
    return fg.FrameFacts(images=[], ax_view=CLEAN_VIEW, secure_input=types.SimpleNamespace(enabled=False),
                         bundle_id=bundle_id, mark_before=(1, 5), mark_after=(1, 5))


def refused_as_protected(caller, bundle_id):
    verdict = fg.evaluate_frame_egress(caller, clean(bundle_id))
    assert verdict.allowed or verdict.reason is fg.Reason.SENSITIVE_APP, verdict
    return not verdict.allowed


# ------------------------------------------------------------------ the gate asks the one answer
@pytest.mark.parametrize("app", sorted(protected_apps.DENYLIST))
def test_every_app_on_the_fixed_denylist_is_refused_by_the_screen_gate(app):
    for spelled in (app, app.upper()):
        assert refused_as_protected("vision_sensor", spelled)
        assert refused_as_protected("ghost_watch", spelled)


@pytest.mark.parametrize("app", POLICY_ONLY)
def test_every_app_the_policy_names_sensitive_is_a_protected_app(app):
    assert protected_apps.is_protected_app(app) is True


def test_an_app_the_user_forbade_is_refused_by_the_screen_gate():
    assert not refused_as_protected("vision_sensor", "com.bank.app")
    protected_apps.register_provider(lambda: ["com.bank.app"])
    assert refused_as_protected("vision_sensor", "com.bank.app")


def test_the_gate_and_the_protected_apps_never_disagree():
    protected_apps.register_provider(lambda: ["com.user.forbidden"])
    apps = (*sorted(protected_apps.DENYLIST), *POLICY_ONLY, *NEUTRAL, "com.user.forbidden")
    for app in apps:
        assert refused_as_protected("vision_sensor", app) is protected_apps.is_protected_app(app), app


def test_an_unknown_caller_is_refused_a_protected_apps_window():
    for caller in ("a caller nobody declared", ""):
        verdict = fg.evaluate_frame_egress(caller, clean("com.apple.MobileSMS"))
        assert (verdict.allowed, verdict.reason, verdict.profile) == (False, fg.Reason.SENSITIVE_APP, "strict_sent")


# ------------------------------------------------------------------ failing closed
def _sensitive_classes(monkeypatch, value):
    real = policy_file.section

    def section(name):
        found = real(name)
        if name != "vision_egress":
            return found
        return {**found, "mask_gate": {**found["mask_gate"], "sensitive_app_classes": value}}
    monkeypatch.setattr(policy_file, "section", section)


@pytest.mark.parametrize("broken", [None, "com.1password.*", ["", "x"], [3]])
def test_unreadable_sensitive_classes_make_every_app_protected_said_once(monkeypatch, caplog, broken):
    assert protected_apps.is_protected_app("com.apple.TextEdit") is False      # readable: an ordinary app is not
    _sensitive_classes(monkeypatch, broken)
    with caplog.at_level(logging.WARNING, logger="backend.core.protected_apps"):
        assert all(protected_apps.is_protected_app(app) for app in NEUTRAL)
    said = [r for r in caplog.records if r.name == "backend.core.protected_apps" and r.levelno >= logging.WARNING]
    assert len(said) == 1
    verdict = fg.evaluate_frame_egress("vision_sensor", clean("com.apple.TextEdit"))
    assert (verdict.allowed, verdict.reason) == (False, fg.Reason.POLICY)


def test_a_policy_that_cannot_be_read_at_all_protects_every_app(monkeypatch):
    def unreadable(name):
        raise OSError("the policy file is gone")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert protected_apps.is_protected_app("com.apple.TextEdit") is True


# ------------------------------------------------------------------ JARVIS's display: dropped before OCR
GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 6, 4),
                                     visible=(1440, 0, 6, 4), scale=None)
BOUNDS = go.Settings(display_scope="ghost_only", settle_quiet_s=0.05, settle_first_ask_s=0.01, ax_timeout_s=1.0,
                     text_max_chars=4000, drop_text_on_secret_hit=True, max_files=64,
                     max_total_bytes=64 * 1024 * 1024, ttl_s=86400.0)


@pytest.fixture
def ghost(tmp_path, monkeypatch):
    def peek(display_id, *, encode=True):
        return ghost_sight.Sight("", (6, 4), (6, 4), 100.0, True, np.full((4, 6, 3), 9, dtype=np.uint8), 7, 1)
    monkeypatch.setattr(ghost_sight, "peek", peek)
    monkeypatch.setattr(ghost_sight, "changed_since", lambda display_id, at: False)
    monkeypatch.setattr(ghost_sight, "geometry_of", lambda display_id: GHOST)
    monkeypatch.setattr(go, "settings", lambda: BOUNDS)
    log = []

    async def ax_view(window, timeout_s):
        log.append("ax_view")
        return CLEAN_VIEW

    def note(name, value):
        def step(*args):
            log.append(name)
            return value
        return step
    ring = go.RetentionRing(tmp_path / "kept")
    made = go.Observer(retention=ring, ax_view=ax_view, secure_input=note("secure_input",
                       types.SimpleNamespace(enabled=False)), encode=note("encode", b"\x89PNG-frame"),
                       ocr=note("ocr", "Dear the operator, the meeting moved"), redact=note("redact", ("", False)))
    return made, log, ring


@pytest.mark.parametrize("app", ["com.apple.mail", "com.apple.MobileSMS", "org.whispersystems.signal-desktop"])
def test_a_protected_apps_window_on_jarvis_display_is_dropped_before_ocr(ghost, app):
    made, log, ring = ghost
    seen = asyncio.run(made.observe(21, go.Window(812, 4411, app, (1440, 0, 6, 4))))
    assert seen.verdict.allowed is False and seen.verdict.reason is fg.Reason.SENSITIVE_APP
    assert (seen.text, seen.retained_frame_path, seen.tier2_eligible) == ("", None, False)
    assert not {"encode", "ocr", "redact"} & set(log)
    assert not ring.root.exists() or not list(ring.root.iterdir())
