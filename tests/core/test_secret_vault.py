"""A secret said in a live turn reaches the cloud as a placeholder, is typed
for real only into a local field, is never said aloud or kept, and is gone
when the turn ends. Barge-in mid-stream settles to what was written.

Nothing here reaches a provider, speaks, or types: the actuator, the stream
and macOS's app lookups are stand-ins.
"""
from __future__ import annotations

import asyncio
import inspect
import json
from types import SimpleNamespace

import pytest

from backend.core import app_hands
from backend.core import paid_prices as pp
from backend.core import secret_vault as sv
from backend.core import spend_ledger as sl
from backend.core import voice_brain_lane as lane
from backend.core.ouroboros.governance.egress_redactor import REDACTED
from tests.support import fake_credentials as fake

M = 1_000_000
CODE_SAID = "my verification code is 4 3 9 1 8 2, type it into the form"
CARD_SAID = "my card number is 4111 1111 1111 1111"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    yield path
    asyncio.run(sl.close_ledger())


@pytest.fixture
def macos(monkeypatch):
    """Which app is which, and which apps send text away: decided by the test."""
    state = SimpleNamespace(bundle="com.apple.textedit", senders={"com.apple.safari", "com.apple.mail",
                                                                   "com.apple.mobilesms"})
    monkeypatch.setattr(sv, "_bundle_of", lambda app, pid: state.bundle)
    monkeypatch.setattr(sv, "_send_away_handlers", lambda: frozenset(state.senders))
    return state


# ------------------------------------------------------------------ going out
def test_a_spoken_secret_leaves_as_this_turns_placeholder_and_the_same_one_each_time():
    with sv.turn_scope() as vault:
        out = sv.tokenized(CODE_SAID)
        again = sv.tokenized("so that is 439182 then", sv.known_values(CODE_SAID))
    [token] = sv.TOKEN.findall(out)
    assert "4 3 9 1 8 2" not in out and "type it into the form" in out
    assert token[0] == "spoken_code" and sv.TOKEN.search(out).group(0) in again    # a repeat, the same placeholder
    assert "439182" not in again
    assert vault.values() == frozenset() and not vault.open                         # gone at the turn's end


def test_outside_a_turn_a_secret_is_removed_not_held():
    assert sv.current() is None
    out = sv.tokenized(CODE_SAID)
    assert REDACTED in out and not sv.has_tokens(out) and "4 3 9 1 8 2" not in out


def test_keys_are_removed_never_held():
    with sv.turn_scope() as vault:
        out = sv.tokenized(f"use {fake.ANTHROPIC_KEY} for this")
        held = vault.values()
    assert fake.ANTHROPIC_KEY not in out and REDACTED in out and held == frozenset()


def test_a_placeholder_cannot_be_guessed_or_reused_by_another_turn():
    with sv.turn_scope():
        first = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
    with sv.turn_scope():
        second = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        assert sv.current().value(first) is None                     # the old turn's means nothing here
    assert first != second and len(first.split(":")[-1].rstrip("]")) == 26


def test_what_is_typed_and_read_back_is_swapped_again_in_the_next_look():
    """The field now holds the secret: a later view of the window carries the
    digits. They leave as the same placeholder, though no cue names them."""
    with sv.turn_scope():
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        view = json.dumps({"elements": [{"id": "e4", "kind": "field", "value": "439182"}]})
        out = lane._outbound_now({"messages": [{"role": "user", "content": view}]})
    assert "439182" not in json.dumps(out) and token in json.dumps(out)


def test_unreadable_text_does_not_leave_and_nothing_is_priced_or_held(ledger, monkeypatch):
    from backend.core.ouroboros.governance import spoken_secrets

    def broken(*_a, **_k):
        raise RuntimeError("reader failed")
    monkeypatch.setattr(spoken_secrets, "spans", broken)
    priced = []
    monkeypatch.setattr(pp, "price_of", lambda *a: priced.append(a))

    async def go():
        async with lane.paid_call("claude", "claude-haiku-5-5", job="t", payload=[{"role": "user", "content": "hi"}],
                                  max_output_tokens=10, decision=lane.LaneDecision(True, "test")):
            pytest.fail("unreadable text must not be sent")
    with pytest.raises(lane.BrainFault) as fault:
        asyncio.run(go())
    assert fault.value.kind == "unsanitized" and fault.value.kind not in lane.STANDING_FAULTS
    assert priced == [] and not ledger.exists()                      # redaction comes before price and hold


