"""The recogniser's list depends on what the voice loop is doing, and a phrase on how easily speech is mistaken for it.

2026-11-30 (live): "now's" was heard as "notes". One flat list of 256 phrases was biased at one weight, measured
ten days earlier on 7 wake phrases. Nothing here loads a model or opens the memory; the dictionary is a stand-in.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.voice import asr_bias_calibration as cal
from backend.voice import asr_bias_tiers as tiers
from backend.voice.asr_context import AsrContextRegistry, InstalledApp
from tests.voice.bias_support import LEXICON, bias_policy, ledgers, lexicon  # noqa: F401 -- fixtures
from tests.voice.test_asr_context import Inventory, Sink, settle, status

PROFILE = "UID-1|built_in|48000"


# ------------------------------------------------------------------ the policy

def test_the_shipped_policy_holds():
    found = tiers.policy()
    assert found["states"][tiers.STATE_IDLE] == ["assistants"]
    assert set(found["states"][tiers.STATE_ACTIVE]) == set(tiers.SOURCES)
    assert found["unless"] == frozenset(tiers.CONDITIONS)
    assert found["inflections"][0] == "ing" and found["damp_at"] <= 1.0      # longest suffix first


@pytest.mark.parametrize("change", [
    lambda s: s.pop("tiers"), lambda s: s.pop("collision"),
    lambda s: s["tiers"]["wake_only_idle"].update(sources=[]),
    lambda s: s["tiers"]["active_command_apps"].update(sources=["assistants", "everything"]),
    lambda s: s["tiers"]["common_word_damped"].update(unless=["always"]),
    lambda s: s["collision"].update(inflections=["s", "3d"]),
    lambda s: s["collision"].update(short_letters=0), lambda s: s["collision"].update(short_letters=2.5),
    lambda s: s["collision"].update(dense_neighbours=True), lambda s: s["collision"].update(damp_at=1.5),
    lambda s: s["collision"].update(dense_neighbours=2.5),
    lambda s: s["collision"].update(damp_at=0),
])
def test_a_policy_that_does_not_hold_gives_no_tiers_and_says_so_once(bias_policy, caplog, change):
    change(bias_policy)
    tiers._said.clear()
    caplog.set_level(logging.WARNING, logger="JARVIS.AsrBiasTiers")
    assert tiers.policy_or_none() is None and tiers.policy_or_none() is None
    assert caplog.text.count("no tiers") == 1


# ------------------------------------------------------------------ collision

def test_a_word_is_scored_by_the_dictionary_words_one_letter_away():
    found = tiers.policy()
    assert tiers.neighbours("note", LEXICON) == 9 and tiers.neighbours("slack", LEXICON) == 1
    assert tiers.neighbour_words("slack", LEXICON) == frozenset({"black"})
    assert tiers.neighbours("finder", LEXICON) == 9                    # a letter changed (binder) and dropped (finer)
    assert tiers.collision("note", LEXICON, found) == 1.0              # 9 of 8: capped
    assert tiers.collision("slack", LEXICON, found) == pytest.approx(1 / 8)
    assert tiers.collision("preview", LEXICON, found) == 0.0           # a word with nothing near it
    assert tiers.collision("xcode", LEXICON, found) == 0.0             # not an ordinary word at all
    assert tiers.collision("", LEXICON, found) == 0.0


def test_an_inflection_is_scored_as_the_word_it_is_of():
    found = tiers.policy()
    assert tiers.base_form("notes", LEXICON, found["inflections"]) == "note"
    assert tiers.base_form("voting", LEXICON, ("ing",)) == ""          # "vot" is no word
    assert tiers.base_form("noted", LEXICON, ("ed", "d")) == "note"
    assert tiers.base_form("note", LEXICON, ()) == "note" and tiers.base_form("zzz", LEXICON, ("s",)) == ""
    assert tiers.collision("notes", LEXICON, found) == 1.0


def test_a_short_word_is_dense_by_its_length_and_a_phrase_scores_as_its_least_colliding_word():
    found = tiers.policy()
    assert tiers.collision("pal", LEXICON, found) == 1.0               # three letters
    assert tiers.collision("mail", LEXICON, found) == 0.0              # four letters, no neighbour here
    assert tiers.collision("note pal", LEXICON, found) == 1.0
    assert tiers.collision("note slack", LEXICON, found) == pytest.approx(1 / 8)
    assert tiers.collision("note xcode", LEXICON, found) == 0.0


def test_a_phrase_is_damped_at_the_policys_score_or_when_a_calibration_measured_it(bias_policy):
    found = tiers.policy()
    assert tiers.damped("note", LEXICON, found) and not tiers.damped("slack", LEXICON, found)
    assert tiers.damped("preview", LEXICON, found, measured=["preview"])     # the rule was wrong; the bench was not
    bias_policy["collision"]["damp_at"] = 0.125
    assert tiers.damped("slack", LEXICON, tiers.policy())                    # at the score counts
    bias_policy["collision"]["dense_neighbours"] = 18
    assert not tiers.damped("note", LEXICON, {**tiers.policy(), "damp_at": 0.75})


def test_the_alphabet_is_the_dictionarys_own():
    words = frozenset({"añb", "ab"})
    assert tiers.neighbour_words("ab", words) == frozenset({"añb"})          # reached only through the letter ñ


# ------------------------------------------------------------------ made-up names

def test_made_up_names_are_the_same_every_time_and_nobodys():
    first, again = tiers.synthetic_names(12, LEXICON), tiers.synthetic_names(12, LEXICON)
    assert first == again and len(first) == len(set(first)) == 12
    assert not set(first) & LEXICON and all(n.isalpha() for n in first)
    lengths = sorted(len(w) for w in LEXICON)
    least, most = lengths[len(lengths) // 4], lengths[(3 * len(lengths)) // 4]
    assert all(least <= len(n) <= most for n in first)
    assert tiers.synthetic_names(0, LEXICON) == [] and tiers.synthetic_names(3, frozenset()) == []
    assert tiers.synthetic_names(5, LEXICON) == first[:5]


def test_a_made_up_name_is_spelled_as_the_dictionary_spells():
    words = frozenset({"abab", "baba", "abba"})
    for name in tiers.synthetic_names(3, words):
        assert set(name) <= {"a", "b"} and name not in words


# ------------------------------------------------------------------ the registry: the list by state

APPS = [InstalledApp("Notes", "/Applications/Notes.app"), InstalledApp("Xcode", "/Applications/Xcode.app"),
        InstalledApp("Slack", "/Applications/Slack.app"), InstalledApp("Finder", "/Applications/Finder.app")]


class Daemon:
    """What the registry sends, in order: ('list', phrases) and ('weight', w)."""

    def __init__(self, *, takes_weight: bool = True) -> None:
        self.frames: List[Tuple[str, Any]] = []
        self.takes_weight = takes_weight

    async def send(self, phrases: List[str], digest: str) -> bool:
        self.frames.append(("list", list(phrases)))
        return True

    async def set_weight(self, weight: float) -> bool:
        self.frames.append(("weight", weight))
        return self.takes_weight

    @property
    def lists(self) -> List[List[str]]:
        return [f[1] for f in self.frames if f[0] == "list"]

    @property
    def weights(self) -> List[float]:
        return [f[1] for f in self.frames if f[0] == "weight"]


def tiered(daemon: Daemon, *, engaged: Optional[Dict[str, Any]] = None, apps=APPS, ghost: Optional[List[str]] = None,
           memory: Optional[List[str]] = None, aliases: Optional[List[List[str]]] = None) -> AsrContextRegistry:
    state = engaged if engaged is not None else {"on": True, "lapses": None}

    async def remembered() -> List[str]:
        return list(memory or [])

    async def on_ghost() -> List[str]:
        return list(ghost or [])
    return AsrContextRegistry(daemon.send, inventory=Inventory(list(apps)), agents=lambda: ["JARVIS", "hey jarvis"],
                              aliases=lambda: aliases or [], memory=remembered, set_weight=daemon.set_weight,
                              engagement=lambda: (state["on"], state["lapses"]), ghost_apps=on_ghost)


def daemon_status(weight: Optional[float] = None, digest: Optional[str] = None, profile: str = PROFILE) -> Dict[str, Any]:
    return {"asr_context": {"max_phrases": 50, "digest": digest, "weight_per_token": weight, "profile": profile}}


def file_calibration(folder, phrases: List[str], weight: float, *, profile: str = PROFILE, inserted=None,
                     at: str = "2026-12-01T00:00:00Z") -> None:
    record: Dict[str, Any] = {"schema": cal.SCHEMA, "profile": profile, "phrases": phrases, "weight_per_token": weight,
                              "at": at}
    if inserted is not None:
        record["inserted"] = inserted
    cal.append(record, folder / cal.LEDGER)


async def boot(reg: AsrContextRegistry, running: List[str], **st: Any) -> None:
    await reg.handle("status", daemon_status(**st))
    await reg.handle("apps_running", {"apps": [{"name": n, "active": i == len(running) - 1} for i, n in enumerate(running)]})
    await settle(reg)


def test_nobody_talking_with_jarvis_only_the_wake_phrases_are_biased(lexicon, ledgers):
    daemon = Daemon()
    reg = tiered(daemon, engaged={"on": False, "lapses": None})
    asyncio.run(boot(reg, ["Notes", "Xcode"]))
    assert daemon.lists[-1] == ["jarvis", "hey jarvis"] and reg.sent_state == tiers.STATE_IDLE
    assert "notes" in reg.phrases() and "xcode" in reg.phrases()        # the whole vocabulary is still known


def test_in_a_conversation_apps_are_biased_less_those_ordinary_speech_collides_with(lexicon, ledgers):
    daemon = Daemon()
    reg = tiered(daemon)
    asyncio.run(boot(reg, ["Notes", "Xcode"]))
    # Xcode is in front (activated last). Notes is running too, but it is a common word and behind:
    # left out. Slack, installed and not a colliding word in this dictionary, is in; Finder is not.
    assert daemon.lists[-1] == ["jarvis", "hey jarvis", "xcode", "slack"]
    assert reg.sent_state == tiers.STATE_ACTIVE


def test_a_damped_app_is_biased_only_while_in_front_or_on_jarviss_display(lexicon, ledgers):
    def listed(running: List[str], ghost: Optional[List[str]] = None) -> List[str]:
        daemon = Daemon()
        asyncio.run(boot(tiered(daemon, ghost=ghost), running))
        return daemon.lists[-1]
    assert "notes" in listed(["Xcode", "Notes"])                       # Notes in front
    assert "notes" not in listed(["Notes", "Xcode"])                   # running, behind Xcode
    assert "notes" in listed(["Notes", "Xcode"], ghost=["Notes"])      # on JARVIS's own display
    assert "finder" in listed(["Xcode"], ghost=["Finder"])             # there, though not reported running
    assert "finder" not in listed(["Xcode"])                           # installed, a common word, nowhere in sight


def test_the_policy_says_which_conditions_excuse_a_damped_phrase(lexicon, ledgers, bias_policy):
    def listed(unless: List[str]) -> List[str]:
        bias_policy["tiers"]["common_word_damped"]["unless"] = unless
        daemon = Daemon()
        asyncio.run(boot(tiered(daemon, ghost=["Finder"]), ["Xcode", "Notes"]))
        return daemon.lists[-1]
    assert {"notes", "finder"} <= set(listed(["focused", "on_ghost_display"]))
    assert "notes" in listed(["focused"]) and "finder" not in listed(["focused"])
    assert "finder" in listed(["on_ghost_display"]) and "notes" not in listed(["on_ghost_display"])
    assert not {"notes", "finder"} & set(listed([]))


def test_an_alias_and_a_remembered_name_are_judged_like_any_phrase(lexicon, ledgers):
    daemon = Daemon()
    reg = tiered(daemon, memory=["Tote", "Zorvex"], aliases=[["xcode", "pal"], ["notes", "safari"]])
    asyncio.run(boot(reg, ["Notes", "Xcode"]))
    last = daemon.lists[-1]
    assert "zorvex" in last and "tote" not in last                     # a remembered common word is damped
    assert "pal" in last                                               # the alias of the app in front
    assert "safari" in last and "notes" not in last                    # a damped app's distinct alias stays


def test_what_a_calibration_measured_inserted_is_damped_whatever_the_rule_says(lexicon, ledgers):
    file_calibration(ledgers, ["jarvis"], 2.0, inserted=["slack"])
    daemon = Daemon()
    asyncio.run(boot(tiered(daemon), ["Xcode"]))
    assert "slack" not in daemon.lists[-1]
    file_calibration(ledgers, ["jarvis"], 2.0, inserted=[], at="2026-12-02T00:00:00Z")      # measured again: clean
    daemon = Daemon()
    asyncio.run(boot(tiered(daemon), ["Xcode"]))
    assert "slack" in daemon.lists[-1]


def test_each_state_is_built_only_from_its_sources(lexicon, ledgers, bias_policy):
    bias_policy["tiers"]["active_command_apps"]["sources"] = ["assistants", "running"]
    daemon = Daemon()
    asyncio.run(boot(tiered(daemon, memory=["Zorvex"]), ["Xcode"]))
    assert daemon.lists[-1] == ["jarvis", "hey jarvis", "xcode"]      # no installed app, no remembered name
    bias_policy["tiers"]["active_command_apps"]["sources"] = ["remembered", "installed"]
    daemon = Daemon()
    asyncio.run(boot(tiered(daemon, memory=["Zorvex"]), ["Xcode"]))
    assert daemon.lists[-1] == ["zorvex", "slack", "xcode"]           # by rank: remembered, then installed by name


def test_without_tiers_in_the_policy_only_the_wake_phrases_are_sent(lexicon, ledgers, bias_policy):
    bias_policy.pop("tiers")
    daemon = Daemon()
    asyncio.run(boot(tiered(daemon), ["Xcode"]))
    assert daemon.lists[-1] == ["jarvis", "hey jarvis"]


def test_the_list_is_still_cut_at_the_daemons_bound(lexicon, ledgers):
    daemon = Daemon()
    reg = tiered(daemon)

    async def go():
        await reg.handle("status", {"asr_context": {"max_phrases": 3, "digest": None, "profile": PROFILE}})
        await reg.handle("apps_running", {"apps": [{"name": "Xcode"}]})
        await settle(reg)
    asyncio.run(go())
    assert daemon.lists[-1] == ["jarvis", "hey jarvis", "xcode"]


# ------------------------------------------------------------------ the registry: the weight

def test_each_list_gets_the_weight_measured_on_it(lexicon, ledgers):
    file_calibration(ledgers, ["jarvis", "hey jarvis"], 9.0)
    file_calibration(ledgers, ["jarvis", "hey jarvis", "xcode", "slack", "notes"], 0.5)
    state = {"on": False, "lapses": None}
    daemon = Daemon()
    reg = tiered(daemon, engaged=state)

    async def go():
        await boot(reg, ["Xcode"])
        idle = list(daemon.frames)
        state["on"] = True
        reg.note_activity()
        await settle(reg)
        return idle
    idle = asyncio.run(go())
    # The daemon held no list yet: a weight alone biases nothing, so it may go first.
    assert idle == [("weight", 9.0), ("list", ["jarvis", "hey jarvis"])]
    # Into a conversation the weight FALLS: it is sent before its longer list.
    assert daemon.frames[len(idle):] == [("weight", 0.5), ("list", ["jarvis", "hey jarvis", "xcode", "slack"])]
    assert reg.sent_weight == 0.5 and reg.weight_basis == cal.CALIBRATED
    assert reg.status()["state"] == tiers.STATE_ACTIVE and reg.status()["weight_per_token"] == 0.5


def test_going_idle_sends_the_shorter_list_before_its_higher_weight(lexicon, ledgers):
    file_calibration(ledgers, ["jarvis", "hey jarvis"], 9.0)
    file_calibration(ledgers, ["jarvis", "hey jarvis", "xcode", "slack"], 0.5)
    state = {"on": True, "lapses": None}
    daemon = Daemon()
    reg = tiered(daemon, engaged=state)

    async def go():
        await boot(reg, ["Xcode"])
        before = len(daemon.frames)
        state["on"] = False
        reg.note_activity()
        await settle(reg)
        return before
    before = asyncio.run(go())
    assert daemon.frames[before:] == [("list", ["jarvis", "hey jarvis"]), ("weight", 9.0)]


def test_a_list_no_calibration_covers_gets_the_safe_weight_and_one_note(lexicon, ledgers, caplog):
    file_calibration(ledgers, ["jarvis", "hey jarvis"], 9.0)
    caplog.set_level(logging.WARNING, logger="JARVIS.AsrBiasCalibration")
    daemon = Daemon()
    reg = tiered(daemon)

    async def go():
        await boot(reg, ["Xcode"])
        await reg.handle("app_event", {"event": "launched", "app": {"name": "Zed"}})     # the list changes again
        await settle(reg)
    asyncio.run(go())
    assert daemon.weights == [cal.drift_policy()["safe_fallback_weight"]] and reg.weight_basis == cal.FALLBACK
    assert caplog.text.count("The safe weight") == 1
    [note] = cal.drift_records()
    assert (note["profile"], note["state"], note["calibrated_size"]) == (PROFILE, tiers.STATE_ACTIVE, 2)


def test_a_weight_the_daemon_lost_is_sent_again(lexicon, ledgers):
    file_calibration(ledgers, ["jarvis", "hey jarvis", "xcode", "slack"], 0.5)
    daemon = Daemon()
    reg = tiered(daemon)

    async def go():
        await boot(reg, ["Xcode"])
        assert daemon.weights == [0.5]
        await reg.handle("status", daemon_status(weight=0.5, digest=reg.sent_digest))    # in agreement
        await settle(reg)
        assert daemon.weights == [0.5]
        await reg.handle("status", daemon_status(weight=9.0, digest=reg.sent_digest))    # a restarted daemon's own
        await settle(reg)
    asyncio.run(go())
    assert daemon.weights == [0.5, 0.5] and len(daemon.lists) == 1


def test_a_weight_the_daemon_did_not_take_is_tried_again(lexicon, ledgers):
    file_calibration(ledgers, ["jarvis", "hey jarvis", "xcode", "slack"], 0.5)
    daemon = Daemon(takes_weight=False)
    reg = tiered(daemon)

    async def go():
        await boot(reg, ["Xcode"])
        daemon.takes_weight = True
        reg.request()
        await settle(reg)
    asyncio.run(go())
    assert daemon.weights == [0.5, 0.5] and reg.sent_weight == 0.5


def test_another_microphone_is_another_calibration(lexicon, ledgers):
    file_calibration(ledgers, ["jarvis", "hey jarvis", "xcode", "slack"], 0.5)
    file_calibration(ledgers, ["jarvis", "hey jarvis", "xcode", "slack"], 3.0, profile="AIR|bluetooth|24000")
    daemon = Daemon()
    reg = tiered(daemon)

    async def go():
        await boot(reg, ["Xcode"])
        await reg.handle("status", daemon_status(weight=0.5, digest=reg.sent_digest, profile="AIR|bluetooth|24000"))
        await settle(reg)
    asyncio.run(go())
    assert daemon.weights == [0.5, 3.0] and reg.profile == "AIR|bluetooth|24000"


def test_the_operators_own_weight_is_never_overridden(lexicon, ledgers, monkeypatch):
    monkeypatch.setenv("JARVIS_AUDIOD_STT_BIAS_WEIGHT", "4")
    daemon = Daemon()
    reg = tiered(daemon, engaged={"on": False, "lapses": None})
    asyncio.run(boot(reg, ["Xcode"]))
    assert daemon.weights == [] and not reg.tiered()
    assert {"xcode", "notes", "slack"} <= set(daemon.lists[-1])        # the whole vocabulary, as before the tiers


def test_a_registry_that_cannot_set_a_weight_sends_the_whole_vocabulary():
    sink = Sink()
    reg = AsrContextRegistry(sink, inventory=Inventory(list(APPS)), agents=lambda: ["jarvis"], aliases=lambda: [])

    async def go():
        await reg.handle("status", status())
        await settle(reg)
    asyncio.run(go())
    assert not reg.tiered() and {"notes", "slack", "xcode", "finder"} <= set(sink.sent[-1][0])


def test_without_a_drift_guard_the_list_goes_with_no_weight(lexicon, ledgers, bias_policy):
    bias_policy.pop("drift_guard")
    daemon = Daemon()
    reg = tiered(daemon)
    asyncio.run(boot(reg, ["Xcode"], weight=9.0))
    assert daemon.weights == [0.0] and daemon.frames[0] == ("weight", 0.0)      # the bias is off, before the list


# ------------------------------------------------------------------ the registry: following the state

def test_the_state_is_asked_of_the_voice_loop_and_unknown_is_idle():
    daemon = Daemon()
    assert tiered(daemon, engaged={"on": True, "lapses": 3.0}).state() == tiers.STATE_ACTIVE
    assert tiered(daemon, engaged={"on": False, "lapses": None}).state() == tiers.STATE_IDLE

    def broken() -> Tuple[bool, Optional[float]]:
        raise RuntimeError("no loop")
    reg = AsrContextRegistry(daemon.send, set_weight=daemon.set_weight, engagement=broken)
    assert reg.state() == tiers.STATE_IDLE
    assert AsrContextRegistry(daemon.send, set_weight=daemon.set_weight).state() == tiers.STATE_ACTIVE


def test_activity_rebuilds_only_when_the_state_changed(lexicon, ledgers):
    state = {"on": True, "lapses": None}
    daemon = Daemon()
    reg = tiered(daemon, engaged=state)

    async def go():
        await boot(reg, ["Xcode"])
        sends = reg.sends
        reg.note_activity()
        await settle(reg)
        assert reg.sends == sends                                     # nothing changed: nothing rebuilt
        state["on"] = False
        reg.note_activity()
        await settle(reg)
        return sends
    sends = asyncio.run(go())
    assert reg.sends == sends + 1 and reg.sent_state == tiers.STATE_IDLE


def test_a_conversation_that_ends_by_time_alone_is_noticed_by_one_timer(lexicon, ledgers):
    state = {"on": True, "lapses": 0.05}
    daemon = Daemon()
    reg = tiered(daemon, engaged=state)

    async def go():
        await boot(reg, ["Xcode"])
        assert reg._lapse is not None and reg.sent_state == tiers.STATE_ACTIVE
        state["on"], state["lapses"] = False, None                    # the follow-up window closes: no event
        await asyncio.sleep(0.25)
        await settle(reg)
    asyncio.run(go())
    assert reg.sent_state == tiers.STATE_IDLE and daemon.lists[-1] == ["jarvis", "hey jarvis"]
    assert reg._lapse is None                                         # idle: no timer kept


def test_no_timer_for_a_conversation_already_over(lexicon, ledgers):
    daemon = Daemon()
    reg = tiered(daemon, engaged={"on": False, "lapses": 5.0})
    asyncio.run(boot(reg, ["Xcode"]))
    assert reg._lapse is None


def test_an_app_on_jarviss_display_is_biased_though_nothing_reports_it_running_or_installed(lexicon, ledgers):
    daemon = Daemon()
    asyncio.run(boot(tiered(daemon, ghost=["Zed"]), ["Xcode"]))
    assert "zed" in daemon.lists[-1]


def test_a_rising_weight_waits_for_its_list_and_a_list_not_taken_holds_it_back(lexicon, ledgers):
    file_calibration(ledgers, ["jarvis", "hey jarvis"], 9.0)

    class Refusing(Daemon):
        async def send(self, phrases, digest):
            self.frames.append(("list", list(phrases)))
            return False
    daemon = Refusing()
    reg = tiered(daemon, engaged={"on": False, "lapses": None})
    asyncio.run(boot(reg, ["Xcode"], weight=0.5))
    assert daemon.weights == [] and reg.sent_weight is None


def test_a_weight_already_in_force_is_still_claimed_so_a_reconnect_carries_it(lexicon, ledgers):
    file_calibration(ledgers, ["jarvis", "hey jarvis", "xcode", "slack"], 0.5)
    daemon = Daemon()
    reg = tiered(daemon)
    asyncio.run(boot(reg, ["Xcode"], weight=0.5))
    assert daemon.weights == [0.5] and reg.sent_weight == 0.5


def test_install_follows_every_frame_for_the_state(monkeypatch):
    from backend.voice import asr_context

    class Link:
        def __init__(self) -> None:
            self.handlers: Dict[str, List[Any]] = {}

        def on(self, kind: str, handler: Any) -> None:
            self.handlers.setdefault(kind, []).append(handler)
    link = Link()
    reg = asr_context.install(link)
    noticed: List[str] = []
    monkeypatch.setattr(reg, "note_activity", lambda: noticed.append("x"))
    for handler in link.handlers["*"]:
        asyncio.run(handler(object()))
    assert noticed == ["x"]


def test_no_timer_while_a_command_runs(lexicon, ledgers):
    daemon = Daemon()
    reg = tiered(daemon, engaged={"on": True, "lapses": None})
    asyncio.run(boot(reg, ["Xcode"]))
    assert reg._lapse is None


def test_what_is_on_jarviss_display_is_asked_each_build_and_a_failure_is_nothing(lexicon, ledgers):
    daemon = Daemon()
    calls = {"n": 0}

    async def on_ghost() -> List[str]:
        calls["n"] += 1
        raise OSError("no leases")
    reg = AsrContextRegistry(daemon.send, inventory=Inventory(list(APPS)), agents=lambda: ["jarvis"],
                             aliases=lambda: [], set_weight=daemon.set_weight, ghost_apps=on_ghost)
    asyncio.run(boot(reg, ["Xcode"]))
    assert calls["n"] >= 1 and "finder" not in daemon.lists[-1]


def test_sightings_are_counted_against_what_the_recogniser_holds_now(lexicon, ledgers, monkeypatch):
    from backend.voice import asr_bias_ledger
    seen: List[List[str]] = []
    monkeypatch.setattr(asr_bias_ledger, "note", lambda text, addressed, phrases: seen.append(list(phrases)) or False)
    monkeypatch.setattr(asr_bias_ledger, "save", lambda: None)
    daemon = Daemon()
    idle = tiered(daemon, engaged={"on": False, "lapses": None})
    whole = AsrContextRegistry(Sink(), inventory=Inventory(list(APPS)), agents=lambda: ["jarvis"], aliases=lambda: [])

    async def go():
        await boot(idle, ["Xcode"])
        idle.note_transcript("open notes", addressed=False)
        await whole.handle("status", status())
        await settle(whole)
        whole.note_transcript("open notes", addressed=False)
    asyncio.run(go())
    assert seen[0] == ["jarvis", "hey jarvis"]                         # the tiered list, as sent
    assert {"notes", "xcode"} <= set(seen[1])                          # untiered: the whole vocabulary


def test_a_phrase_may_be_damped_only_at_a_score_of_exactly_one(bias_policy):
    bias_policy["collision"].update(damp_at=1.0)
    assert tiers.policy()["damp_at"] == 1.0


def test_spelling_is_learned_from_words_of_three_letters_or_more_made_of_letters_alone():
    assert tiers._spelling(frozenset({"abc", "de", "f-gh"})) == (("ab",), {"ab": ("c",), "bc": ("",)})


def test_a_made_up_word_may_end_once_it_is_as_long_as_its_floor():
    words = frozenset({"abcd", "abcde"})
    assert {tiers._made_up_word(f"seed-{i}", words, 4, 6) for i in range(60)} == {"abcd", "abcde"}


def test_names_are_tried_for_a_bounded_number_of_times_and_one_name_can_be_asked_for(monkeypatch):
    words, tried = frozenset({"abcd", "bcde", "cdef", "defa"}), []
    monkeypatch.setattr(tiers, "_made_up_word", lambda seed, words, least, most: tried.append(seed) or "ab")
    assert tiers.synthetic_names(1, words) == [] and len(tried) == 64 * 2      # 64 tries a name, and a round more
    made = iter(["ab", "abce", "bcdf"])
    monkeypatch.setattr(tiers, "_made_up_word", lambda seed, words, least, most: next(made))
    assert tiers.synthetic_names(1, words) == ["abce"]


def test_an_inflection_must_end_the_word():
    assert tiers.base_form("notes", frozenset({"not"}), ("ed",)) == ""        # "not" is a word, but "notes" is not "not"+"ed"


def test_a_made_up_word_is_never_shorter_than_its_floor_nor_longer_than_its_ceiling():
    words = frozenset({"abab", "ababab", "ababzz", "babazz"})
    made = [tiers._made_up_word(f"seed-{i}", words, 4, 6) for i in range(60)]
    assert all(4 <= len(w) <= 6 for w in made if w), made


def test_a_name_shorter_than_the_floor_is_never_offered(monkeypatch):
    words = frozenset({"abcd", "bcde", "cdef", "defa"})
    made = iter(["ab", "abce", "bcdf", "cdea", "deab", "eabc"])
    monkeypatch.setattr(tiers, "_made_up_word", lambda seed, words, least, most: next(made))
    assert tiers.synthetic_names(2, words) == ["abce", "bcdf"]
