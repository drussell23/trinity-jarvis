"""What every watch shares: the policy, the modality learned per app and condition, one fair look budget, one frame memo.

Ferrari PR2-7 (the operator's design, 2026-11-27). The hand-written _VISUAL
word list is gone: which rungs a condition climbs is a quoted literal, the
planner's hint, and what was LEARNED for that app and condition. Unknown
conditions try the free rungs first (so a watch works with the paid lane
off) and are looked at only on a settled change. Looks are shared fairly
across watches; frames are read once for every watch of a window; the screen
gate refuses a frame before any rung reads it.

Every test stands in the stream, the worker, OCR and the model.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import stat
import types
from typing import List, Optional

import numpy as np
import pytest

from backend.core import ghost_geometry, ghost_mode, ghost_placement, ghost_sight, ghost_watch as gw
from backend.core import ghost_watch_ladder as ladder
from backend.core import policy_file
from backend.vision import local_vision_client as lvc

POLICY = ladder.Settings(max_s=0.6, idle_s=30, text_words=4, ocr_confidence=0.8, memo_max=256, settle_quiet_s=0.05,
                         settle_first_ask_s=0.01, ax_timeout_s=1.0, looks_per_watch=60, look_interval_s=0.0,
                         look_interval_max_s=0.0, budget_window_s=600, budget_looks=1000, promote_after=2,
                         stale_after_s=1209600)
GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 1920, 1080),
                                     visible=(1440, 0, 1920, 1080), scale=1.0)
WINDOW = (1700, 100, 900, 700)
WORKSPACE = ghost_mode.Workspace(True, pid=812, window="Builds", frame=WINDOW, geometry=GHOST)


# ------------------------------------------------------------------ the policy
def test_the_shipped_policy_reads_whole_and_names_the_watch_to_the_gate():
    from backend.core import frame_gate
    found = ladder.settings()
    assert found.look_interval_max_s >= found.look_interval_s > 0 and found.budget_looks >= 0
    assert frame_gate.profile_of(ladder.CALLER) == frame_gate.profile_of("vision_sensor")      # strict


def _with(monkeypatch, change):
    real = policy_file.section
    shipped = json.loads(json.dumps(real("ghost_watch")))
    change(shipped)
    monkeypatch.setattr(policy_file, "section", lambda name: shipped if name == "ghost_watch" else real(name))


@pytest.mark.parametrize("change, said", [
    (lambda p: p.clear(), "ghost_watch is not in the policy"),
    (lambda p: p.pop("looks"), "ghost_watch.looks or ghost_watch.learning is not in the policy"),
    (lambda p: p.update(max_s=0), "ghost_watch.max_s is out of range"),
    (lambda p: p.update(idle_s="soon"), "ghost_watch.idle_s is not a number"),
    (lambda p: p.update(ocr_confidence=1.5), "ghost_watch.ocr_confidence is out of range"),
    (lambda p: p.update(text_words=True), "ghost_watch.text_words is not a number"),
    (lambda p: p["looks"].update(interval_s=0), "ghost_watch.interval_s is out of range"),
    (lambda p: p["looks"].update(interval_s=50, interval_max_s=10),
     "ghost_watch.looks.interval_max_s is below interval_s"),
    (lambda p: p["learning"].update(promote_after=-1), "ghost_watch.promote_after is out of range"),
    (lambda p: p.pop("ax_timeout_s"), "ghost_watch.ax_timeout_s is not a number"),
])
def test_a_malformed_policy_is_refused_whole_and_says_why(monkeypatch, change, said):
    _with(monkeypatch, change)
    with pytest.raises(ladder.WatchPolicyUnreadable, match=f"^{said}$"):
        ladder.settings()


def test_no_budget_at_all_is_allowed_and_means_no_looks(monkeypatch):
    _with(monkeypatch, lambda p: p["looks"].update(in_window=0, per_watch=0))
    found = ladder.settings()
    assert found.budget_looks == 0 and found.looks_per_watch == 0


# ------------------------------------------------------------------ the condition, as remembered
@pytest.mark.parametrize("condition, key", [
    ("Build 482 passed", "build <num> passed"),
    ("  BUILD   1,204   passed ", "build <num> passed"),
    ("deploy at 10:42 pm done", "deploy at <time> done"),
    ("backup of 2026-11-27 finished", "backup of <date> finished"),
    ("'/Users/me/dist/app.zip' written", "'<path>' written"),
    ("the progress bar is full", "the progress bar is full"),
])
def test_a_condition_is_kept_general_so_what_was_learned_carries_over(condition, key):
    assert ladder.canonical_key(condition) == key


def test_a_condition_is_never_kept_with_a_secret_in_it():
    key = ladder.canonical_key("token s" "k-proj-abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGH appears")
    assert "sk-proj" not in key and "appears" in key


def test_a_key_that_cannot_be_scrubbed_is_not_kept_as_it_was(monkeypatch):
    from backend.core.redaction import egress_redactor
    monkeypatch.setattr(egress_redactor, "redact_text", lambda *a, **k: 1 / 0)
    assert ladder.canonical_key("anything") == "<unreadable>"


def test_a_quoted_literal_is_read_out():
    assert ladder.quoted("watch for 'build passed'") == "build passed"
    assert ladder.quoted('the words "Deploy done" appear') == "Deploy done"
    assert ladder.quoted("no quotes here") is None and ladder.quoted("") is None


# ------------------------------------------------------------------ which rungs, from evidence
def r(condition, *, hint="auto", learned=None, misses=False, words=4):
    return ladder.route(condition, hint=hint, learned=learned, ocr_misses_here=misses, text_words=words)


def test_a_condition_learned_visual_or_said_visual_skips_the_text_rungs():
    for route in (r("'build passed'", learned=ladder.VISUAL_REQUIRED), r("Done", hint=ladder.VISUAL_FIRST)):
        assert route.target is None and route.may_look and route.looks_first
    assert r("x", learned=ladder.VISUAL_REQUIRED).why == "visual: learned"
    assert r("x", hint=ladder.VISUAL_FIRST).why == "visual: the planner said so"


def test_a_quoted_or_learned_text_condition_stays_on_the_free_rungs_unless_ocr_misses_in_this_app():
    quoted = r("watch for 'build passed'")
    assert (quoted.target, quoted.may_look, quoted.looks_first, quoted.why) == ("build passed", False, False,
                                                                                 "text: quoted")
    assert r("watch for 'build passed'", misses=True).may_look is True
    learned = r("the deploy finished ok now", learned=ladder.TEXT_SETTLEABLE)
    assert (learned.target, learned.may_look, learned.why) == ("the deploy finished ok now", False, "text: learned")
    assert r("Done", hint=ladder.QUOTED_TEXT).target == "Done"


def test_text_first_reads_then_may_look():
    route = r("the deploy finished ok now", hint=ladder.TEXT_FIRST)
    assert (route.target, route.may_look, route.looks_first) == ("the deploy finished ok now", True, False)


def test_an_unknown_condition_tries_the_free_rungs_first_then_may_look():
    short = r("Build passed")
    assert (short.target, short.may_look, short.looks_first, short.why) == ("Build passed", True, False, "auto")
    long = r("the progress bar is full")                          # longer than text_words: nothing to read
    assert (long.target, long.may_look) == (None, True)
    assert r("Build passed", words=1).target is None
    assert r("Build passed", hint="nonsense").why == "auto"


# ------------------------------------------------------------------ one fair budget of looks
def test_each_app_waits_its_learned_interval_between_looks():
    budget = ladder.LookBudget()
    policy = dataclasses.replace(POLICY, look_interval_s=10, look_interval_max_s=40)
    budget.join("w", "app")
    assert budget.take("w", policy, now=100.0) is None
    assert budget.take("w", policy, now=105.0) == "interval" and budget.deferred == 0      # not a deferral
    assert budget.take("w", policy, now=110.0) is None
    assert budget.learn("app", False, policy) == 20 and budget.learn("app", False, policy) == 40
    assert budget.learn("app", False, policy) == 40                                         # capped
    assert budget.learn("app", True, policy) == 10                                          # back to the first
    assert budget.interval_of("other", policy) == 10


def test_the_process_spends_at_most_its_window_and_the_window_slides():
    budget = ladder.LookBudget()
    policy = dataclasses.replace(POLICY, budget_looks=2, budget_window_s=60, look_interval_s=0.001)
    budget.join("w", "app")
    assert budget.take("w", policy, now=0.0) is None and budget.take("w", policy, now=1.0) is None
    assert budget.take("w", policy, now=2.0) == "budget" and budget.deferred == 1
    assert budget.take("w", policy, now=61.5) is None                                       # the first slid out


def test_one_noisy_watch_cannot_starve_the_others():
    budget = ladder.LookBudget()
    policy = dataclasses.replace(POLICY, budget_looks=4, budget_window_s=600, look_interval_s=0.001)
    budget.join("noisy", "a")
    budget.join("quiet", "b")
    now = 0.0
    taken = []
    for _ in range(6):
        now += 1
        taken.append(budget.take("noisy", policy, now=now))
    assert taken[:2] == [None, None] and taken[2:] == ["share"] * 4                         # its share is 4 / 2
    assert budget.take("quiet", policy, now=now + 1) is None and budget.deferred == 4


def test_a_watch_that_leaves_frees_its_share_and_intervals_are_kept():
    budget = ladder.LookBudget()
    budget.join("w", "a")
    budget.leave("w")
    budget.leave("never-joined")
    budget.remember({"a": 12.0, "b": "x", "c": -1, "d": True})
    assert budget.intervals() == {"a": 12.0}
    budget.remember({"a": 99.0})
    assert budget.intervals() == {"a": 12.0}                                                # what this run learned wins


# ------------------------------------------------------------------ one memo of frames
def test_a_frame_of_a_window_is_one_entry_for_every_watch_and_the_memo_is_bounded():
    memo = ladder.FrameMemo()
    first = memo.of((21, 4711, 1, 7), 2)
    first["ocr"] = "read once"
    assert memo.of((21, 4711, 1, 7), 2) is first
    assert memo.of((21, 4711, 2, 7), 2) is not first                                        # a restarted stream
    memo.of((21, 4711, 1, 8), 2)
    assert len(memo) == 2 and "ocr" not in memo.of((21, 4711, 1, 7), 2)                     # oldest out


# ------------------------------------------------------------------ what watching taught
def test_a_modality_is_promoted_only_on_enough_evidence_and_only_while_fresh(tmp_path):
    learned = gw.Learned(tmp_path / "l.json")
    assert learned.modality("com.app", "k", POLICY) is None
    learned.observe("com.app", "k", "visual", now=1000.0)
    assert learned.modality("com.app", "k", POLICY, now=1000.0) is None                    # one is not enough
    learned.observe("com.app", "k", "visual", now=1001.0)
    assert learned.modality("com.app", "k", POLICY, now=1001.0) == ladder.VISUAL_REQUIRED
    learned.observe("com.app", "k", "text", now=1002.0)
    learned.observe("com.app", "k", "text", now=1003.0)
    assert learned.modality("com.app", "k", POLICY, now=1003.0) is None                    # a tie is unknown
    learned.observe("com.app", "k", "text", now=1004.0)
    assert learned.modality("com.app", "k", POLICY, now=1004.0) == ladder.TEXT_SETTLEABLE
    assert learned.modality("com.app", "k", POLICY, now=1004.0 + POLICY.stale_after_s + 1) is None


def test_what_was_learned_is_kept_privately_and_read_back(tmp_path):
    path = tmp_path / "w" / "learned.json"
    learned = gw.Learned(path)
    learned.observe("com.app", "build <num> passed", "text", now=5.0)
    learned.note("Terminal", "ocr_settled")
    learned.keep_intervals({"com.app": 20.0})
    learned.save()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    again = gw.Learned(path)
    assert again.counts("terminal") == {"ocr_settled": 1} and again.intervals() == {"com.app": 20.0}
    assert again._data["conditions"]["com.app"]["build <num> passed"] == {"text": 1, "at": 5.0}


def test_a_file_from_before_conditions_were_kept_is_read_as_its_apps(tmp_path):
    path = tmp_path / "learned.json"
    path.write_text(json.dumps({"terminal": {"ocr_missed": 3}, "junk": 5}))
    learned = gw.Learned(path)
    assert learned.counts("Terminal") == {"ocr_missed": 3} and learned.ocr_reads_this_app("Terminal") is False
    path.write_text("[1, 2]")
    assert gw.Learned(path).counts("Terminal") == {}
    path.write_text("not json")
    assert gw.Learned(path).intervals() == {}


def test_the_learned_file_lives_in_jarvis_data_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(gw, "_state_dirs", lambda: types.SimpleNamespace(data_dir=tmp_path))
    assert gw._state_path() == tmp_path / "ghost_watch" / "learned.json"


# ------------------------------------------------------------------ the judge, one frame at a time
class Detector:
    def __init__(self, hits=(), confidence=0.95):
        self.hits, self.confidence, self.reads = set(hits), confidence, 0

    async def detect_text(self, pixels, target, fuzzy=True):
        self.reads += 1
        hit = int(pixels[0, 0, 0]) in self.hits
        return types.SimpleNamespace(detected=hit, confidence=self.confidence if hit else 0.0,
                                     text_found=target if hit else "")


class Client:
    def __init__(self, seen=()):
        self.seen, self.asked = set(seen), 0

    async def describe(self, pixels, prompt, *, max_tokens=300, priority=None, role=None):
        self.asked += 1
        shown = int(pixels[0, 0, 0]) in self.seen
        return lvc.VisionAnswer(ok=True, text=f'{{"seen": {str(shown).lower()}, "evidence": "e"}}', model="m",
                                usage={})


def sent(pixels):
    """The window as a model may be shown it (``GhostEyes.to_send``): these pixels."""
    async def go():
        return pixels
    return go


def judge(condition, *, detector=None, client=None, acts=False, hint="auto", paid=True, policy=POLICY,
          learned=None, tmp_path=None, monkeypatch=None):
    monkeypatch.setattr(gw, "_paid_looks_allowed", lambda: paid)
    monkeypatch.setattr(gw, "_price", lambda answer: 0.0)
    learned = learned or gw.Learned(tmp_path / "learned.json")
    route = ladder.route(condition, hint=hint, learned=None, ocr_misses_here=not learned.ocr_reads_this_app("T"),
                         text_words=policy.text_words)
    out = gw.WatchOutcome(gw.REFUSED, "T", condition, "")
    watch_id = object()
    ladder.BUDGET.join(watch_id, "com.t")
    return gw._Judge("T", condition, acts=acts, learned=learned, client=client or Client(),
                     detector=detector or Detector(), out=out, route=route, policy=policy, watch_id=watch_id,
                     app_key="com.t", condition_key=ladder.canonical_key(condition)), out


async def yes():
    return True


async def no():
    return False


def px(value):
    return np.full((20, 20, 3), value, dtype=np.uint8)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(gw, "_JUDGED", gw._Memo())
    ladder.reset_for_tests()


def test_the_windows_own_text_settles_a_text_condition_without_ocr(monkeypatch, tmp_path):
    j, out = judge("'build passed'", monkeypatch=monkeypatch, tmp_path=tmp_path)
    seen = asyncio.run(j.frame(px(1), frame={}, window_text="Status: BUILD PASSED", settled=yes,
                               to_send=sent(px(1))))
    assert seen and j.detector.reads == 0 and out.ax_reads == 1 and j.signals[0].startswith("ax:")
    assert j.learned.modality("com.t", ladder.canonical_key("'build passed'"), dataclasses.replace(
        POLICY, promote_after=1)) == ladder.TEXT_SETTLEABLE


def test_two_watches_of_one_frame_read_it_once(monkeypatch, tmp_path):
    detector = Detector(hits={3})
    first, _ = judge("'ok'", detector=detector, monkeypatch=monkeypatch, tmp_path=tmp_path)
    second, _ = judge("'ok'", detector=detector, monkeypatch=monkeypatch, tmp_path=tmp_path)
    shared = {}
    assert asyncio.run(first.frame(px(3), frame=shared, window_text="", settled=yes,
                               to_send=sent(px(3))))
    assert asyncio.run(second.frame(px(3), frame=shared, window_text="", settled=yes,
                               to_send=sent(px(3))))
    assert detector.reads == 1


def test_an_unknown_condition_works_on_the_free_rungs_with_the_paid_lane_off(monkeypatch, tmp_path):
    j, out = judge("Build passed", detector=Detector(hits={4}), paid=False, monkeypatch=monkeypatch, tmp_path=tmp_path)
    assert asyncio.run(j.frame(px(4), frame={}, window_text="", settled=yes,
                               to_send=sent(px(4)))) and out.looks == 0


def test_an_unknown_condition_the_free_rungs_miss_is_looked_at_only_once_settled(monkeypatch, tmp_path):
    client = Client(seen={5})
    j, out = judge("Build passed", client=client, monkeypatch=monkeypatch, tmp_path=tmp_path)
    assert asyncio.run(j.frame(px(5), frame={}, window_text="", settled=no,
                               to_send=sent(px(5)))) is False and client.asked == 0
    assert asyncio.run(j.frame(px(5), frame={}, window_text="", settled=yes,
                               to_send=sent(px(5)))) and client.asked == 1
    key = ladder.canonical_key("Build passed")
    assert j.learned._data["conditions"]["com.t"][key]["visual"] == 1                     # only a look saw it
    assert j.learned.counts("T")["ocr_missed"] == 1


def test_a_window_that_stays_home_is_never_looked_at_and_the_free_rungs_go_on(monkeypatch, tmp_path):
    client = Client(seen={5})
    j, out = judge("Build passed", client=client, monkeypatch=monkeypatch, tmp_path=tmp_path)

    async def stays_home():
        raise ghost_sight.SightUnavailable("nothing of that window may be shown to a model")
    assert asyncio.run(j.frame(px(5), frame={}, window_text="", settled=yes, to_send=stays_home)) is False
    assert client.asked == 0 and out.looks == 0
    assert asyncio.run(j.frame(px(6), frame={}, window_text="Build passed", settled=yes, to_send=stays_home)) is True


def test_what_one_look_says_is_kept_only_for_the_moment_and_learned_as_what_it_was(monkeypatch, tmp_path):
    def looked(free_hit, seen, condition="'deploy done'", hint="auto"):
        j, _out = judge(condition, acts=True, hint=hint, learned=gw.Learned(tmp_path / f"{free_hit}{seen}{hint}.json"),
                        monkeypatch=monkeypatch, tmp_path=tmp_path)
        j.signals.append("ocr: 'deploy done' (0.95)")
        agreed = j._looked("key", free_hit, seen, "a banner")
        rows = j.learned._data.get("conditions", {}).get("com.t", {}).get(j.condition_key, {})
        return agreed, j.signals, bool(rows.get("visual")), bool(j.learned.counts("T").get("ocr_missed"))
    assert looked(True, False) == (False, [], False, False)              # one no: nothing agrees with it later
    ocr = "ocr: 'deploy done' (0.95)"
    assert looked(True, True) == (True, [ocr, "look: a banner"], False, False)
    assert looked(False, True) == (True, [ocr, "look: a banner"], True, True)
    assert looked(None, True, hint=ladder.VISUAL_FIRST)[2:] == (True, False)
    assert gw._JUDGED.get("key") == (False, "look: a banner")


def test_a_condition_learned_visual_goes_straight_to_a_look(monkeypatch, tmp_path):
    learned = gw.Learned(tmp_path / "learned.json")
    detector, client = Detector(), Client(seen={6})
    j, out = judge("the bar is full", detector=detector, client=client, hint=ladder.VISUAL_FIRST,
                   learned=learned, monkeypatch=monkeypatch, tmp_path=tmp_path)
    assert asyncio.run(j.frame(px(6), frame={}, window_text="", settled=yes,
                               to_send=sent(px(6))))
    assert detector.reads == 0 and out.ax_reads == 0 and client.asked == 1
    assert learned._data["conditions"]["com.t"]["the bar is full"]["visual"] == 1


def test_a_look_over_the_shared_budget_is_deferred_and_counted(monkeypatch, tmp_path, caplog):
    import logging
    client = Client(seen={7})
    j, out = judge("Build passed", client=client, policy=dataclasses.replace(POLICY, budget_looks=0),
                   monkeypatch=monkeypatch, tmp_path=tmp_path)
    caplog.set_level(logging.INFO)
    assert asyncio.run(j.frame(px(7), frame={}, window_text="", settled=yes,
                               to_send=sent(px(7)))) is False
    assert client.asked == 0 and out.deferred_looks == 1 and ladder.BUDGET.deferred == 1
    assert any("look_budget_deferred" in r.getMessage() for r in caplog.records)


def test_a_look_inside_its_apps_interval_is_not_a_deferral(monkeypatch, tmp_path):
    client = Client()
    j, out = judge("Build passed", client=client, policy=dataclasses.replace(POLICY, look_interval_s=60,
                                                                             look_interval_max_s=60),
                   monkeypatch=monkeypatch, tmp_path=tmp_path)
    asyncio.run(j.frame(px(1), frame={}, window_text="", settled=yes,
                               to_send=sent(px(1))))
    asyncio.run(j.frame(px(2), frame={}, window_text="", settled=yes,
                               to_send=sent(px(2))))
    assert client.asked == 1 and out.deferred_looks == 0


def test_an_acting_watch_confirms_a_free_sighting_with_one_look(monkeypatch, tmp_path):
    client = Client(seen={8})
    j, out = judge("'deploy done'", detector=Detector(hits={8}), client=client, acts=True,
                   monkeypatch=monkeypatch, tmp_path=tmp_path)
    assert asyncio.run(j.frame(px(8), frame={}, window_text="", settled=yes,
                               to_send=sent(px(8))))
    assert client.asked == 1 and {s.split(":")[0] for s in j.signals} == {"ocr", "look"}


def test_a_text_condition_ocr_reads_here_is_not_looked_at_when_absent(monkeypatch, tmp_path):
    client = Client(seen={9})
    j, out = judge("'deploy done'", client=client, monkeypatch=monkeypatch, tmp_path=tmp_path)
    assert asyncio.run(j.frame(px(9), frame={}, window_text="", settled=yes,
                               to_send=sent(px(9)))) is False and client.asked == 0
    assert asyncio.run(j.frame(px(9), frame={}, window_text="", settled=yes,
                               to_send=sent(px(9)))) is False             # from memory
    assert j.detector.reads == 1


def test_a_watch_never_looks_past_its_own_cap(monkeypatch, tmp_path):
    client = Client()
    j, out = judge("Build passed", client=client, policy=dataclasses.replace(POLICY, looks_per_watch=1),
                   monkeypatch=monkeypatch, tmp_path=tmp_path)
    for value in (1, 2, 3):
        asyncio.run(j.frame(px(value), frame={}, window_text="", settled=yes,
                               to_send=sent(px(value))))
    assert client.asked == 1


# ------------------------------------------------------------------ a whole watch: the gate, the policy
class Eyes:
    geometry = GHOST

    def __init__(self, frames):
        self.frames, self.t, self.seq = list(frames), 0.0, 0

    async def look(self, *, after=None, budget_s=None, encode=True):
        assert encode is False                                          # a watch never pays for a JPEG
        value = self.frames.pop(0) if self.frames else None
        if value is None and after is not None:
            await asyncio.sleep(0)
            return ghost_sight.Sight("", (10, 10), (1920, 1080), self.t, False, np.zeros((1080, 1920, 3), np.uint8),
                                     self.seq, 1)
        self.t += 1.0
        self.seq += 1
        self.shown = np.full((1080, 1920, 3), value or 0, np.uint8)
        return ghost_sight.Sight("", (10, 10), (1920, 1080), self.t, True, self.shown, self.seq, 1)

    async def to_send(self, rect):
        x, y, w, h = (int(v) for v in rect)
        return self.shown[y:y + h, x - GHOST.frame[0]:x - GHOST.frame[0] + w]

    def mark(self):
        return (1, self.seq)

    async def settled(self, at, *, quiet_s, first_ask_s):
        return True


class Worker:
    def __init__(self, view):
        self.view, self.asked = view, []

    async def request(self, cmd):
        self.asked.append(cmd)
        if cmd["cmd"] == "ax_window":
            return {"ok": True, "pid": 812, "frame": list(WINDOW)}
        return self.view if cmd["cmd"] == "ax_view" else {"ok": True}


@pytest.fixture
def desk(monkeypatch, tmp_path):
    state = types.SimpleNamespace(eyes=None, said=[], placed=0, secure=False, bundle="com.apple.terminal")

    async def to_ghost(app, *, consent=None, **k):
        state.placed += 1
        return ghost_placement.Placement(ghost_placement.PLACED, app, "placed")

    async def workspace_for(actuator, app, *, require=False):
        return WORKSPACE

    @contextlib.asynccontextmanager
    async def watching(geometry):
        yield state.eyes
    from backend.core import voice_memory
    monkeypatch.setattr(ghost_placement, "to_ghost", to_ghost)
    monkeypatch.setattr(ghost_mode, "workspace_for", workspace_for)
    monkeypatch.setattr(ghost_sight, "watching", watching)
    monkeypatch.setattr(ghost_mode, "say", lambda text: asyncio.sleep(0, state.said.append(text)))
    monkeypatch.setattr(voice_memory, "get_voice_memory", lambda: types.SimpleNamespace(record_turn=lambda *a, **k: None))
    monkeypatch.setattr(gw, "_paid_looks_allowed", lambda: True)
    monkeypatch.setattr(gw, "_price", lambda answer: 0.0)
    monkeypatch.setattr(gw, "_state_path", lambda: tmp_path / "learned.json")
    monkeypatch.setattr(gw, "_secure_input", lambda: types.SimpleNamespace(enabled=state.secure))
    monkeypatch.setattr(gw, "_bundle_of", lambda pid: state.bundle)
    monkeypatch.setattr(ladder, "settings", lambda: POLICY)
    return state


def run_watch(desk, frames, condition, view, *, ocr_hits=(7,), **kw):
    desk.eyes = Eyes(frames)
    detector, client, worker = Detector(hits=set(ocr_hits)), Client(seen={7}), Worker(view)
    out = asyncio.run(gw.watch("Terminal", condition, actuator=worker, client=client, detector=detector,
                               learned=gw.Learned(), announce=False, **kw))
    return out, detector, client, worker


CLEAN = {"ok": True, "truncated": False, "elements": [{"id": "e1", "label": "Builds"}]}


def test_a_watched_window_with_a_password_field_is_never_read(desk):
    out, detector, client, worker = run_watch(desk, [7, 7], "'build passed'",
                                              {**CLEAN, "elements": [{"id": "e2", "secure": True}]})
    assert out.ended == gw.LIMIT and out.gated >= 1 and detector.reads == 0 and client.asked == 0
    assert any(c["cmd"] == "ax_view" and c.get("pid") == 812 for c in worker.asked)


@pytest.mark.parametrize("setup", [lambda d: setattr(d, "secure", True), lambda d: setattr(d, "bundle", ""),
                                   lambda d: setattr(d, "bundle", "com.1password.1password")])
def test_secure_entry_and_a_sensitive_or_unknown_app_refuse_every_frame(desk, setup):
    setup(desk)
    out, detector, client, _ = run_watch(desk, [7], "'build passed'", CLEAN)
    assert out.gated >= 1 and detector.reads == 0 and client.asked == 0


def test_an_unreadable_window_refuses_its_frames(desk):
    out, detector, _, _ = run_watch(desk, [7], "'build passed'", {"ok": False, "error": "gone"})
    assert out.gated >= 1 and detector.reads == 0


def test_a_clean_window_is_read_and_its_route_is_said(desk):
    out, detector, client, _ = run_watch(desk, [1, 7], "'build passed'", CLEAN)
    assert out.ended == gw.SEEN and out.route == "text: quoted" and detector.reads == 2 and client.asked == 0


def test_the_planners_hint_reaches_the_route(desk):
    out, detector, client, _ = run_watch(desk, [7], "the deploy is done", CLEAN, observable_via=ladder.VISUAL_FIRST)
    assert out.ended == gw.SEEN and out.route == "visual: the planner said so" and detector.reads == 0


def test_without_its_policy_a_watch_is_refused_before_anything_is_placed(desk, monkeypatch):
    monkeypatch.setattr(ladder, "settings", lambda: (_ for _ in ()).throw(ladder.WatchPolicyUnreadable("missing")))
    out, detector, _, _ = run_watch(desk, [7], "'x'", CLEAN)
    assert out.ended == gw.FAILED and "not in my policy" in out.summary and desk.placed == 0


def test_what_a_watch_learned_carries_over_to_the_next_build_number(desk):
    """OCR cannot read it in this app; only a look sees it: after two builds
    the condition is learned visual, and the third goes straight to a look."""
    for n in (481, 482):
        out, *_ = run_watch(desk, [1, 7], f"Build {n} passed", CLEAN, ocr_hits=())
        assert out.ended == gw.SEEN
    learned = gw.Learned()
    assert learned.modality("com.apple.terminal", "build <num> passed", POLICY) == ladder.VISUAL_REQUIRED
    out, detector, client, _ = run_watch(desk, [7], "Build 483 passed", CLEAN, ocr_hits=())
    assert out.route == "visual: learned" and detector.reads == 0 and client.asked == 1


def test_a_condition_the_free_rungs_keep_settling_is_learned_as_text(desk):
    for n in (481, 482):
        run_watch(desk, [7], f"Build {n} passed", CLEAN)
    assert gw.Learned().modality("com.apple.terminal", "build <num> passed", POLICY) == ladder.TEXT_SETTLEABLE
    out, _, client, _ = run_watch(desk, [1, 2], "Build 483 passed", CLEAN)
    assert out.route == "text: learned" and client.asked == 0                       # no look bought to say "not yet"


def test_the_watch_leaves_the_budget_and_keeps_what_its_app_taught(desk):
    run_watch(desk, [1, 7], "Build passed", CLEAN)
    assert ladder.BUDGET._watches == {}
    assert "com.apple.terminal" in gw.Learned().intervals()


def test_its_public_names_are_exactly_what_it_exports():
    assert set(ladder.__all__) == {"AUTO", "BUDGET", "CALLER", "FrameMemo", "HINTS", "LookBudget", "MEMO",
                                   "QUOTED_TEXT", "Route", "Settings", "TEXT_FIRST", "TEXT_SETTLEABLE",
                                   "VISUAL_FIRST", "VISUAL_REQUIRED", "WatchPolicyUnreadable", "canonical_key",
                                   "quoted", "reset_for_tests", "route", "settings"}
    assert all(hasattr(ladder, name) for name in ladder.__all__)


# ------------------------------------------------------------------ the edges (gaps the first mutation run left)
def test_the_watch_is_declared_to_the_gate_by_its_own_name():
    from backend.core import frame_gate
    assert ladder.CALLER == "ghost_watch" and ladder.CALLER in frame_gate._gate().callers   # never the default


def test_the_planners_hints_and_what_is_learned_are_their_own_words():
    assert ladder.HINTS == ("quoted_text", "text_first", "visual_first", "auto")
    assert (ladder.TEXT_SETTLEABLE, ladder.VISUAL_REQUIRED) == ("text_settleable", "visual_required")


def test_a_route_and_the_settings_cannot_be_changed_once_made():
    made = ladder.route("build passes", hint=ladder.TEXT_FIRST, learned=None, ocr_misses_here=False, text_words=4)
    assert made == ladder.Route("build passes", True, False, "text first: the planner said so")
    with pytest.raises(dataclasses.FrozenInstanceError):
        made.may_look = False
    with pytest.raises(dataclasses.FrozenInstanceError):
        POLICY.budget_looks = 99


def test_a_condition_is_never_kept_with_a_spoken_secret_in_it():
    key = ladder.canonical_key("code is one two three four five six")
    assert "one two three" not in key and key.startswith("code is")


def test_a_watch_that_left_and_came_back_is_not_held_to_its_old_interval():
    budget = ladder.LookBudget()
    policy = dataclasses.replace(POLICY, look_interval_s=10, look_interval_max_s=40)
    budget.join("w", "app")
    assert budget.take("w", policy, now=100.0) is None
    budget.leave("w")
    budget.join("w", "app")
    assert budget.take("w", policy, now=101.0) is None


def test_an_interval_under_a_second_is_remembered_too():
    budget = ladder.LookBudget()
    budget.remember({"fast": 0.5, "zero": 0})
    assert budget.intervals() == {"fast": 0.5, "zero": 0.0}


def test_with_more_watches_than_looks_each_still_has_one():
    budget = ladder.LookBudget()
    policy = dataclasses.replace(POLICY, budget_looks=2, budget_window_s=600, look_interval_s=0.001)
    for watch in ("a", "b", "c"):
        budget.join(watch, watch)
    assert budget.take("a", policy, now=1.0) is None
    assert budget.take("a", policy, now=2.0) == "share"                                     # ceil(2 / 3) is 1


def test_a_memo_of_one_holds_one_and_a_frame_read_again_stays():
    memo = ladder.FrameMemo()
    memo.of((21, 1, 1, 1), 1)["x"] = 1
    memo.of((21, 1, 1, 2), 1)
    assert len(memo) == 1 and "x" not in memo.of((21, 1, 1, 1), 1)
    memo = ladder.FrameMemo()
    memo.of((21, 1, 1, 1), 2)["kept"] = True
    memo.of((21, 1, 1, 2), 2)
    memo.of((21, 1, 1, 1), 2)                                  # read again: now the newest
    memo.of((21, 1, 1, 3), 2)                                  # so the second goes, not the first
    assert memo.of((21, 1, 1, 1), 2).get("kept") is True


# ------------------------------------------------------------------ a look held back is owed to its frame
def test_how_long_until_a_look_is_said_for_each_reason_it_is_held_back():
    budget = ladder.LookBudget()
    policy = dataclasses.replace(POLICY, look_interval_s=10, look_interval_max_s=40, budget_looks=2,
                                 budget_window_s=60)
    budget.join("w", "app")
    assert budget.ready_in("w", policy, now=100.0) == 0.0                                  # free: now
    assert budget.take("w", policy, now=100.0) is None
    assert budget.ready_in("w", policy, now=104.0) == pytest.approx(6.0)                   # its interval
    assert budget.take("w", policy, now=110.0) is None
    assert budget.ready_in("w", policy, now=111.0) == pytest.approx(49.0)                  # the window is spent
    shared = ladder.LookBudget()
    wide = dataclasses.replace(policy, budget_looks=4, look_interval_s=0.0, look_interval_max_s=0.0)
    for watch in ("a", "b"):
        shared.join(watch, watch)
    assert shared.take("a", wide, now=1.0) is None and shared.take("a", wide, now=2.0) is None
    assert shared.ready_in("a", wide, now=3.0) == pytest.approx(58.0)                      # its share, until 1.0 slides
    assert shared.ready_in("b", wide, now=3.0) == 0.0
    assert ladder.LookBudget().ready_in("w", dataclasses.replace(policy, budget_looks=0)) == float("inf")


def test_a_result_shown_inside_the_interval_and_left_still_is_looked_at_when_it_may_be(desk, monkeypatch):
    """The look on the first frame saw nothing; the result came 1 ms later and
    the window then stayed as it was. Before, that frame was never judged
    again and the watch ran out its limit."""
    paced = dataclasses.replace(POLICY, look_interval_s=0.05, look_interval_max_s=0.05)
    monkeypatch.setattr(ladder, "settings", lambda: paced)
    out, detector, client, _ = run_watch(desk, [1, 7], "Build 481 passed", CLEAN, ocr_hits=())
    assert out.ended == gw.SEEN and client.asked == 2
    assert detector.reads == 2                         # the owed look did not read the frame's text again


# ------------------------------------------------------------------ gaps the second mutation run left
def test_the_budget_ready_in_holds_for_a_window_spent_by_others_and_for_a_budget_of_one():
    budget = ladder.LookBudget()
    policy = dataclasses.replace(POLICY, budget_looks=4, budget_window_s=60, look_interval_s=0.0,
                                 look_interval_max_s=0.0)
    for watch in ("a", "b", "c"):
        budget.join(watch, watch)
    for watch, at in (("b", 1.0), ("b", 2.0), ("c", 3.0), ("c", 4.0)):
        assert budget.take(watch, policy, now=at) is None
    assert budget.ready_in("a", policy, now=5.0) == pytest.approx(56.0)       # a took none: the window holds it
    one = ladder.LookBudget()
    single = dataclasses.replace(policy, budget_looks=1)
    one.join("w", "w")
    assert one.ready_in("w", single, now=0.0) == 0.0
    assert one.take("w", single, now=0.0) is None and one.ready_in("w", single, now=1.0) == pytest.approx(59.0)
    few = ladder.LookBudget()
    two = dataclasses.replace(policy, budget_looks=2)
    for watch in ("a", "b", "c"):
        few.join(watch, watch)
    assert few.take("a", two, now=0.0) is None
    assert few.ready_in("a", two, now=1.0) == pytest.approx(59.0)             # its share is one: ceil(2 / 3)


class _Pipeline:
    def __init__(self, frame=None, failure=None):
        self.latest_frame, self.failure = frame, failure


def _eyes(frame=None, failure=None, generation=3):
    shared = ghost_sight._Shared(display_id=21, geometry=GHOST, pipeline=_Pipeline(frame, failure),
                                 generation=generation)
    return ghost_sight.GhostEyes(shared)


def test_the_eyes_mark_is_the_streams_generation_and_frame_number_or_nothing():
    assert _eyes().mark() is None                                                             # no frame yet
    assert _eyes(types.SimpleNamespace(frame_number=9, timestamp=1.0), failure="x").mark() is None   # failed
    assert _eyes(types.SimpleNamespace(frame_number=9, timestamp=1.0)).mark() == (3, 9)
    assert _eyes(types.SimpleNamespace(timestamp=1.0)).mark() == (3, 0)


def test_the_eyes_say_settled_only_while_no_newer_frame_comes():
    quiet = dict(quiet_s=0.03, first_ask_s=0.005)
    assert asyncio.run(_eyes(types.SimpleNamespace(timestamp=5.0)).settled(5.0, **quiet)) is True
    assert asyncio.run(_eyes(types.SimpleNamespace(timestamp=6.0)).settled(5.0, **quiet)) is False   # newer
    assert asyncio.run(_eyes().settled(5.0, **quiet)) is False                                  # no frame
    assert asyncio.run(_eyes(types.SimpleNamespace(timestamp=5.0), failure="x").settled(5.0, **quiet)) is False


def test_the_sight_and_the_watch_export_exactly_their_public_names():
    assert set(ghost_sight.__all__) == {"GhostEyes", "Sight", "SightUnavailable", "changed_since", "geometry_of",
                                        "peek", "reset_for_tests", "running", "settled", "stop_all",
                                        "streams_changed", "watching"}
    assert set(gw.__all__) == {"CLOSED", "FAILED", "LIMIT", "Learned", "PAUSED_HIDDEN", "PAUSED_MINIMIZED",
                               "PAUSED_OFF_SPACE", "REFUSED", "RunningWatch", "SEEN", "STOPPED", "WATCHING",
                               "WatchOutcome", "WatchStatus", "running", "start", "stop_watching", "watch"}
    assert all(hasattr(ghost_sight, n) for n in ghost_sight.__all__) and all(hasattr(gw, n) for n in gw.__all__)


def test_a_judged_memo_of_one_keeps_one():
    memo = gw._Memo()
    memo.put(("a", "c"), (False, "x"), 1)
    memo.put(("b", "c"), (False, "y"), 1)
    assert memo.get(("a", "c")) is None and memo.get(("b", "c")) == (False, "y")


def test_a_learned_row_missing_a_count_counts_none(tmp_path):
    learned = gw.Learned(tmp_path / "learned.json")
    learned.observe("com.t", "k", "visual")
    learned.observe("com.t", "k", "visual")
    row = learned._data["conditions"][learned._key("com.t")]["k"]
    row.pop("text", None)
    assert learned.modality("com.t", "k", POLICY) == ladder.VISUAL_REQUIRED
    row.pop("visual", None)
    row["text"] = 2
    assert learned.modality("com.t", "k", POLICY) == ladder.TEXT_SETTLEABLE


def test_with_the_paid_lane_off_an_acting_watch_needs_the_free_rungs_on_two_frames(monkeypatch, tmp_path):
    j, out = judge("'build passed'", detector=Detector(hits={7, 8}), acts=True, paid=False, tmp_path=tmp_path,
                   monkeypatch=monkeypatch)
    assert asyncio.run(j.frame(px(7), frame={}, window_text="", settled=yes,
                               to_send=sent(px(7)))) is False
    assert asyncio.run(j.frame(px(8), frame={}, window_text="", settled=yes,
                               to_send=sent(px(8)))) is True
    assert out.ocr_reads == 2


def test_a_newer_frame_voids_the_look_owed_to_the_last(monkeypatch, tmp_path):
    paced = dataclasses.replace(POLICY, look_interval_s=10, look_interval_max_s=10)
    client = Client(seen=())
    j, out = judge("build passes", detector=Detector(hits={9}), client=client, policy=paced, tmp_path=tmp_path,
                   monkeypatch=monkeypatch)
    assert asyncio.run(j.frame(px(1), frame={}, window_text="", settled=yes,
                               to_send=sent(px(1)))) is False and client.asked == 1
    assert asyncio.run(j.frame(px(2), frame={}, window_text="", settled=yes,
                               to_send=sent(px(2)))) is False
    owed = j.retry_in()
    assert owed is not None and 9.0 < owed <= 10.0                       # owed, after the interval
    assert asyncio.run(j.retry()) is False and client.asked == 1         # not yet: nothing asked
    assert asyncio.run(j.frame(px(9), frame={}, window_text="", settled=yes,
                               to_send=sent(px(9)))) is True   # the free rungs read it
    assert j.retry_in() is None                                          # the owed look went with the old frame


def test_the_windows_own_text_stops_the_ocr_for_that_frame(monkeypatch, tmp_path):
    detector = Detector(hits={7})
    j, out = judge("'build passed'", detector=detector, client=Client(seen={7}), acts=True, tmp_path=tmp_path,
                   monkeypatch=monkeypatch)
    assert asyncio.run(j.frame(px(7), frame={}, window_text="Build passed", settled=yes,
                               to_send=sent(px(7)))) is True
    assert detector.reads == 0 and out.ax_reads == 1                     # read in the window: no OCR
    assert j.learned.counts("T")["ocr_settled"] == 1                     # the look agreed with the free rung


def test_a_visual_condition_a_look_saw_is_learned_visual(monkeypatch, tmp_path):
    learned = gw.Learned(tmp_path / "learned.json")
    for value in (3, 4):
        j, _ = judge("the progress bar is full now", client=Client(seen={value}), learned=learned,
                     tmp_path=tmp_path, monkeypatch=monkeypatch)
        assert asyncio.run(j.frame(px(value), frame={}, window_text="", settled=yes,
                               to_send=sent(px(value)))) is True
    assert learned.modality("com.t", ladder.canonical_key("the progress bar is full now"), POLICY) == (
        ladder.VISUAL_REQUIRED)


class _PacedEyes(Eyes):
    def __init__(self, frames):
        super().__init__(frames)
        self.waits = []

    async def look(self, *, after=None, budget_s=None, encode=True):
        self.waits.append(budget_s)
        return await super().look(after=after, budget_s=budget_s, encode=encode)


def test_the_watch_wakes_for_an_owed_look_not_only_on_the_idle_bound(desk, monkeypatch):
    paced = dataclasses.replace(POLICY, look_interval_s=0.05, look_interval_max_s=0.05)
    monkeypatch.setattr(ladder, "settings", lambda: paced)
    desk.eyes = _PacedEyes([1, 7])
    detector, client, worker = Detector(hits=set()), Client(seen={7}), Worker(CLEAN)
    out = asyncio.run(gw.watch("Terminal", "Build 481 passed", actuator=worker, client=client, detector=detector,
                               learned=gw.Learned(), announce=False))
    assert out.ended == gw.SEEN
    owed = [w for w in desk.eyes.waits if w is not None and w < paced.idle_s]
    assert owed and max(owed) <= 0.05                                    # woken for the look, not after 30 s


def test_what_an_app_taught_before_holds_the_next_watch_and_a_seen_window_goes_back(desk, monkeypatch):
    handed = []

    async def hand_back(app, *, window_id=None, actuator=None, to=None):
        handed.append((app, window_id))
        return []
    monkeypatch.setattr(ghost_placement, "hand_back", hand_back)
    out, *_ = run_watch(desk, [7], "Build 481 passed", CLEAN, ocr_hits=(), hand_back_on_seen=True)
    assert out.ended == gw.SEEN and len(handed) == 1
    assert out.gated == 0                                                 # a clean window: nothing refused
    taught = gw.Learned()
    taught.keep_intervals({"com.apple.terminal": 60.0})
    taught.save()
    ladder.reset_for_tests()                                             # the next run of JARVIS: nothing in memory
    monkeypatch.setattr(ladder, "settings", lambda: dataclasses.replace(POLICY, look_interval_max_s=120.0))
    out, _, client, _ = run_watch(desk, [1, 7], "Build 999 passed", CLEAN, ocr_hits=())
    assert out.ended == gw.LIMIT and client.asked == 1                    # its app's 60 s held the second look


def test_every_refused_frame_is_counted(desk):
    desk.secure = True
    out, *_ = run_watch(desk, [7, 8], "'build passed'", CLEAN)
    assert out.gated == out.frames == 2


def test_the_gate_reads_the_watched_window_and_hands_on_its_text_only_when_allowed(monkeypatch):
    from backend.core.frame_gate import FrameFacts
    sent = []

    class Asker:
        async def request(self, cmd):
            sent.append(cmd)
            return {"ok": True, "elements": [{"id": "e1", "label": "Builds", "value": "481 passed"}]}

    async def off_loop(fn, *a):
        return fn(*a)
    monkeypatch.setattr(gw, "_secure_input", lambda: "secure-state")
    seen = {}

    def evaluate(caller, facts, allowed=True):
        seen.update(caller=caller, secure=facts.secure_input, bundle=facts.bundle_id, before=facts.mark_before,
                    after=facts.mark_after)
        return types.SimpleNamespace(allowed=allowed)
    eyes = types.SimpleNamespace(mark=lambda: (1, 8))
    verdict, text = asyncio.run(gw._gate(Asker(), 812, 4711, "com.t", (1, 7), eyes, POLICY, off_loop, FrameFacts,
                                         evaluate, "ghost_watch"))
    assert sent == [{"cmd": "ax_view", "pid": 812, "window_id": 4711}] and verdict.allowed
    assert "481 passed" in text
    assert seen == {"caller": "ghost_watch", "secure": "secure-state", "bundle": "com.t", "before": (1, 7),
                    "after": (1, 8)}
    sent.clear()
    verdict, text = asyncio.run(gw._gate(Asker(), None, "w0", "", (1, 7), eyes, POLICY, off_loop, FrameFacts,
                                         lambda c, f: evaluate(c, f, allowed=False), "ghost_watch"))
    assert sent == [{"cmd": "ax_view"}] and text == "" and seen["bundle"] is None   # refused: no text


def test_the_apps_bundle_and_secure_entry_are_asked_of_the_system(monkeypatch):
    from backend.core import secure_input
    from backend.ghost_hands import running_apps
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: f"com.app.{pid}")
    assert gw._bundle_of(5) == "com.app.5"

    def broken(pid):
        raise RuntimeError("no such process")
    monkeypatch.setattr(running_apps, "bundle_of", broken)
    assert gw._bundle_of(5) == ""
    monkeypatch.setattr(secure_input, "read", lambda: "state")
    assert gw._secure_input() == "state"


def test_a_learned_row_missing_a_count_counts_none_even_at_a_low_promotion_mark(tmp_path):
    learned = gw.Learned(tmp_path / "learned.json")
    learned.observe("com.t", "k", "visual")
    row = learned._data["conditions"][learned._key("com.t")]["k"]
    row.pop("text", None)
    assert learned.modality("com.t", "k", dataclasses.replace(POLICY, promote_after=1)) == ladder.VISUAL_REQUIRED


def test_an_acting_watch_of_a_visual_condition_is_confirmed_by_two_looks(monkeypatch, tmp_path):
    j, out = judge("the progress bar is full now", client=Client(seen={3, 4}), acts=True, tmp_path=tmp_path,
                   monkeypatch=monkeypatch)
    assert asyncio.run(j.frame(px(3), frame={}, window_text="", settled=yes,
                               to_send=sent(px(3)))) is False     # one look: not yet
    assert asyncio.run(j.frame(px(4), frame={}, window_text="", settled=yes,
                               to_send=sent(px(4)))) is True
    assert out.looks == 2


def test_an_owed_look_once_taken_is_not_owed_again(monkeypatch, tmp_path):
    paced = dataclasses.replace(POLICY, look_interval_s=0.05, look_interval_max_s=0.05)
    client = Client(seen=())
    j, _ = judge("build passes", client=client, policy=paced, tmp_path=tmp_path, monkeypatch=monkeypatch)
    asyncio.run(j.frame(px(1), frame={}, window_text="", settled=yes,
                               to_send=sent(px(1))))
    asyncio.run(j.frame(px(2), frame={}, window_text="", settled=yes,
                               to_send=sent(px(2))))
    assert j.retry_in() is not None and client.asked == 1

    async def later():
        await asyncio.sleep(0.07)
        return await j.retry()
    assert asyncio.run(later()) is False and client.asked == 2                # the owed look, taken
    assert j.retry_in() is None                                               # and not owed again


def test_with_no_process_named_for_the_workspace_the_placed_windows_app_is_asked(desk, monkeypatch):
    asked = []

    async def workspace_for(actuator, app, *, require=False):
        return ghost_mode.Workspace(True, pid=None, window="Builds", frame=WINDOW, geometry=GHOST)

    async def to_ghost(app, *, consent=None, **k):
        return ghost_placement.Placement(ghost_placement.PLACED, app, "placed", pid=901)
    monkeypatch.setattr(ghost_mode, "workspace_for", workspace_for)
    monkeypatch.setattr(ghost_placement, "to_ghost", to_ghost)
    monkeypatch.setattr(gw, "_bundle_of", lambda pid: asked.append(pid) or "com.apple.terminal")
    run_watch(desk, [7], "Build 481 passed", CLEAN, ocr_hits=())
    assert asked and asked[0] == 901


def test_the_gate_reads_the_windows_controls_once_for_every_reader_of_the_frame(monkeypatch):
    from backend.core.frame_gate import FrameFacts
    sent = []

    class Asker:
        async def request(self, cmd):
            sent.append(cmd)
            return {"ok": True, "elements": [{"id": "e1", "label": "Builds"}]}

    async def off_loop(fn, *a):
        return fn(*a)
    monkeypatch.setattr(gw, "_secure_input", lambda: None)
    seen = []

    def evaluate(caller, facts):
        seen.append(facts.ax_view)
        return types.SimpleNamespace(allowed=True)
    eyes = types.SimpleNamespace(mark=lambda: (1, 7))
    observed = {"ax_view": {"ok": True, "elements": [{"id": "e9", "label": "read by the observer"}]}}
    _, text = asyncio.run(gw._gate(Asker(), 812, 4411, "com.t", (1, 7), eyes, POLICY, off_loop, FrameFacts,
                                   evaluate, "ghost_watch", frame=observed))
    assert sent == [] and seen[-1] is observed["ax_view"] and "read by the observer" in text
    fresh = {}
    asyncio.run(gw._gate(Asker(), 812, 4411, "com.t", (1, 7), eyes, POLICY, off_loop, FrameFacts, evaluate,
                         "ghost_watch", frame=fresh))
    assert len(sent) == 1 and fresh["ax_view"] == {"ok": True, "elements": [{"id": "e1", "label": "Builds"}]}