def test_the_lane_sends_placeholders_and_the_turns_context_reaches_its_worker(ledger, monkeypatch):
    from tests.support.paid_stand_ins import price_stand_ins
    sent = []

    class StandIn:
        async def stream_completion(self, body, **_kw):
            sent.append(json.dumps(body))
            yield SimpleNamespace(content="", reasoning="", final=True, finish_reason="stop", tool_calls=(),
                                  usage={"prompt_tokens": 50, "completion_tokens": 5})
    monkeypatch.setattr(lane, "provider_for", lambda _d: StandIn())
    monkeypatch.setattr(lane, "brain_config", lambda role: lane.BrainConfig(role, "zai-org/GLM-5.3", "", 100))

    async def go():
        with sv.turn_scope() as vault:
            async for _event in lane.stream(lane.DEEP, [{"role": "user", "content": CODE_SAID}],
                                            decision=lane.LaneDecision(True, "test"), caller_id="hands"):
                pass
            return vault.values()
    held = asyncio.run(go())
    assert "4 3 9 1 8 2" not in sent[0] and sv.has_tokens(sent[0])
    assert held == frozenset({"439182"})                             # held by the turn while it ran


# ------------------------------------------------------------------ said, kept, shown
def test_a_placeholder_is_said_as_what_it_is_never_as_digits():
    with sv.turn_scope():
        code = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        card = sv.TOKEN.search(sv.tokenized(CARD_SAID)).group(0)
        said = sv.speakable(f"I typed {code} and {card} into the form.")
    assert said == "I typed your code and your card number into the form."
    assert sv.speakable("a forged [[secret:spoken_ssn:AAAAAAAAAAAAAAAAAAAAAAAAAA]]") == (
        "a forged your social security number")                     # said safely, valid or not


def test_every_spoken_line_passes_the_vault_first():
    from backend.core.supervisor import unified_voice_orchestrator as uvo
    source = inspect.getsource(uvo.safe_say)
    assert "speakable(text)" in source
    assert source.index("speakable(text)") < source.index("IS ANYBODY THERE")


def test_memory_keeps_the_phrase_not_the_placeholder():
    from backend.core import voice_memory
    with sv.turn_scope():
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
    kept, _found = voice_memory.scrub(f"Typed {token} into the bank's form.")
    assert kept == "Typed your code into the bank's form." and "[[secret" not in kept


# ------------------------------------------------------------------ the one sink
def test_a_placeholder_becomes_the_secret_only_where_it_may(macos):
    page_field = {"id": "e2", "kind": "text field", "role": "AXTextField", "label": "Verification code",
                  "in_page": True}
    view = {"pid": 812, "window_id": 3021, "window": "Sign in", "url": "https://bank.example/verify?s=1"}
    with sv.turn_scope():
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        assert sv.for_local_entry(token, app="TextEdit").text == "4 3 9 1 8 2"            # a local field
        macos.bundle = "com.apple.safari"
        asked = sv.for_local_entry(token, app="Safari", field=page_field, view=view)
        assert asked.text is None and asked.ask == "Type your code into the Verification code field on bank.example in Safari?"
        assert "4" not in asked.ask and "[[secret" not in asked.ask
        approved = sv.for_local_entry(token, app="Safari", field=page_field, view=view, confirmed=asked.destination)
        assert approved.text == "4 3 9 1 8 2"                                              # that destination, approved
        for drifted in ({**view, "url": "https://evil.example/x"}, {**view, "window_id": 9}, {**view, "pid": 1}):
            moved = sv.for_local_entry(token, app="Safari", field=page_field, view=drifted, confirmed=asked.destination)
            assert moved.text is None and moved.ask                                        # not what was approved
        other = sv.for_local_entry(token, app="Safari", field={**page_field, "label": "Search"}, view=view,
                                   confirmed=asked.destination)
        assert other.text is None
        for never in ({**page_field, "in_page": False},                                    # the address bar
                      {**page_field, "role": "AXSearchField"}, {**page_field, "subrole": "AXSearchField"},
                      {**page_field, "subrole": "AXSecureTextField"}, {**page_field, "secure": True}):
            refused = sv.for_local_entry(token, app="Safari", field=never, view=view, confirmed=asked.destination)
            assert refused.text is None and refused.refusal and not refused.ask, never
        macos.bundle = "com.apple.textedit"
        assert sv.for_local_entry(token, app="TextEdit", outbound=True).refusal                # a message
        macos.bundle = None
        assert sv.for_local_entry(token, app="Mystery").refusal                                # unknown: refused
        macos.bundle = "com.apple.textedit"
        forged = "[[secret:spoken_code:AAAAAAAAAAAAAAAAAAAAAAAAAA]]"
        assert sv.for_local_entry(forged, app="TextEdit").refusal                              # not this turn's
    assert sv.for_local_entry(token, app="TextEdit").refusal                                   # the turn is over
    assert sv.for_local_entry("plain words", app="Safari").text == "plain words"               # nothing to redeem


