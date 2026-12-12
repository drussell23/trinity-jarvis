"""The sight sense: what JARVIS's own display shows to be systematic, read from the kernel's observations (Senses -> O+V item 7).

``vision_sense`` reads the observation ledger the kernel keeps (Ferrari
PR2-5b: structure only) through its own reader, and the labels of a clean
frame's redacted text -- never the text, never pixels -- and finds what
recurs across runs on the one engine (``sense_sensor``). Findings only.

The ledger and its retention folder go to tmp_path; nothing is captured.
"""
from __future__ import annotations

import asyncio
import json
import time
import types
from pathlib import Path

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss
from backend.core.ouroboros.governance.intake.sensors import vision_sense as vs
from backend.vision import observation_ledger as ledger

SIGHT = {"enabled": True, "poll_interval_s": 60.0, "min_sessions": 2, "min_recurrence": 3, "max_proposals": 2,
         "refused": {"ax_unavailable": 1.0, "window_covered": 1.0, "toctou_frame_changed": 0.5},
         "shown": {"traceback": 3.0, "modal_error": 1.0},
         "looks": {"withheld": {"ax_unavailable": 1.0, "policy_unreadable": 2.0},
                   "failed": {"timeout": 1.0, "empty_answer": 1.0},
                   "corrected": {"implicit_correction": 2.0}, "hands_failed": 1.0}}


def record(*, session="run-a", allowed=True, reason="allowed", app="com.apple.Terminal", labels=None,
           text_file=None, at=None):
    entry = {"at": at or time.time(), "session": session, "allowed": allowed, "reason": reason, "bundle_id": app,
             "caller": "vision_sensor", "profile": "strict", "text_file": text_file}
    if labels is not None:
        entry[vs.LABELS] = tuple(labels)
    return entry


@pytest.fixture(autouse=True)
def fresh():
    vs.reset_for_tests()
    yield
    vs.reset_for_tests()


# ------------------------------------------------------------------ the policy
def test_the_shipped_policy_is_read_whole():
    found = vs.policy()
    assert found is not None and found["enabled"] is True and found["min_sessions"] >= 1
    assert "allowed" not in found["refused"] and set(found["refused"]) <= set(ledger.reasons())
    assert set(found["shown"]) <= set(vs.known_labels())
    assert all(w > 0 for w in list(found["refused"].values()) + list(found["shown"].values()))


def _declared(monkeypatch, change):
    real = policy_file.section

    def section(name):
        if name != "vision_sense":
            return real(name)
        out = json.loads(json.dumps(real(name)))
        change(out)
        return out
    monkeypatch.setattr(policy_file, "section", section)


@pytest.mark.parametrize("change, why", [
    (lambda d: d.pop("enabled"), "enabled"),
    (lambda d: d.update(enabled="yes"), "enabled is not yes or no"),
    (lambda d: d.update(poll_interval_s=0), "positive interval"),
    (lambda d: d.update(min_sessions=0), "positive interval"),
    (lambda d: d.update(min_recurrence=0), "positive interval"),
    (lambda d: d.update(max_proposals=0), "positive interval"),
    (lambda d: d.update(refused={"allowed": 1.0}), "'allowed', which is not one of"),
    (lambda d: d.update(refused={"made_up": 1.0}), "'made_up', which is not one of"),
    (lambda d: d.update(refused={"ax_unavailable": 0}), "refused.ax_unavailable is not a positive weight"),
    (lambda d: d.update(refused={"ax_unavailable": True}), "is not a positive weight"),
    (lambda d: d.update(refused={}), "vision_sense.refused is not a mapping"),
    (lambda d: d.update(shown={"screaming": 1.0}), "'screaming', which is not one of"),
    (lambda d: d.pop("shown"), "vision_sense.shown is not a mapping"),
    (lambda d: d.pop("patterns"), "vision_sense.patterns is not a mapping"),
    (lambda d: d.update(patterns={}), "vision_sense.patterns is not a mapping"),
    (lambda d: d.update(patterns={"BadLabel": "x"}), "is not a valid identifier"),
    (lambda d: d.update(patterns={"traceback": {"regex": ""}}), "regex must be a non-empty string"),
    (lambda d: d.update(patterns={"traceback": {"regex": "[unclosed"}}), "invalid regex"),
    (lambda d: d.update(patterns={"traceback": {"regex": "x", "flags": "ignorecase"}}), "must be a sequence"),
    (lambda d: d.update(patterns={"traceback": {"regex": "x", "flags": ["bogus"]}}), "not one of"),
])
def test_a_policy_that_does_not_hold_finds_nothing_and_says_why_once(monkeypatch, caplog, change, why):
    _declared(monkeypatch, change)
    assert vs.policy() is None and vs.policy() is None
    said = [r.getMessage() for r in caplog.records if "nothing is found" in r.getMessage()]
    assert len(said) == 1 and why in said[0]


