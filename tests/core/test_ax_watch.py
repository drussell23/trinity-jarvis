"""Which apps are listened to, and what is known of their password fields (backend.ghost_hands.ax_watch)."""
from __future__ import annotations

import pytest

from backend.ghost_hands.ax_watch import AppShown, ObserverPool, SecureChecks


def app(pid, regular=True, visible=True):
    return AppShown(pid, regular, visible)


def sets(answer):
    return tuple(set(part) for part in answer)


def test_only_an_ordinary_app_with_a_window_is_listened_to():
    pool = ObserverPool(4)
    assert sets(pool.shown([app(1), app(2, regular=False), app(3, visible=False)])) == ({1}, set())
    assert pool.observed == {1}


def test_the_front_app_always_has_a_place_and_the_least_recent_gives_way():
    pool = ObserverPool(2)
    pool.shown([app(n) for n in (1, 2, 3)])
    pool.focused(2)
    assert pool.observed == {1, 2}
    assert sets(pool.focused(3)) == ({3}, {1}) and pool.observed == {2, 3}
    assert sets(pool.focused(2)) == (set(), set())
    assert sets(pool.focused(1)) == ({1}, {3})               # 3 was focused before 2 was again
    assert sets(pool.focused(1)) == (set(), set())           # again: it takes one place, not two


def test_an_app_that_hides_or_quits_is_let_go_and_comes_back_in_its_place():
    pool = ObserverPool(1)
    pool.shown([app(1), app(2)])
    pool.focused(1)
    pool.focused(2)
    assert sets(pool.shown([app(1), app(2, visible=False)])) == ({1}, {2})
    assert sets(pool.shown([app(1), app(2)])) == ({2}, {1})  # still the one focused last
    assert sets(pool.shown([app(1)])) == ({1}, {2})
    pool.shown([app(1), app(2)])
    assert pool.observed == {1}                              # it quit: another app may have its number now


def test_an_app_in_front_that_is_not_yet_listed_waits_for_the_list():
    pool = ObserverPool(1)
    pool.shown([app(1)])
    assert sets(pool.focused(9)) == (set(), set())
    assert sets(pool.shown([app(1), app(9)])) == ({9}, {1})


def test_a_slow_app_gives_its_place_up_until_it_quits():
    pool = ObserverPool(1)
    pool.shown([app(1), app(2)])
    pool.focused(1)
    assert sets(pool.slow(1)) == ({2}, {1}) and sets(pool.focused(1)) == (set(), set())
    pool.shown([app(2)])
    pool.focused(2)
    pool.shown([app(1), app(2)])
    assert sets(pool.focused(1)) == ({1}, {2})


def test_a_pool_without_a_place_is_refused():
    with pytest.raises(ValueError, match="max_observed_apps"):
        ObserverPool(0)


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def checks(clock):
    return SecureChecks(2.0, clock)


@pytest.mark.parametrize("found", [True, False])
def test_an_answer_is_kept_for_a_while_and_never_for_sending(checks, clock, found):
    assert checks.holds_password(7) is None
    assert checks.finish(checks.begin(7), found) is found
    clock.now += 1.99
    assert checks.holds_password(7) is found and checks.holds_password(7, fresh=True) is None
    assert checks.holds_password(8) is None
    clock.now += 0.01
    assert checks.holds_password(7) is None


def test_no_answer_in_time_is_not_none(checks):
    assert checks.finish(checks.begin(7), None) is None and checks.holds_password(7) is None
    assert checks.begin(7) is not None                       # and it may be asked again


@pytest.mark.parametrize("change", ["window_changed", "focus_changed", "gone"])
def test_a_change_drops_what_is_known_and_the_answer_on_its_way(checks, change):
    def happens():
        getattr(checks, change)(*(() if change == "focus_changed" else (7,)))
    checks.finish(checks.begin(7), False)
    happens()
    assert checks.holds_password(7) is None
    old = checks.begin(7)
    happens()
    new = checks.begin(7)
    assert new is not None                                   # the window as it is now is not being checked yet
    assert checks.finish(old, False) is None and checks.holds_password(7) is None
    assert checks.finish(new, True) is True and checks.holds_password(7) is True


def test_a_change_during_the_only_check_leaves_it_unknown(checks):
    running = checks.begin(7)
    checks.window_changed(7)
    assert checks.finish(running, False) is None and checks.holds_password(7) is None
    running = checks.begin(7)
    checks.focus_changed()
    assert checks.finish(running, False) is None and checks.holds_password(7) is None


def test_another_windows_change_says_nothing_of_this_one(checks):
    checks.finish(checks.begin(7), False)
    checks.window_changed(8)
    assert checks.holds_password(7) is False


def test_one_check_of_a_window_runs_at_a_time(checks):
    first = checks.begin(7)
    assert checks.begin(7) is None and checks.begin(8) is not None
    assert checks.finish(first, False) is False and checks.finish(first, True) is None
    assert checks.holds_password(7) is False


def test_nothing_is_kept_of_a_window_that_closed(checks):
    checks.window_changed(7)
    checks.finish(checks.begin(7), False)
    checks.begin(7)
    checks.gone(7)
    assert not checks._generation and not checks._known and not checks._running
