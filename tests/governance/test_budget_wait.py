"""Jobs that wait for money (``governance.budget_wait``): who wakes, when, and in what order."""
from __future__ import annotations

import asyncio

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import budget_wait as bw
from backend.core.spend_window import Opening

HOUR = 3600.0


class Money:
    """An hour's limit, as the ledger answers for it: what is spent frees at ``frees_at``."""

    def __init__(self, limit=1.5, spent=1.5, frees_at=HOUR):
        self.limit, self.spent, self.frees_at, self.asked = limit, spent, frees_at, []
        self.now = 0.0

    async def opening(self, job, usd):
        self.asked.append((job.op_id, round(usd, 6)))
        if usd > self.limit:
            return Opening(None, "hour")
        spent = self.spent if self.now < self.frees_at else 0.0
        return Opening(self.now) if spent + usd <= self.limit else Opening(self.frees_at, "hour")


@pytest.fixture
def money():
    return Money()


@pytest.fixture
def woken():
    return []


@pytest.fixture
def queue(money, woken):
    async def wake(job):
        woken.append(job.op_id)
    return bw.BudgetQueue(money.opening, wake, clock=lambda: money.now, limit=lambda: 6)


def job(name, usd=0.5, asked=False, at=HOUR):
    return bw.Waiting(name, f"ouroboros:{name}", "claude", usd, at, "hour", asked)


async def test_five_jobs_at_the_reset_are_let_go_only_as_far_as_the_money_goes(queue, money, woken):
    for i in range(5):
        assert queue.add(job(f"j{i}"))
    await queue.look()
    assert woken == []
    money.now = HOUR
    await queue.look()
    assert woken == ["j0", "j1", "j2"]                              # $1.50 of $0.50 jobs, not five
    await queue.look()
    assert woken == ["j0", "j1", "j2"] and [w.op_id for w in queue.waiting()] == ["j3", "j4"]


async def test_a_job_let_go_counts_until_its_own_call_is_held(queue, money, woken):
    for i in range(4):
        queue.add(job(f"j{i}"))
    money.now = HOUR
    await queue.look()
    money.spent, money.frees_at = 0.1, 2 * HOUR                     # j0 cost less than was thought
    queue.settled("j0")
    queue.settled("j0")
    await queue.look()
    assert woken == ["j0", "j1", "j2"]                              # 0.1 + j1 + j2 + j3 is over
    queue.settled("j1")
    await queue.look()
    assert woken == ["j0", "j1", "j2", "j3"]


async def test_a_job_held_back_only_by_those_just_let_go_is_never_called_hopeless(queue, money):
    for i in range(5):
        queue.add(job(f"j{i}"))
    money.now = HOUR
    assert await queue.look() == bw.longest_sleep_s()               # a settled call wakes it sooner
    assert [w.resume_at for w in queue.waiting()] == [HOUR, HOUR]


async def test_what_a_person_asked_for_goes_first_and_then_the_longest_waiting(queue, money, woken):
    for one in (job("own1"), job("own2"), job("asked1", asked=True), job("asked2", asked=True)):
        queue.add(one)
    money.now = HOUR
    await queue.look()
    assert woken == ["asked1", "asked2", "own1"]


async def test_a_dear_job_first_in_line_is_not_overtaken_by_cheaper_ones_behind_it(queue, money, woken):
    money.spent = 1.0
    queue.add(job("dear", usd=1.4))
    queue.add(job("cheap", usd=0.1))
    await queue.look()
    assert woken == []
    money.now = HOUR
    await queue.look()
    assert woken == ["dear", "cheap"]


async def test_a_job_that_waiting_can_no_longer_help_does_not_block_the_line(queue, money, woken):
    queue.add(job("dear", usd=1.4))
    queue.add(job("cheap", usd=0.1))
    money.limit, money.now = 1.0, HOUR
    await queue.look()
    assert woken == ["cheap"]
    assert [(w.op_id, w.resume_at, w.reason) for w in queue.waiting()] == [("dear", None, "hour")]


async def test_the_same_job_waits_once_and_the_newest_estimate_stands(queue):
    assert queue.add(job("j", usd=0.5)) and queue.add(job("j", usd=0.7))
    assert [(w.op_id, w.est_usd) for w in queue.waiting()] == [("j", 0.7)]


async def test_a_job_that_comes_back_keeps_its_place(queue, money, woken):
    queue.add(job("first", usd=1.5))
    queue.add(job("second", usd=1.5))
    queue.add(job("first", usd=1.4))
    money.now = HOUR
    await queue.look()
    assert woken == ["first"]