def test_the_send_away_apps_are_asked_of_macos_not_listed():
    source = inspect.getsource(sv._send_away_handlers)
    assert "LSCopyAllHandlersForURLScheme" in source and "safari" not in source.lower()


class Actuator:
    def __init__(self):
        self.requests = []

    async def request(self, cmd):
        self.requests.append(cmd)
        return {"ok": True}


def _type(text, element):
    actuator = Actuator()
    done = asyncio.run(app_hands._act(actuator, "TextEdit", {"view": 3}, {"op": "type", "text": text, "mode": "replace_all"}, element))
    return done, actuator.requests


def test_the_hands_type_the_real_value_into_the_field_and_nothing_else(macos):
    field = {"id": "e2", "kind": "field", "can": ["set"]}
    with sv.turn_scope():
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        done, requests = _type(f"{token}", field)
        assert done == {"ok": True}
        assert requests == [{"cmd": "ax_act", "view": 3, "id": "e2", "op": "set", "text": "4 3 9 1 8 2", "mode": "replace_all"},
                            {"cmd": "ax_pin", "view": 3, "id": "e2"}]          # kept: it now shows the secret
        macos.bundle = "com.apple.mail"
        done, requests = _type(token, field)
        assert done["ok"] is False and requests == []               # refused before anything is sent to the app
        macos.bundle = "com.apple.textedit"
        done, requests = _type(token, {**field, "secure": True})
        assert done["ok"] is False and requests == []
    done, requests = _type(token, field)                            # after the turn
    assert done["ok"] is False and requests == []


def test_the_approval_wording_names_the_secret_never_shows_it():
    with sv.turn_scope():
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        said = app_hands._said({"op": "type", "text": token}, {"id": "e2", "kind": "field", "label": "Code"},
                               "TextEdit")
    assert said == 'In TextEdit: type "your code" into the field "Code"'


# ------------------------------------------------------------------ a barge-in mid-stream
def test_a_stream_cut_before_its_report_settles_to_the_prompt_and_what_it_wrote(ledger, monkeypatch):
    from tests.support.paid_stand_ins import price_stand_ins  # noqa: F401  (models here are priced already)

    class CutShort:
        async def stream_completion(self, body, **_kw):
            yield SimpleNamespace(content="The weather today is", reasoning="", final=False)
            await asyncio.sleep(30)                                 # the user talks over it here
            yield SimpleNamespace(content="never", reasoning="", final=True, usage={})
    monkeypatch.setattr(lane, "provider_for", lambda _d: CutShort())
    monkeypatch.setattr(lane, "brain_config", lambda role: lane.BrainConfig(role, "zai-org/GLM-5.3", "", 2000))
    messages = [{"role": "user", "content": "what's the weather"}]

    async def go():
        async def listen():
            async for _event in lane.stream(lane.DEEP, messages, decision=lane.LaneDecision(True, "test"),
                                            caller_id="voice"):
                pass
        task = asyncio.ensure_future(listen())
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
    import sqlite3
    db = sqlite3.connect(str(ledger))
    [(state, reserved, actual, detail)] = db.execute("SELECT state, reserved_usd, actual_usd, detail FROM holds").fetchall()
    db.close()
    ceiling = lane.prompt_ceiling_tokens(lane._outbound_now(messages))
    written = len("The weather today is".encode())
    assert state == "settled" and "cut short" in json.loads(detail)["settled_at"]
    assert actual == pytest.approx((ceiling * 1.40 + written * 4.40) / M)
    assert actual < reserved / 10                                   # not the 2000-token worst case


