"""What happened while no cockpit was attached, told from the event journal."""
from __future__ import annotations

import pytest

from backend.core.ouroboros.ui import cockpit_away as ca


def ev(kind, ref, say="", **data):
    return {"kind": kind, "id": ref, "say": say, "data": data}


def landed(ref, **data):
    return ev("op.completed", ref, "completed", outcome="landed", **data)


def told(*events, **kw):
    return ca.summary(events, **{"left_at": 100.0, "now": 160.0, **kw})


def test_each_operation_that_ended_is_told_once_in_its_own_words():
    away = told(ev("op.started", "o-1", "move  redaction\noff the loop"), landed("o-1"),
                landed("o-2", held_for_restart=True), ev("op.phase", "o-3", "plan"))
    assert away.items == (ca.Item("o-1", ca.LANDED, "move redaction off the loop"), ca.Item("o-2", ca.HELD))
    assert (away.count(ca.LANDED), away.count(ca.HELD), away.count(ca.UNDONE), away.seconds) == (1, 1, 0, 60.0)


def test_a_landing_undone_in_the_same_absence_is_undone_not_landed():
    away = told(landed("o-1"), landed("o-2"), ev("op.undone", "o-1", "click rate fell"))
    assert [(i.ref, i.kind) for i in away.items] == [("o-2", ca.LANDED), ("o-1", ca.UNDONE)]


def test_an_undo_of_something_landed_before_the_absence_is_told():
    assert told(ev("op.undone", "o-9")).count(ca.UNDONE) == 1


@pytest.mark.parametrize("event", [
    ev("op.completed", "o-1", outcome="proposed"), ev("op.completed", "o-1"), ev("op.failed", "o-1"),
    ev("plan.waiting", "o-1", outcome="landed"), landed(""), {"kind": "op.completed", "id": "o-1", "data": "landed"}, {}])
def test_what_did_not_land_or_get_undone_is_not_counted(event):
    assert told(event).items == ()


def test_only_a_stated_hold_is_a_hold():
    assert told(landed("o-1", held_for_restart="no")).count(ca.LANDED) == 1


def test_a_clock_set_back_is_no_time_and_what_was_lost_is_kept():
    away = told(now=50.0, lost=3)
    assert (away.seconds, away.lost, told(lost=-1).lost) == (0.0, 3, 0)


# -- what is said on return ------------------------------------------------------------------------------


def of(*kinds, **kw):
    return ca.Away(**{"seconds": 7800.0, "items": tuple(ca.Item(f"o-{n}", k) for n, k in enumerate(kinds)), **kw})


@pytest.mark.parametrize("away, needs, want", [
    (of(ca.LANDED, ca.LANDED, ca.HELD, spent_usd=0.21), 1,
     "While you were away (2h 10m) I landed 2 changes, held 1 change and need you for 1. Spent $0.21. /away for the list."),
    (of(ca.UNDONE), 0, "While you were away (2h 10m) I undid 1 change. /away for the list."),
    (of(spent_usd=0.0), 2, "While you were away (2h 10m) I need you for 2. /away for the list."),
    (of(ca.LANDED, lost=4), 0, "While you were away (2h 10m) I landed 1 change. Part of the journal was gone, so there "
                               "may be more. /away for the list."),
    (of(spent_usd=1.0), 0, "")])
def test_the_return_is_one_sentence_and_nothing_is_said_of_nothing(away, needs, want):
    assert ca.sentence(away, needs) == want


# -- noticing it -----------------------------------------------------------------------------------------


class Journal:
    def __init__(self):
        self.at, self.asked = 5, []

    def watch(self, tmp_path, min_s=60.0):
        def tell(absence, now):
            self.asked.append(absence)
            return ca.Away(seconds=now - absence.left_at)
        return ca.AwayWatch(min_s, path=tmp_path / "o" / "away.json", position=lambda: self.at, tell=tell)


def test_an_absence_is_told_once_from_where_it_began(tmp_path):
    journal = Journal()
    watch = journal.watch(tmp_path)
    assert watch.see(1, 0.0, 1.0) is None and watch.see(0, 100.0, 1.0) is None and watch.see(0, 150.0, 1.5) is None
    journal.at = 9
    away = watch.see(2, 160.0, 1.25)
    assert (away.seconds, away.spent_usd) == (60.0, 0.25)
    assert journal.asked == [ca.Absence(5, 100.0, 9, 160.0)] == [ca.last_absence(tmp_path / "o" / "away.json")]
    assert watch.see(1, 161.0, 2.0) is None