def test_a_policy_that_held_and_broke_again_is_said_again(monkeypatch, caplog):
    broken = {"now": True}
    _declared(monkeypatch, lambda d: d.pop("shown") if broken["now"] else None)
    vs.policy()
    broken["now"] = False
    assert vs.policy() is not None
    broken["now"] = True
    vs.policy()
    assert sum("nothing is found" in r.getMessage() for r in caplog.records) == 2


# ------------------------------------------------------------------ what is systematic
def test_a_defect_refusal_recurring_across_runs_is_a_finding_by_its_reason_and_app():
    records = [record(session=s, allowed=False, reason="ax_unavailable", app="com.apple.Notes")
               for s in ("a", "a", "b")]
    [found] = vs.clusters(records, SIGHT)
    assert found.key == (vs.REFUSED, "ax_unavailable", "com.apple.Notes")
    assert (found.recurrence, len(found.sessions), found.weight) == (3, 2, 3.0)
    assert vs.describe(found) == ("sight: windows of com.apple.Notes refused at the screen gate (ax_unavailable): "
                                  "3 times in 2 runs")


def test_a_refusal_that_is_right_weighs_nothing():
    records = [record(session=s, allowed=False, reason=r) for s in ("a", "b") for r in ("secure_input_active",
                                                                                     "secure_text_field") * 3]
    assert vs.clusters(records, SIGHT) == []


def test_a_label_on_a_clean_frame_recurring_across_runs_is_a_finding_and_weighs_by_its_kind():
    records = [record(session=s, labels=("traceback", "linter_red")) for s in ("a", "b", "b")]
    [found] = vs.clusters(records, SIGHT)                                # linter_red is not weighed here
    assert found.key == (vs.SHOWN, "traceback", "com.apple.Terminal") and found.weight == 9.0
    assert vs.describe(found) == "sight: com.apple.Terminal showed traceback on JARVIS's display: 3 times in 2 runs"


def test_one_run_or_too_few_times_is_never_a_finding():
    one_run = [record(session="a", allowed=False, reason="window_covered") for _ in range(9)]
    too_few = [record(session=s, allowed=False, reason="window_covered") for s in ("a", "b")]
    assert vs.clusters(one_run, SIGHT) == [] and vs.clusters(too_few, SIGHT) == []


def test_a_record_of_no_run_counts_for_nothing():
    records = [record(session="", allowed=False, reason="window_covered") for _ in range(6)]
    records += [{"not": "a record"}, "nor this"]
    assert vs.clusters(records, SIGHT) == []


def test_a_refused_frame_has_no_label_to_count_and_an_unknown_app_is_said_as_one():
    records = [record(session=s, allowed=False, reason="toctou_frame_changed", app=None, labels=("traceback",))
               for s in ("a", "b", "c")]
    [found] = vs.clusters(records, SIGHT)
    assert found.key == (vs.REFUSED, "toctou_frame_changed", "-") and found.weight == 1.5
    assert "windows of an unknown app" in vs.describe(found)


def test_findings_are_best_first():
    records = ([record(session=s, allowed=False, reason="toctou_frame_changed") for s in ("a", "b", "c")]
               + [record(session=s, labels=("traceback",)) for s in ("a", "b", "c")])
    assert [c.key[0] for c in vs.clusters(records, SIGHT)] == [vs.SHOWN, vs.REFUSED]


# ------------------------------------------------------------------ reading the ledger and the text's labels
@pytest.fixture
def kept(monkeypatch, tmp_path):
    from backend.core import state_dirs
    monkeypatch.setattr(state_dirs, "get", lambda: types.SimpleNamespace(data_dir=tmp_path))
    ledger.reset_for_tests()
    root = tmp_path / "vision" / "observations"
    root.mkdir(parents=True)
    yield root
    ledger.reset_for_tests()


def _keep(root, name, text, *, run=None, **kw):
    if run is not None:
        from backend.core import run_id
        run_id.RUN = run                                                  # the ledger stamps its run's own id
    if text is not None:
        (root / name).write_text(text, encoding="utf-8")
    entry = record(text_file=name, **kw)
    observation = types.SimpleNamespace(
        trust_level="untrusted_screen_observation",
        verdict=types.SimpleNamespace(allowed=entry["allowed"], reason=types.SimpleNamespace(value=entry["reason"]),
                                      caller="vision_sensor", profile="strict"),
        display_id=21, stream_generation=1, content_seq=1, window_id=7, bundle_id=entry["bundle_id"],
        at=entry["at"], text="x" * 5, text_redacted=False, retained_frame_path=None,
        retained_text_path=str(root / name) if text is not None else None, tier2_eligible=entry["allowed"])
    assert ledger.keep_now(observation)


