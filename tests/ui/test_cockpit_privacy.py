"""The cockpit never shows or stores raw audio or pixels (cockpit spec §2
privacy, §18.1; checklist 2026-12-09: "no test found").

"Raw audio and screen pixels are never shown or stored by the cockpit; only
the sense ledgers' derived facts are." Held here structurally, at each place
a buffer would have to pass, against the real modules with harmless events:

* the view model: no field of any of its dataclasses has a type that can hold
  a buffer, and the fold keeps only the facts it names;
* the wire: a view frame and a block frame are JSON, and JSON has no bytes;
* the event spine: what an event says is one bounded line of text, and data
  that is not plain JSON, or is larger than the policy's ``event_max_bytes``,
  is left out and said so;
* a spoken turn's events: only what ``turn_trace.structure`` allows;
* the audio scope: one level per frame, bounded by the policy, no samples.
"""
from __future__ import annotations

import base64
import collections.abc
import dataclasses
import json
import types
import typing
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import event_spine as es, policy_file
from backend.core import turn_spine as ts
from backend.core import turn_trace as tt
from backend.core.ouroboros.ui import block_protocol as bp
from backend.core.ouroboros.ui import cockpit_view_model as vmm
from backend.core.ouroboros.ui import scope_gate, scope_tracker
from backend.core.ouroboros.ui.cockpit_render import plain, render, render_transcript
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, echo, fold, to_wire, with_status

GOLDEN = Path(__file__).parent / "golden" / "cockpit_session.jsonl"
#: What JSON can say, and so all a model, a frame or an event may hold at its leaves.
_JSON = (str, int, float, bool, type(None))
RAW = bytes(range(256))
#: What raw audio or pixels look like once someone has made text of them (built here, never a literal).
BLOB = base64.b64encode(RAW * 4).decode("ascii")
WORDS = "what the user said out loud"


def _ev(seq, kind, ref="", who="O+V", say="said", **data):
    event = {"seq": seq, "kind": kind, "who": who, "say": say, "at": 1000.0 + seq}
    if ref:
        event["id"] = ref
    if data:
        event["data"] = data
    return event


def _leaves(value):
    """Every leaf of a JSON-shaped value; a mapping's keys are leaves too."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _leaves(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def _golden():
    events = [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines() if line]
    return echo(fold(CockpitViewModel(), events), "why did o-83 fail?")


def _full():
    """A model with every kind of part filled: the recorded session, and each fact that is not an event's."""
    worker = vmm.ExecutionNode("w-1", "Body", "write the test", "generate", 1001.0, (vmm.ExecutionNode("w-2"),))
    scope = vmm.AudioScopeView(state=vmm.ACTIVE_VOICE, plane="user", levels=(0.2, 0.9), rx_count=2, last_rx_age_ms=40)
    hints = vmm.HintFacts(needs_you=1, near_cap=vmm.Money(1.0, 2.0), grant_in_use=vmm.Money(0.5, 1.0))
    return with_status(
        _golden(), mode="explore", resting_mode="safe_auto", backlog=4, draft="a draft", provider_names={"claude": "Claude"},
        thinking={"op-0082": "reading the file"}, spend=vmm.Spend(0.25, {"op-0082": 0.25}), hints=hints,
        snake=vmm.Snake(head=9, prey=3, lit=2, alert=True), pulse=vmm.Pulse(0.5, 3, True),
        hint_priority=vmm.HintPriority(left=("needs_you",)), workers={"o-82": (worker,)}, agent_cursor="w-1",
        audio_scope=scope)


# -- the view model -------------------------------------------------------------------------------------

def _named(hint):
    """Every type *hint* names, itself included."""
    yield hint
    for arg in typing.get_args(hint):
        yield from _named(arg)


def _reachable(model, seen):
    """*seen*, with every dataclass *model*'s fields can hold, itself first."""
    if model not in seen:
        seen.append(model)
        for hint in typing.get_type_hints(model).values():
            for part in _named(hint):
                if isinstance(part, type) and dataclasses.is_dataclass(part):
                    _reachable(part, seen)
    return seen


#: Every dataclass reachable from the view model: what a cockpit can hold.
MODELS = _reachable(CockpitViewModel, [])
_UNIONS = (typing.Union, getattr(types, "UnionType", typing.Union))
_SERIES = (tuple, list, set, frozenset, collections.abc.Sequence)
_MAPPINGS = (dict, collections.abc.Mapping)