async def test_a_job_let_go_and_refused_again_does_not_stand_in_its_own_way(queue, money, woken):
    queue.add(job("j", usd=1.0))
    money.now = HOUR
    await queue.look()
    queue.add(job("j", usd=1.0))
    await queue.look()
    assert woken == ["j", "j"]


async def test_no_more_wait_than_the_policy_says_but_one_already_waiting_may_change(queue):
    assert all(queue.add(job(f"j{i}")) for i in range(6))
    assert not queue.add(job("one-more"))
    assert queue.add(job("j3", usd=0.9)) and len(queue.waiting()) == 6


async def test_a_dropped_job_never_wakes(queue, money, woken):
    queue.add(job("gone"))
    assert queue.drop("gone") and not queue.drop("gone")
    money.now = HOUR
    await queue.look()
    assert woken == []


async def test_a_job_whose_wake_fails_stays_in_line(money):
    async def broken(_job):
        raise RuntimeError("the pool is closing")
    queue = bw.BudgetQueue(money.opening, broken, clock=lambda: money.now, limit=lambda: 6)
    queue.add(job("j"))
    money.now = HOUR
    for _ in range(2):
        assert await queue.look() == bw.retry_s()
        assert [w.op_id for w in queue.waiting()] == ["j"]
    assert money.asked == [("j", 0.5)] * 2                          # and it holds back no money


async def test_a_ledger_that_cannot_answer_wakes_nobody_and_is_asked_again(money, woken):
    async def broken(_job, _usd):
        raise OSError("locked")

    async def wake(one):
        woken.append(one.op_id)
    queue = bw.BudgetQueue(broken, wake, clock=lambda: money.now, limit=lambda: 6)
    queue.add(job("j", at=HOUR))
    assert await queue.look() == bw.retry_s() and woken == []


async def test_a_look_says_how_long_until_the_next_one_is_worth_it(queue, money):
    assert await queue.look() is None                               # nobody waits: only an arrival matters
    queue.add(job("j"))
    money.now = 600.0
    assert await queue.look() == HOUR - 600.0


# -- the running queue -----------------------------------------------------------------------------------------

class Sleeps:
    """Every wait the queue asks for; the test ends them."""

    def __init__(self):
        self.asked, self.go = [], asyncio.Event()

    async def __call__(self, event, seconds):
        self.asked.append(seconds)
        waits = [asyncio.ensure_future(event.wait()), asyncio.ensure_future(self.go.wait())]
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        for one in waits:
            one.cancel()
        self.go.clear()


async def until(true):
    for _ in range(200):
        if true():
            return
        await asyncio.sleep(0)
    raise AssertionError("never happened")


async def started(queue):
    sleeps = Sleeps()
    task = asyncio.ensure_future(queue.run(wait=sleeps))
    await until(lambda: sleeps.asked)
    return sleeps, task


async def test_the_queue_sleeps_until_the_opening_and_never_longer_than_the_clock_can_be_trusted(queue, money):
    queue.add(job("j"))
    sleeps, task = await started(queue)
    for _ in range(20):
        await asyncio.sleep(0)
    assert sleeps.asked == [min(HOUR, bw.longest_sleep_s())]        # once: it is not looking in circles
    task.cancel()


async def test_a_mac_that_slept_past_the_opening_wakes_the_job_at_the_next_look(queue, money, woken):
    queue.add(job("j"))
    sleeps, task = await started(queue)
    money.now = 9 * HOUR                                            # the wall clock jumped; the timer did not
    sleeps.go.set()
    await until(lambda: woken == ["j"])
    task.cancel()


async def test_a_limit_raised_in_the_policy_wakes_the_jobs_at_once(queue, money, woken):
    queue.add(job("j"))
    _sleeps, task = await started(queue)
    money.limit = 5.0
    queue.changed()
    await until(lambda: woken == ["j"])
    task.cancel()


async def test_a_new_job_and_a_settled_call_each_make_it_look_again(queue, money, woken):
    sleeps, task = await started(queue)
    queue.add(job("j"))
    await until(lambda: len(sleeps.asked) == 2)
    queue.settled("someone")
    await until(lambda: len(sleeps.asked) == 3)
    task.cancel()


# -- the policy ------------------------------------------------------------------------------------------------

def test_the_shipped_rule_holds():
    assert bw.max_waiting() > 0 and 0 < bw.retry_s() <= bw.longest_sleep_s()