def test_a_dropped_connection_is_no_absence(tmp_path):
    watch = Journal().watch(tmp_path)
    watch.see(1, 0.0), watch.see(0, 100.0)
    assert watch.see(1, 159.9) is None


def test_an_absence_that_a_restart_interrupts_is_still_one(tmp_path):
    journal = Journal()
    journal.watch(tmp_path).see(0, 100.0, 1.0)
    journal.at = 7
    second = journal.watch(tmp_path)
    assert second.see(0, 500.0, 0.0) is None
    away = second.see(1, 1000.0, 0.5)
    assert away.seconds == 900.0 and away.spent_usd is None and journal.asked[0].left_after == 5
    third = journal.watch(tmp_path)                                # it ended: the next process does not tell it again
    assert third.see(1, 2000.0) is None


def test_back_before_the_new_process_looked(tmp_path):
    journal = Journal()
    journal.watch(tmp_path).see(0, 100.0)
    assert journal.watch(tmp_path).see(1, 400.0).seconds == 300.0


def test_an_ended_absence_is_followed_by_a_new_one(tmp_path):
    watch = Journal().watch(tmp_path)
    for attached, now in ((0, 100.0), (1, 300.0)):
        watch.see(attached, now)
    again = Journal().watch(tmp_path)
    again.see(0, 900.0)
    assert again.see(1, 1000.0).seconds == 100.0


def test_what_cannot_be_kept_is_said_and_the_cockpit_goes_on(tmp_path, caplog):
    watch = ca.AwayWatch(1.0, path=tmp_path / "x.json", position=lambda: 1 / 0)
    assert watch.see(0, 0.0) is None and "the time away was not kept" in caplog.text
    assert watch.see(1, 100.0) is None


@pytest.mark.parametrize("text", ["", "[]", '{"left_after": 1}', '{"left_after": "x", "left_at": 1, "back_after": null, "back_at": null}'])
def test_a_file_that_does_not_hold_is_no_absence(tmp_path, text):
    path = tmp_path / "away.json"
    path.write_text(text)
    assert ca.last_absence(path) is None and ca.last_absence(tmp_path / "none.json") is None


# -- the journal and the command ---------------------------------------------------------------------------


class Pages:
    """The journal, two events a page."""

    def __init__(self, *events, lost=0):
        self.events, self.lost = [dict(e, seq=n) for n, e in enumerate(events, 1)], lost

    def read(self, after=0, limit=None):
        from backend.core.event_spine import Batch
        page = [e for e in self.events if e["seq"] > after][:2]
        lost, self.lost = self.lost, 0
        return Batch(tuple(page), lost, page[-1]["seq"] if page else after)


def test_only_what_happened_during_the_absence_is_read(monkeypatch):
    from backend.core import event_spine
    monkeypatch.setattr(event_spine, "read", Pages(*[landed(f"o-{n}") for n in range(1, 8)], lost=2).read)
    away = ca.told_of(ca.Absence(2, 100.0, 5, 160.0), now=999.0)
    assert [i.ref for i in away.items] == ["o-3", "o-4", "o-5"] and (away.seconds, away.lost) == (60.0, 2)
    assert len(ca.told_of(ca.Absence(0, 100.0), now=130.0).items) == 7


def test_away_lists_each_with_what_may_be_typed(tmp_path, monkeypatch):
    from backend.core import event_spine
    from backend.core.ouroboros.governance import away_repl
    path = tmp_path / "away.json"
    assert "no time away" in away_repl.render(path)
    ca._keep(ca.Absence(0, 100.0, 9, 160.0), path)
    monkeypatch.setattr(event_spine, "read", Pages(ev("op.started", "o-1", "drop the lag"), landed("o-1"),
                                                   landed("o-2", held_for_restart=True)).read)
    assert away_repl.render(path).splitlines() == [
        "/away: you were away 1m 0s", "  o-1  landed  drop the lag  /undo o-1 · /why o-1", "  o-2  held  /why o-2"]
    monkeypatch.setattr(event_spine, "read", Pages(lost=3).read)
    ca._keep(ca.Absence(0, 100.0), path)
    shown = away_repl.render(path, now=110.0)
    assert shown.startswith("/away: gone 10s") and "nothing landed" in shown and "3 event(s) were already gone" in shown