def _plain(hint) -> bool:
    """Whether a field of this type can hold only text, numbers, flags and
    None -- alone, or in series, text-keyed mappings and the model's own
    dataclasses. A type this does not know (bytes, ``Any``, a bare list, an
    array) is refused: name it here only when it cannot hold a buffer."""
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin is None:
        return hint in _JSON or hint in MODELS
    if origin is typing.Literal:
        return all(isinstance(arg, _JSON) for arg in args)
    if origin in _MAPPINGS:
        return len(args) == 2 and args[0] is str and _plain(args[1])
    if origin in _UNIONS or origin in _SERIES:
        return bool(args) and all(arg is Ellipsis or _plain(arg) for arg in args)
    return False


def test_the_models_checked_are_everything_the_view_model_can_hold():
    named = {model.__name__ for model in MODELS}
    assert MODELS[0] is CockpitViewModel
    assert {"OpView", "Step", "ToolCall", "DiffNote", "Entry", "AudioScopeView", "ExecutionNode"} <= named


@pytest.mark.parametrize("model", MODELS, ids=lambda model: model.__name__)
def test_no_field_of_the_view_model_can_hold_a_buffer(model):
    hints = typing.get_type_hints(model)
    odd = {field.name: hints[field.name] for field in dataclasses.fields(model) if not _plain(hints[field.name])}
    assert not odd, f"{model.__name__} can hold more than text, numbers and flags: {odd}"


@pytest.mark.parametrize("hint", [
    bytes, bytearray, memoryview, object, list, dict, tuple, typing.Any, typing.Optional[bytes], typing.List,
    typing.Tuple[bytes, ...], typing.Tuple[str, bytes], typing.Mapping[str, bytes], typing.Mapping[bytes, str],
    typing.Mapping[str, typing.Any], typing.Tuple[typing.Optional[bytearray], ...]], ids=str)
def test_the_check_refuses_each_type_a_buffer_could_ride_in(hint):
    assert not _plain(hint)


@pytest.mark.parametrize("hint", [
    str, typing.Optional[float], typing.Tuple[str, ...], typing.Mapping[str, int], typing.Optional[CockpitViewModel],
    typing.Mapping[str, typing.Tuple[CockpitViewModel, ...]]], ids=str)
def test_the_check_passes_what_the_view_model_is_made_of(hint):
    assert _plain(hint)


def test_the_fold_keeps_text_numbers_and_flags_whatever_it_is_handed():
    """A buffer handed where a fact belongs is never kept as one: a count or
    a time becomes nothing, a sentence becomes text (how Python writes it)."""
    hostile = {name: RAW for name in ("op_id", "phase", "tool", "exit_code", "duration_s", "out_lines", "ref", "path",
                                      "added", "removed", "reason", "outcome", "commit", "rung", "tokens_in",
                                      "tokens_out", "held_for_restart")}
    kinds = ("op.started", "op.phase", "op.tool", "op.diff", "op.failed", "op.undone", "finding.opened",
             "backlog.filed")
    events = [dict(_ev(n, kind, "o-1", who=RAW, say=RAW), data=hostile) for n, kind in enumerate(kinds, 1)]
    wire = to_wire(fold(CockpitViewModel(), events))
    assert all(isinstance(leaf, _JSON) for leaf in _leaves(wire)) and json.dumps(wire, allow_nan=False)


@pytest.mark.parametrize("kind, ref", [
    ("op.started", "o-1"), ("op.phase", "o-1"), ("op.tool", "o-1"), ("op.diff", "o-1"), ("op.completed", "o-1"),
    ("op.attachment", "o-1"), ("finding.opened", "f-1"), ("incident.opened", "i-1"), ("backlog.filed", ""),
    ("turn.opened", "v-1"), ("turn.look", "v-1"), ("turn.settled", "v-1"), ("sense.turn", ""), ("sight.stopped", ""),
])
def test_what_an_event_carries_beside_its_named_facts_never_reaches_the_cockpit(kind, ref):
    event = _ev(1, kind, ref, pcm=BLOB, pixels=[BLOB], frame={"png": BLOB}, transcript=WORDS, heard=WORDS)
    vm = fold(CockpitViewModel(), [event])
    shown = json.dumps(to_wire(vm)) + "\n".join(plain(line) for line in render(vm, 120, now=1100.0))
    assert BLOB[:32] not in shown and WORDS not in shown


# -- what is drawn, and the wire ------------------------------------------------------------------------