def test_reading_gives_the_text_labels_and_never_the_text(kept):
    _keep(kept, "a.txt", "Traceback (most recent call last):\n  password hunter2")
    _keep(kept, "b.txt", "all fine")
    sense = vs.VisionSense()
    read = sense.read()
    assert [r[vs.LABELS] for r in read] == [("traceback",), ()]
    assert "hunter2" not in json.dumps(read, default=str)                # the text is never carried
    assert all(r["session"] for r in read)                               # every record names its run


def test_a_text_gone_from_the_folder_has_no_labels_and_a_refusal_reads_no_text(kept, monkeypatch):
    _keep(kept, "gone.txt", "Traceback (most recent call last):")
    (kept / "gone.txt").unlink()                                          # the folder is bounded: it went
    _keep(kept, "kept.txt", "Traceback (most recent call last):", allowed=False, reason="window_covered")
    asked = []
    real = ledger.text_of
    monkeypatch.setattr(ledger, "text_of", lambda entry: asked.append(entry["text_file"]) or real(entry))
    read = vs.VisionSense().read()
    assert read[0][vs.LABELS] == () and vs.LABELS not in read[1] and asked == ["gone.txt"]


def test_a_texts_labels_are_read_once_and_only_while_the_ledger_names_it(kept, monkeypatch):
    _keep(kept, "a.txt", "Traceback (most recent call last):")
    sense = vs.VisionSense()
    reads = []
    real = ledger.text_of
    monkeypatch.setattr(ledger, "text_of", lambda entry: reads.append(entry["text_file"]) or real(entry))
    sense.read()
    sense.read()
    assert reads == ["a.txt"] and set(sense._labels) == {"a.txt"}
    monkeypatch.setattr(ledger, "records", lambda now=None: [])
    sense.read()
    assert sense._labels == {}                                           # no longer named: forgotten


@pytest.mark.parametrize("name", ["../secret.txt", "/etc/passwd", ".hidden", "", None, "sub/x.txt"])
def test_the_text_reader_reads_only_a_name_in_the_folder(kept, name):
    (kept.parent / "secret.txt").write_text("Traceback (most recent call last):")
    assert ledger.text_of({"text_file": name}) is None


def test_the_text_reader_reads_at_most_the_policys_bound(kept, monkeypatch):
    import dataclasses
    from backend.vision import ghost_observation
    (kept / "long.txt").write_text("a" * 50)
    bounds = ghost_observation.settings()
    monkeypatch.setattr(ghost_observation, "settings", lambda: dataclasses.replace(bounds, text_max_chars=10))
    assert ledger.text_of({"text_file": "long.txt"}) == "a" * 10
    assert ledger.text_of("not a record") is None


def test_the_labels_come_from_the_policys_compiled_patterns():
    assert vs.known_labels() == ("traceback", "panic", "segfault", "modal_error", "linter_red")
    assert vs.labels_of("Traceback (most recent call last)") == ["traceback"]
    assert vs.labels_of("PANIC: runtime error") == ["panic"]
    assert vs.labels_of("process died with SIGSEGV") == ["segfault"]
    assert vs.labels_of("Operation Failed\nDetails here\nDismiss") == ["modal_error"]
    assert vs.labels_of("TypeError: unsupported operand") == ["linter_red"]
    assert vs.labels_of("") == []


def test_hot_reloading_policy_patterns_re_evaluates_kept_texts_without_restart(kept, monkeypatch):
    _keep(kept, "a.txt", "KERNEL_HUNG: watchdog tripped\nsecond line")
    sense = vs.VisionSense()
    assert sense.read()[0][vs.LABELS] == ()

    def add_custom_pattern(d):
        d["patterns"]["kernel_hung"] = {"regex": r"^kernel_hung:", "flags": ["ignorecase", "multiline"]}
        d["shown"]["kernel_hung"] = 2.5

    _declared(monkeypatch, add_custom_pattern)
    assert "kernel_hung" in vs.known_labels()
    assert sense.read()[0][vs.LABELS] == ("kernel_hung",)
    found = vs.policy()
    assert found is not None and found["shown"]["kernel_hung"] == 2.5


def test_shorthand_string_pattern_and_memoized_compilation_hold(monkeypatch):
    _declared(
        monkeypatch,
        lambda d: (
            d.update(patterns={"deadlock": r"\bDEADLOCK\b"}, shown={"deadlock": 4.0}),
        ),
    )
    first = vs.compiled_patterns()
    second = vs.compiled_patterns()
    assert first["deadlock"] is second["deadlock"]
    assert vs.labels_of("detected DEADLOCK in worker") == ["deadlock"]


def test_watch_names_the_observation_ledger_path(kept):
    sense = vs.VisionSense()
    watched = tuple(sense.watch())
    from backend.core import turn_trace
    assert watched == (ledger.ledger_path(), turn_trace.trace_path())
    assert watched[0] == kept.parent / "observations.json"