def test_the_command_takes_no_words_and_never_raises(monkeypatch):
    from backend.core.ouroboros.governance import away_repl
    assert away_repl.dispatch_away_command("/away now").text == "usage: /away"
    monkeypatch.setattr(away_repl, "render", lambda: 1 / 0)
    assert away_repl.dispatch_away_command("/away") == away_repl.AwayDispatchResult(
        False, "/away could not be read (ZeroDivisionError)")


# -- in the cockpit -------------------------------------------------------------------------------------------


def cockpit(away, wall):
    from backend.core.ouroboros.ui import cockpit_live, cockpit_mode
    said = [away]
    watch = type("Watch", (), {"see": lambda self, attached, now, spent: said.pop() if said and attached else None})()
    return cockpit_live.CockpitLive("shadow", cockpit_mode.policy(), wall=lambda: wall[0], roster=lambda: (),
                                    attached=lambda: 1, watch=watch)


def test_the_cockpit_says_it_once_and_the_hint_goes_after_a_while():
    wall = [1000.0]
    live = cockpit(of(ca.LANDED, ca.HELD), wall)
    assert live.refresh() and [e.text for e in live.vm.entries] == [ca.sentence(of(ca.LANDED, ca.HELD))]
    assert (live.vm.hints.away_landed, live.vm.hints.away_needs_you) == (1, 0)
    wall[0] += live.policy.away_hint_s
    live.refresh()
    assert len(live.vm.entries) == 1 and live.vm.hints.away_landed is None


def test_a_quiet_absence_says_nothing():
    live = cockpit(of(), [1000.0])
    live.refresh()
    assert live.vm.entries == () and live.vm.hints.away_landed is None


def test_an_op_that_waits_is_said_and_hinted(monkeypatch):
    from backend.core.ouroboros.ui import cockpit_live
    monkeypatch.setattr(cockpit_live, "waiting_on_you", lambda vm: 2)
    live = cockpit(of(ca.LANDED), [1000.0])
    live.refresh()
    assert [e.text for e in live.vm.entries] == [ca.sentence(of(ca.LANDED), 2)] and live.vm.hints.away_needs_you == 2


def test_the_watch_is_told_who_is_attached_and_what_was_spent():
    from backend.core.ouroboros.ui import cockpit_live, cockpit_mode
    from backend.core.ouroboros.ui.cockpit_view_model import Spend
    seen = []
    watch = type("Watch", (), {"see": lambda self, *told: seen.append(told)})()
    tally = type("Tally", (), {"spend": lambda self: Spend(total_usd=0.4, by_op={})})()
    cockpit_live.CockpitLive("shadow", cockpit_mode.policy(), wall=lambda: 7.0, roster=lambda: (), tally=tally,
                             attached=lambda: 3, watch=watch).refresh()
    assert seen == [(3, 7.0, 0.4)]


def test_every_attached_terminal_counts(monkeypatch):
    from backend.core.ouroboros.governance import attention_ledger
    from backend.core.ouroboros.ui import cockpit_live
    ledger = attention_ledger.AttentionLedger()
    monkeypatch.setattr(attention_ledger, "get_attention_ledger", lambda: ledger)
    ledger.set_count(attention_ledger.SOURCE_COCKPIT, 2)
    ledger.set_count(attention_ledger.SOURCE_REPL, 1)
    assert cockpit_live.terminals() == 3


@pytest.mark.parametrize("away", [None, {}, {"min_s": 0, "hint_s": 5}, {"min_s": 5}, {"min_s": 5, "hint_s": "x"}])
def test_the_two_times_are_each_their_own_and_must_hold(away):
    from backend.core import policy_file
    from backend.core.ouroboros.ui import cockpit_mode
    section = dict(policy_file.section("cockpit"), away={"min_s": 11, "hint_s": 22})
    found = cockpit_mode.parse(section)
    assert (found.away_min_s, found.away_hint_s) == (11.0, 22.0)
    assert cockpit_mode.parse(dict(section, away=away)) is None