@pytest.mark.parametrize("width", [80, 120])
def test_what_is_drawn_is_styles_and_text(width):
    scope = vmm.AudioScopeView(state=vmm.ACTIVE_VOICE, plane="system", levels=(0.2, 0.9) * 20)
    vm = with_status(_golden(), snake=vmm.Snake(head=10, prey=20, lit=0b11111, alert=True), expanded=True,
                     audio_scope=scope)
    lines = render(vm, width, now=1100.0) + render_transcript(vm, width)
    assert lines and all(isinstance(style, str) and isinstance(text, str) for line in lines for style, text in line)


def test_a_view_frame_is_json_and_every_leaf_of_it_is_plain():
    vm = _full()
    for wire in (to_wire(vm), to_wire(vm, since=0), to_wire(vm, limit=1)):
        assert all(isinstance(leaf, _JSON) for leaf in _leaves(wire))
        assert json.loads(json.dumps(wire, allow_nan=False))["v"] == vmm.WIRE_VERSION


def _bridge(monkeypatch):
    """The attach bridge with one cockpit that renders the view, its socket replaced by a list."""
    from backend.core.ouroboros.battle_test import cockpit_attach, terminal_capabilities
    bridge, sent, writer = cockpit_attach.CockpitAttachBridge(path=Path("/nonexistent/sock")), [], object()
    monkeypatch.setattr(bridge, "_send", lambda w, data, kind: sent.append(json.loads(data)))
    monkeypatch.setattr(terminal_capabilities, "capabilities_for", lambda sid: SimpleNamespace(view=1))
    bridge._clients, bridge._sessions = {writer}, {"a": writer}
    return bridge, sent


def test_the_attach_bridge_cannot_send_a_model_that_holds_a_buffer(monkeypatch):
    bridge, sent = _bridge(monkeypatch)
    held = to_wire(dataclasses.replace(CockpitViewModel(), draft=RAW))      # no builder makes one
    with pytest.raises(TypeError):
        bridge._broadcast_view({"type": "view", "view": held})
    bridge._broadcast_view({"type": "view", "view": to_wire(CockpitViewModel(draft="typed"))})
    assert [frame["view"]["draft"] for frame in sent] == ["typed"]


def test_a_block_frame_that_holds_a_buffer_is_never_encoded():
    clock = bp.BlockClock()
    assert bp.encode_frame(clock.open(bp.TOOL, lines=("ok",), meta={"frame": RAW})) is None
    assert json.loads(bp.encode_frame(clock.open(bp.TOOL, lines=("ok",))))["block"]["lines"] == ["ok"]


# -- the event spine ------------------------------------------------------------------------------------

@pytest.fixture
def spine(tmp_path):
    """A publisher on a ring of its own, under the policy as it ships."""
    found = es.parse(policy_file.section("event_spine"))
    assert found is not None
    made = es.Spine("ov", found, tmp_path / "event_spine")
    made.start()
    yield made
    made.close()


def _written(spine):
    assert spine.flush(5)
    return list(spine.ring.read().events)


@pytest.mark.parametrize("buffer", [RAW, bytearray(RAW), memoryview(RAW)], ids=["bytes", "bytearray", "memoryview"])
def test_a_buffer_in_an_events_data_is_left_out_and_said(spine, buffer):
    assert spine.publish("backlog.filed", "a frame was seen", data={"frame": buffer})
    assert spine.publish("backlog.filed", "a frame was seen", data={"frames": [{"pixels": buffer}], "n": 1})
    written = _written(spine)
    assert len(written) == 2
    assert all("data" not in event and event["data_left_out"] is True and event["say"] == "a frame was seen"
               for event in written)