@pytest.mark.parametrize("bad", [None, {}, {"max_waiting_jobs": 0}, {"max_waiting_jobs": True}, {"max_waiting_jobs": "x"}])
def test_without_a_rule_nobody_waits(monkeypatch, bad):
    monkeypatch.setattr(policy_file, "section", lambda name: {"wait": bad})
    assert bw.max_waiting() == 0


def test_a_change_of_the_policy_file_is_told_to_who_asked(monkeypatch):
    told = []
    stop = policy_file.on_change(lambda: told.append(1))
    policy_file.on_change(lambda: 1 / 0)                            # one broken listener costs the others nothing
    policy_file.tell_changed()
    stop()
    stop()
    policy_file.tell_changed()
    assert told == [1]
    policy_file.reset_for_tests()


async def test_an_edit_of_the_followed_file_is_told(tmp_path, monkeypatch):
    from backend.core import file_watch
    if not file_watch.available():
        pytest.skip("the file is not followed on this platform")
    path, told = tmp_path / "policy.yaml", asyncio.Event()
    path.write_text("allowance: {per_day_usd: 1}\n")
    policy_file.reset_for_tests()
    monkeypatch.setattr(policy_file, "location", lambda: path)
    task = asyncio.ensure_future(policy_file.follow())
    policy_file.on_change(told.set)
    await asyncio.wait_for(told.wait(), 10)                         # the first read
    told.clear()
    path.write_text("allowance: {per_day_usd: 22}\n")
    await asyncio.wait_for(told.wait(), 10)
    assert policy_file.section("allowance") == {"per_day_usd": 22}
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    policy_file.reset_for_tests()


@pytest.mark.parametrize("turns", [0, 1, 2, 3])
async def test_the_line_stops_even_when_something_settles_at_the_same_moment(queue, turns):
    queue.add(job("j0"))                                             # it waits for a time, not for ever
    serving = asyncio.create_task(queue.run())
    for _ in range(5):
        await asyncio.sleep(0)
    queue.settled("j1")
    for _ in range(turns):                                           # 3.11's wait_for loses the stop in one of these
        await asyncio.sleep(0)
    serving.cancel()
    done, _ = await asyncio.wait({serving}, timeout=2)
    again = serving not in done
    serving.cancel()
    assert not again


async def test_the_wait_ends_by_itself_after_its_seconds_and_leaves_no_timer():
    event = asyncio.Event()
    await asyncio.wait_for(bw._until(event, 0.01), 2)
    event.clear()
    event.set()
    await asyncio.wait_for(bw._until(event, 0.01), 2)
    event.clear()
    await asyncio.sleep(0.03)
    assert not event.is_set()


# -- what changes while the ledger is asked ------------------------------------------------------------------------
def meanwhile(queue, money, do):
    """*do* happens while the ledger is asked about the first in line."""
    real = queue._opening

    async def opening(job, usd):
        queue._opening = real
        do()
        return await real(job, usd)
    queue._opening = opening


@pytest.mark.parametrize("now, usd", [(0.0, 0.5), (HOUR, 0.5), (0.0, 9.0)])       # to wait on, to let go, to pass over
async def test_a_job_cancelled_while_the_ledger_is_asked_is_gone(queue, money, woken, now, usd):
    queue.add(job("j0", usd))
    money.now = now
    meanwhile(queue, money, lambda: queue.drop("j0"))
    await queue.look()
    assert queue.waiting() == [] and woken == [] and queue.expected() == {}


async def test_the_one_behind_a_cancelled_job_has_its_turn_in_the_same_look(queue, money, woken):
    queue.add(job("j0"))
    queue.add(job("j1"))
    money.now = HOUR
    meanwhile(queue, money, lambda: queue.drop("j0"))
    await queue.look()
    assert woken == ["j1"]


async def test_a_yes_given_while_the_ledger_is_asked_is_not_forgotten(queue, money):
    queue.add(job("j0"))
    meanwhile(queue, money, lambda: queue.approve("ouroboros:j0"))
    await queue.look()
    assert [w.approved for w in queue.waiting()] == [True]


async def test_a_job_that_comes_back_after_it_was_let_go_is_let_go_again(queue, money, woken):
    money.now = HOUR
    for _ in range(2):
        queue.add(job("j0"))
        await queue.look()
    assert woken == ["j0", "j0"] and queue.waiting() == [] and queue.came_back("j0") is False


async def test_a_job_that_came_back_and_was_cancelled_leaves_nothing_behind(queue):
    queue.add(job("j0"))
    assert queue.came_back("j0") is True
    queue.drop("j0")
    assert queue.came_back("j0") is False