def test_a_real_report_is_recorded_as_billed_even_above_the_hold(ledger):
    async def go():
        async with lane.paid_call("doubleword", "zai-org/GLM-5.3", job="t", payload=[{"role": "user", "content": "x"}],
                                  max_output_tokens=10, decision=lane.LaneDecision(True, "test")) as call:
            call.sent()
            call.report(pp.Usage(input=10_000, output=5_000))       # more than the bound said it could be
            return call.hold.reserved_usd
    reserved = asyncio.run(go())
    import sqlite3
    db = sqlite3.connect(str(ledger))
    [(actual,)] = db.execute("SELECT actual_usd FROM holds").fetchall()
    db.close()
    assert actual == pytest.approx((10_000 * 1.40 + 5_000 * 4.40) / M) and actual > reserved


def test_the_off_loop_worker_sees_the_callers_context():
    import contextvars

    from backend.core.async_offload import call_off_loop
    marker = contextvars.ContextVar("marker", default="none")

    async def go():
        marker.set("this turn")
        return await call_off_loop(marker.get)
    assert asyncio.run(go()) == "this turn"


def test_an_estimate_never_settles_above_what_was_held(ledger):
    """A stream that reported a larger prompt than the ceiling and was then
    cut: the estimate is capped at the hold (only a full report may exceed it)."""
    async def go():
        with pytest.raises(asyncio.CancelledError):
            async with lane.paid_call("doubleword", "zai-org/GLM-5.3", job="t",
                                      payload=[{"role": "user", "content": "x"}], max_output_tokens=10,
                                      decision=lane.LaneDecision(True, "test")) as call:
                call.sent()
                call.report_input(pp.Usage(input=1_000_000))
                raise asyncio.CancelledError()
        return call.hold.reserved_usd
    reserved = asyncio.run(go())
    import sqlite3
    db = sqlite3.connect(str(ledger))
    [(state, actual)] = db.execute("SELECT state, actual_usd FROM holds").fetchall()
    db.close()
    assert state == "settled" and actual == pytest.approx(reserved)


# ------------------------------------------------------------------ approved typing into a send-away app (0b-2a)
class Gate:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    async def confirm(self, audit, goal=""):
        self.asked.append([s.text for s in audit.risky_steps])
        return self.answer

    def kill_switch_active(self):
        return False


class Browser:
    """A stand-in actuator for a browser window: the view it shows next is the test's."""

    def __init__(self, next_view):
        self.requests, self.next_view = [], next_view

    async def request(self, cmd):
        self.requests.append(cmd)
        if cmd["cmd"] == "ax_view":
            return self.next_view
        if cmd["cmd"] == "ax_pin":
            return {"ok": True, "pin": "p1"}
        return {"ok": True}


PAGE_FIELD = {"id": "e7", "kind": "text field", "role": "AXTextField", "label": "Verification code",
              "can": ["set"], "in_page": True}
BANK = {"ok": True, "view": 4, "pid": 812, "window_id": 3021, "window": "Sign in", "url": "https://bank.example/v",
        "elements": [PAGE_FIELD]}


def _type_in_browser(token, gate, next_view):
    actuator = Browser(next_view)
    done = asyncio.run(app_hands._act(actuator, "Safari", BANK, {"op": "type", "text": token, "mode": "replace_all"}, PAGE_FIELD,
                                      gate=gate))
    return done, actuator.requests


def test_a_page_field_in_a_browser_is_typed_into_once_the_user_approves_it(macos):
    macos.bundle = "com.apple.safari"
    gate = Gate(True)
    with sv.turn_scope() as vault:
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        done, requests = _type_in_browser(token, gate, {**BANK, "view": 5})
        taints = vault.taints()
    assert gate.asked == [["Type your code into the Verification code field on bank.example in Safari?"]]
    assert done == {"ok": True}                                    # said back as done, nothing more
    sets = [r for r in requests if r["cmd"] == "ax_act"]
    assert sets == [{"cmd": "ax_act", "view": 5, "id": "e7", "op": "set", "text": "4 3 9 1 8 2", "mode": "replace_all"}]  # the re-read view
    assert {"cmd": "ax_pin", "view": 5, "id": "e7"} in requests and taints == (("p1", 812, 3021),)
    assert not [r for r in requests if r["cmd"] in ("type", "pbcopy")]   # no clipboard


def test_without_a_yes_nothing_is_typed(macos):
    macos.bundle = "com.apple.safari"
    with sv.turn_scope():
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        done, requests = _type_in_browser(token, Gate(False), {**BANK, "view": 5})
        no_gate, no_gate_requests = _type_in_browser(token, None, {**BANK, "view": 5})
    assert done["ok"] is False and "not approved" in done["error"] and requests == []
    assert no_gate["ok"] is False and no_gate_requests == []