def test_text_the_size_of_a_frame_is_left_out_by_the_policys_bound(spine):
    blob = base64.b64encode(RAW * (spine.s.event_max_bytes // len(RAW) + 1)).decode("ascii")
    assert len(blob) > spine.s.event_max_bytes
    assert spine.publish("backlog.filed", "large", data={"pcm": blob})
    assert spine.publish("backlog.filed", "small", data={"n": 1})
    large, small = _written(spine)
    assert "data" not in large and large["data_left_out"] is True and blob[:32] not in json.dumps(large)
    assert small["data"] == {"n": 1} and "data_left_out" not in small


def test_what_an_event_says_is_one_bounded_line_of_text(spine):
    assert spine.publish("backlog.filed", RAW) is False and spine.publish("backlog.filed", bytearray(RAW)) is False
    assert spine.publish("backlog.filed", "word\n" * spine.s.say_max_chars)
    (event,) = _written(spine)
    assert spine.refused == 2 and len(event["say"]) == spine.s.say_max_chars and "\n" not in event["say"]


def test_a_kind_the_stream_does_not_name_is_refused(spine):
    assert spine.publish("mic.frame", "raw audio", data={"n": 1}) is False
    assert _written(spine) == [] and spine.refused == 1


def test_the_supervisors_log_line_says_nothing_of_an_events_data():
    event = {"who": "Sight", "id": "f-1", "say": "the screen changed", "refs": ["o-2"],
             "data": {"frame": BLOB, "heard": WORDS}}
    assert es.log_line(event) == "Sight   f-1 the screen changed · o-2"


# -- a spoken turn --------------------------------------------------------------------------------------

LOOK = {"at_ms": 5.0, "caller": "voice", "profile": "strict", "reason": "allowed", "role": "read", "ms": 12.0,
        "ok": True}
ACT = {"at_ms": 9.0, "action": "open_app", "ok": True, "continues": False, "app": "Notes"}
STAGE = {"name": "brain.fast", "start_ms": 1.0, "ms": 20.0, "status": "ok", "id": "s1", "parent": ""}


def _record():
    """A written turn with words and a blob planted wherever its record could keep them."""
    cut = {"kind": "barge_in", "at_ms": 30.0, "heard_tail": WORDS, "unsaid_head": WORDS, "heard_chars": 27}
    return {"schema": "turn_trace.1", "turn_id": "cmd-1", "utterance": "utt-1", "session": "ab",
            "outcome": "answered", "milestones": {"done": 900.0}, "interruption": cut,
            "spans": [dict(STAGE, attrs={"prompt": WORDS}, opened_in=WORDS, said=WORDS)],
            "looks": [dict(LOOK, seen=WORDS, frame=BLOB)], "acts": [dict(ACT, typed=WORDS)],
            "text": WORDS, "reply": WORDS, "closed": [{"unsaid_head": WORDS}], "speech": {"heard": WORDS},
            "audio": BLOB}


def test_a_settled_turn_carries_its_shape_and_none_of_its_words():
    data = ts.settled_data(_record(), continues="v-1")
    flat = json.dumps(data)
    assert WORDS not in flat and BLOB[:32] not in flat
    assert data == {"turn_id": "cmd-1", "utterance": "utt-1", "session": "ab", "outcome": "answered",
                    "milestones": {"done": 900.0}, "unattributed": [], "late": [], "looks": [LOOK], "acts": [ACT],
                    "stages": [STAGE], "interrupted": {"kind": "barge_in", "at_ms": 30.0}, "continues": "v-1"}


def test_a_settled_turn_carries_nothing_structure_does_not_allow():
    record = _record()
    allowed, data = tt.structure(record), ts.settled_data(record)
    assert set(data) - set(allowed) == {"stages", "interrupted"}
    assert all(data[key] == allowed[key] for key in set(data) & set(allowed))
    assert all(set(stage) < set(span) for stage, span in zip(data["stages"], allowed["spans"]))
    assert WORDS not in json.dumps({key: value for key, value in allowed.items() if key != "spans"})


def test_a_turns_opening_and_its_milestones_carry_ids_and_numbers(monkeypatch):
    sent = []
    monkeypatch.setattr(ts, "_spine", lambda: SimpleNamespace(
        publish=lambda kind, say, **fields: sent.append((kind, say, fields["data"])) or True))
    assert ts.opened("v-1", turn_id="cmd-1", utterance="utt-1", session="ab")
    assert ts.milestone("v-1", "first_sound", 412.0)
    assert sent == [(ts.OPENED, "a spoken turn began", {"turn_id": "cmd-1", "utterance": "utt-1", "session": "ab"}),
                    (ts.MILESTONE, "first_sound at 0.4s", {"name": "first_sound", "at_ms": 412.0})]


# -- the audio scope ------------------------------------------------------------------------------------

def test_the_audio_scope_keeps_one_bounded_level_a_frame_and_no_samples():
    found = scope_gate.parse(policy_file.section(scope_gate.SECTION))
    tracker = scope_tracker.ScopeTracker(read=lambda: found, clock=lambda: 1000.0)
    frame = {"type": scope_tracker.LEVEL, "level": 0.5, "plane": "user", "pcm": RAW, "samples": [0.1] * 64}
    for _ in range(found.history_samples + 5):
        assert tracker.on_message(frame)
    view = tracker.view()
    assert view.levels == (0.5,) * found.history_samples
    assert all(isinstance(leaf, _JSON) for leaf in _leaves(dataclasses.asdict(view)))