@pytest.mark.skipif(not hasattr(__import__("select"), "kqueue"), reason="needs kqueue")
def test_a_kept_observation_wakes_the_sense_engine_before_the_poll_interval(kept, monkeypatch):
    if not hasattr(ss.SenseSensor, "_until_next_pass"):
        pytest.skip("sense_sensor wake support not yet on this branch")
    real = policy_file.section
    monkeypatch.setattr(
        policy_file,
        "section",
        lambda n, *a, **k: {"mode": "observe", "settle_s": 0} if n == "senses" else real(n, *a, **k),
    )
    _keep(kept, "first.txt", "fine")

    async def go():
        sensor = ss.SenseSensor(vs.VisionSense(), router=None, repo="jarvis", project_root=None)

        async def later():
            await asyncio.sleep(0.2)
            await asyncio.to_thread(_keep, kept, "second.txt", "Traceback (most recent call last):")

        writer = asyncio.ensure_future(later())
        began = time.monotonic()
        woke = await sensor._until_next_pass(30.0)
        await writer
        return woke, time.monotonic() - began

    woke, took = asyncio.run(go())
    assert woke == "change" and took < 5.0


# ------------------------------------------------------------------ on the engine: findings, never proposals
def test_on_the_engine_a_pass_reports_findings_and_proposes_nothing_in_any_mode(kept, monkeypatch):
    from backend.core import run_id
    monkeypatch.setattr(run_id, "RUN", run_id.RUN)                        # put back after the test
    for session in ("run-a", "run-b", "run-b"):
        _keep(kept, f"{session}-{time.time_ns()}.txt", "Traceback (most recent call last):", run=session)
    for found_mode in (ss.OBSERVE, ss.PROPOSE, ss.ACT):
        monkeypatch.setattr(ss, "mode", lambda m=found_mode: m)
        sensor = ss.SenseSensor(vs.VisionSense(), router=None, repo="jarvis", project_root=None)
        assert asyncio.run(sensor.scan_once()) == []
        assert [f["said"] for f in sensor.findings] == [
            "sight: com.apple.Terminal showed traceback on JARVIS's display: 3 times in 2 runs"]
        assert sensor.proposed == {}


def test_the_sense_says_what_it_is():
    assert (vs.VisionSense.name, vs.VisionSense.source) == ("sight", "vision_sense")
    assert vs.VisionSense().proposal(ss.SenseCluster(("x",)), SIGHT) is None
    assert vs.VisionSense().policy() == vs.policy()


def test_the_intake_layer_builds_the_sight_sense_on_the_engine():
    layer = (Path(__file__).resolve().parents[2]
             / "backend/core/ouroboros/governance/intake/intake_layer_service.py").read_text(encoding="utf-8")
    assert "sense_registry.entries()" in layer                              # the layer starts every declared sense


def test_legacy_vision_sensor_repl_and_vlm_adapter_are_retired():
    repo = Path(__file__).resolve().parents[2]
    for retired in (
        "backend/core/ouroboros/governance/intake/sensors/vision_sensor.py",
        "backend/core/ouroboros/governance/vision_repl.py",
        "backend/core/ouroboros/governance/vision_vlm_adapter.py",
    ):
        assert not (repo / retired).exists(), retired


def test_its_public_names_are_exactly_what_it_exports():
    assert set(vs.__all__) == {
        "LABELS",
        "LOOK",
        "LOOK_CORRECTED",
        "LOOK_FAILED",
        "LOOK_HANDS_FAILED",
        "LOOK_WITHHELD",
        "REFUSED",
        "SHOWN",
        "VisionSense",
        "clusters",
        "compiled_patterns",
        "describe",
        "known_labels",
        "labels_of",
        "look_records",
        "policy",
        "reset_for_tests",
    }
    assert all(hasattr(vs, n) for n in vs.__all__)


def test_the_smallest_values_that_hold_are_taken(monkeypatch):
    def smallest(d):
        d.update(poll_interval_s=0.5, min_sessions=1, min_recurrence=1, max_proposals=1)
    _declared(monkeypatch, smallest)
    found = vs.policy()
    assert found is not None and (found["poll_interval_s"], found["min_sessions"], found["min_recurrence"],
                                  found["max_proposals"]) == (0.5, 1, 1, 1)


def test_a_hidden_file_in_the_folder_is_never_read(kept):
    (kept / ".hidden").write_text("Traceback (most recent call last):")
    assert ledger.text_of({"text_file": ".hidden"}) is None


def test_text_with_bytes_that_are_not_utf8_is_still_read(kept):
    (kept / "odd.txt").write_bytes(b"Traceback (most recent call last):\xff\xfe")
    assert ledger.text_of({"text_file": "odd.txt"}).startswith("Traceback (most recent call last):")
