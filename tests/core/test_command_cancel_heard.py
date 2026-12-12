"""What was HEARD of a stopped command becomes its turn record."""
from __future__ import annotations

from backend.core import command_cancel as cc
from backend.core.command_identity import command_scope


def setup_function() -> None:
    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()


def test_heard_text_falls_back_to_what_was_voiced() -> None:
    assert cc.heard_text("x", "Every sentence handed to the voice.") == "Every sentence handed to the voice."
    cc.note_heard("x", "Every  sentence", word_index=1, source="t")
    assert cc.heard_text("x", "ignored") == "Every sentence"
    with command_scope("x"):
        assert cc.heard_text(fallback="no") == "Every sentence"


def test_the_report_body_may_carry_what_was_heard() -> None:
    out = cc.cancel_report({"requestIds": ["a", "b"], "heard": {"a": {"heard_text": "Good evening", "word_index": 1}}})
    assert out["outcomes"] == {"a": "pending", "b": "pending"}
    assert cc.heard_text("a") == "Good evening" and cc.heard_text("b", "-") == "-"
    assert "error" in cc.cancel_report({"heard": {}})


def test_the_ledger_forgets_on_the_command_id_window() -> None:
    ledger = cc.HeardLedger(window=(60.0, 2))
    for k in ("a", "b", "c"):
        ledger.note(k, k)
    assert ledger.get("a") is None and ledger.get("c").text == "c"