@pytest.mark.parametrize("drift", [{"url": "https://evil.example/v"}, {"window_id": 4999}, {"pid": 913},
                                   {"elements": []}, {"ok": False}])
def test_a_destination_that_changed_while_asking_gets_nothing(macos, drift):
    macos.bundle = "com.apple.safari"
    with sv.turn_scope():
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        done, requests = _type_in_browser(token, Gate(True), {**BANK, "view": 5, **drift})
    assert done["ok"] is False and done["error"].startswith("approval_target_changed")
    assert not [r for r in requests if r["cmd"] in ("ax_act", "type_unicode", "enter_text")]


def test_a_browsers_own_fields_are_never_offered(macos):
    macos.bundle = "com.apple.safari"
    gate = Gate(True)
    address = {**PAGE_FIELD, "in_page": False, "label": "Address and search bar"}
    with sv.turn_scope():
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        done = asyncio.run(app_hands._act(Browser(BANK), "Safari", BANK, {"op": "type", "text": token, "mode": "replace_all"}, address,
                                          gate=gate))
    assert done["ok"] is False and gate.asked == []


def test_after_a_secret_is_typed_no_screenshot_leaves_this_turn(macos, ledger, monkeypatch):
    from backend.vision.local_vision_client import LocalVisionClient
    with sv.turn_scope():
        assert sv.frames_leave_unmasked() is None
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        done, _requests = _type(token, {"id": "e2", "kind": "field", "can": ["set"]})
        assert done == {"ok": True} and sv.frames_leave_unmasked()

        async def paid():
            async with lane.paid_call("claude", "claude-haiku-5-5", job="t", max_output_tokens=10,
                                      decision=lane.LaneDecision(True, "test"),
                                      payload=[{"role": "user", "content": [
                                          {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                                       "data": "AAAA"}}]}]):
                pytest.fail("a frame must not leave")
        with pytest.raises(lane.BrainFault) as fault:
            asyncio.run(paid())
        monkeypatch.setattr(LocalVisionClient, "enabled", property(lambda self: True))
        monkeypatch.setattr(LocalVisionClient, "model", property(lambda self: "m"))
        client = LocalVisionClient.__new__(LocalVisionClient)
        answer = asyncio.run(client.chat([{"role": "user", "content": "look"}]))
    assert fault.value.kind == "unsanitized" and "no screenshot" in fault.value.detail
    assert answer.ok is False and answer.error.startswith("withheld:")
    # The turn is over and its vault wiped -- but the digits are still on the
    # screen: the next request's screenshots are withheld too, until a capture
    # can mask the field or it is gone (backend/core/tainted_fields.py).
    assert sv.frames_leave_unmasked() is not None


def test_the_hands_are_told_what_a_placeholder_is():
    assert "[[secret:<kind>:<id>]]" in app_hands._SYSTEM and "exactly as it is" in app_hands._SYSTEM


def test_an_approval_that_cannot_be_asked_is_a_no(macos):
    class Broken(Gate):
        async def confirm(self, audit, goal=""):
            raise RuntimeError("approval channel down")
    macos.bundle = "com.apple.safari"
    with sv.turn_scope():
        token = sv.TOKEN.search(sv.tokenized(CODE_SAID)).group(0)
        done, requests = _type_in_browser(token, Broken(True), {**BANK, "view": 5})
    assert done["ok"] is False and requests == []


class _Running:
    def __init__(self, name, bundle):
        self.name, self.bundle = name, bundle

    def localizedName(self):
        return self.name

    def bundleIdentifier(self):
        return self.bundle


def test_the_app_typed_into_is_named_from_the_apps_running_now(monkeypatch):
    """Not AppKit's list, which froze at its first answer: an app opened since is found."""
    from backend.ghost_hands import running_apps
    now = [_Running("Finder", "com.apple.finder")]
    monkeypatch.setattr(running_apps, "running", lambda: list(now))
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: "com.tinyspeck.slackmacgap" if pid == 77 else "")
    assert sv._bundle_of("TextEdit", None) is None
    now.append(_Running("TextEdit", "com.apple.TextEdit"))                # opened after the first ask
    assert sv._bundle_of("textedit", None) == "com.apple.textedit"
    assert sv._bundle_of("com.apple.textedit", None) == "com.apple.textedit"
    assert sv._bundle_of("anything", 77) == "com.tinyspeck.slackmacgap"   # by pid first
    assert sv._bundle_of("TextEdit", 99) == "com.apple.textedit"          # no app at that pid: by name
