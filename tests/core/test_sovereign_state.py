"""The one memory verdict: its contract, its publish, its fail-closed reading, its hysteresis."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path

import pytest  # type: ignore[import-not-found]

from backend.core import sovereign_state as ss

S = ss.Settings(file_name="sovereign_state.json", lease_missed_samples=3, lease_ttl_s=15,
                stale_posture="DEGRADED_STALE", calm_tier="GREEN", min_dwell_s=30, ewma_alpha=0.5,
                attack_mb_s=200, busy_wait_s=0.25, headroom_terms=("free_mb", "inactive_mb"),
                tiers=(ss.Tier("ELEVATED", 3000, 4000), ss.Tier("HIGH", 1500, 2500), ss.Tier("CRITICAL", 750, 1250)))
BOOT = "boot-a"
SEC = 1_000_000_000


def state(**changes) -> ss.SovereignState:
    base = ss.SovereignState(schema_version=1, clock=ss.clock(), generation_seq=7, writer_pid=os.getpid(),
                             writer_boot_session_uuid=BOOT, published_mono_ns=ss.now_ns(),
                             lease_ttl_ns=int(S.lease_ttl_s * SEC), pressure_tier="GREEN",
                             pressure_velocity_mb_s=-1.5, wired_gpu_mb=2048.0, swap_used_mb=0.0,
                             available_headroom_mb=6000.0, reclaim_directives=[{"tier": 2, "action": "stop"}])
    return replace(base, **changes)


# -- the contract ------------------------------------------------------------------------------

def test_the_file_is_the_contract_field_for_field() -> None:
    one = state()
    assert ss.decode(ss.encode(one)) == one
    assert sorted(json.loads(ss.encode(one))) == sorted(asdict(one))


@pytest.mark.parametrize("bend", [
    lambda d: d.pop("generation_seq"),
    lambda d: d.update(extra=1),
    lambda d: d.update(generation_seq="7"),
    lambda d: d.update(writer_pid=True),
    lambda d: d.update(schema_version=2),
    lambda d: d.update(reclaim_directives={}),
])
def test_anything_but_the_contract_is_refused(bend) -> None:
    data = asdict(state())
    bend(data)
    with pytest.raises(ss.ContractError):
        ss.decode(json.dumps(data))


def test_half_a_file_is_refused() -> None:
    text = ss.encode(state())
    with pytest.raises(ss.ContractError):
        ss.decode(text[: len(text) // 2])


# -- publishing ----------------------------------------------------------------------------------

def test_a_published_verdict_is_private_and_leaves_nothing_beside_it(tmp_path: Path) -> None:
    path = tmp_path / "state" / S.file_name
    ss.publish(state(), path)
    if os.name == "posix":                                      # Windows keeps an access list, not a mode
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == [S.file_name]
    assert ss.decode(path.read_text()) == state(published_mono_ns=ss.decode(path.read_text()).published_mono_ns)


def test_a_symlink_at_the_verdict_is_never_written_through(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text("untouched")
    path = tmp_path / S.file_name
    path.symlink_to(elsewhere)
    with pytest.raises(PermissionError):
        ss.publish(state(), path)
    assert elsewhere.read_text() == "untouched"


_WRITER = """
import sys
from dataclasses import replace
from pathlib import Path
from backend.core import sovereign_state as ss
from tests.core.test_sovereign_state import state
path = Path(sys.argv[1])
for n in range(int(sys.argv[2])):
    ss.publish(state(generation_seq=n, reclaim_directives=[{"pad": "x" * (n % 97)}]), path, 5.0)
"""


def test_a_reader_beside_a_writing_process_never_sees_half_a_file(tmp_path: Path) -> None:
    path = tmp_path / S.file_name
    ss.publish(state(generation_seq=-1), path)
    root = Path(__file__).resolve().parents[2]
    writer = subprocess.Popen([sys.executable, "-c", _WRITER, str(path), "300"], cwd=root,
                              env={**os.environ, "PYTHONPATH": str(root)})
    reads, last = 0, -2
    while writer.poll() is None or reads == 0:
        seq = ss.decode(ss.text_at(path, 5.0)).generation_seq              # raises on a torn read
        assert seq >= last
        last, reads = seq, reads + 1
    assert writer.wait() == 0 and reads > 1 and ss.decode(path.read_text()).generation_seq == 299


# -- reading, fail closed ---------------------------------------------------------------------------

def _judge(text, **kw):
    args = {"now": ss.now_ns(), "boot": BOOT, "clock_name": ss.clock(), "stale_posture": S.stale_posture, **kw}
    return ss.judge(text, **args)


def test_a_folder_that_is_not_safe_is_no_verdict_for_a_judge_that_asks(monkeypatch) -> None:
    def refuses(_s):
        raise ss.state_dirs.StateDirError("the runtime folder is not yours")
    monkeypatch.setattr(ss, "_here", {})
    monkeypatch.setattr(ss, "path", refuses)
    assert ss.fresh_tier() == (None, "no memory verdict: the runtime folder is not yours")


def test_a_fresh_verdict_from_this_boot_is_taken() -> None:
    reading = _judge(ss.encode(state(pressure_tier="HIGH")))
    assert reading.state is not None and reading.posture == "HIGH"


@pytest.mark.parametrize("text, kw, why", [
    (None, {}, "no verdict"),
    ("{half", {}, "unreadable"),
    (lambda: ss.encode(state(clock="CLOCK_UPTIME_RAW")), {}, "written on"),
    (lambda: ss.encode(state(writer_boot_session_uuid="boot-before")), {}, "not written in this boot"),
    (lambda: ss.encode(state()), {"boot": ""}, "not written in this boot"),
    (lambda: ss.encode(state(published_mono_ns=ss.now_ns() - 16 * SEC)), {}, "lease expired"),
    (lambda: ss.encode(state(published_mono_ns=ss.now_ns() - SEC)), lambda: {"after_ns": ss.now_ns() - SEC // 2},
     "older than"),
])
def test_a_verdict_that_cannot_be_trusted_is_the_stale_posture_never_the_last_tier(text, kw, why) -> None:
    reading = _judge(text() if callable(text) else text, **(kw() if callable(kw) else kw))
    assert reading.state is None and reading.posture == S.stale_posture and why in reading.why


def test_the_follower_rereads_only_when_the_file_moved(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / S.file_name
    ss.publish(state(generation_seq=1), path)
    follower = ss.Follower(path, boot=BOOT, s=S)
    reads = []
    real = ss.text_at
    monkeypatch.setattr(ss, "text_at", lambda *a: reads.append(a) or real(*a))
    seq = lambda: getattr(follower.poll().state, "generation_seq", None)  # noqa: E731
    assert seq() == 1
    assert seq() == 1 and len(reads) == 1                                     # nothing moved: no read
    ss.publish(state(generation_seq=2), path)                                  # renamed over it
    assert seq() == 2 and len(reads) == 2
    ss.publish(state(generation_seq=9, published_mono_ns=ss.now_ns() - SEC), path)  # published before
    assert follower.poll().posture == S.stale_posture
    ss.publish(state(generation_seq=1), path)              # a writer restarted in this boot: newer by time
    assert seq() == 1
    path.unlink()
    assert follower.poll().posture == S.stale_posture


def test_a_verdict_that_could_not_be_read_is_read_at_the_next_wake(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / S.file_name
    ss.publish(state(generation_seq=3), path)
    follower, real = ss.Follower(path, boot=BOOT, s=S), ss.text_at

    def refused(*_a):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(ss, "text_at", refused)
    assert follower.poll().posture == S.stale_posture
    monkeypatch.setattr(ss, "text_at", real)
    assert follower.poll().state.generation_seq == 3                           # the file has not moved since


def _refusing(times: int, tries: list, exc: OSError):
    def act() -> str:
        tries.append(1)
        if len(tries) <= times:
            raise exc
        return "done"
    return act


def test_a_file_another_process_holds_is_waited_for_then_given_up(monkeypatch) -> None:
    from backend.core.sovereign_observer import verdict
    monkeypatch.setattr(verdict, "_busy", lambda exc: isinstance(exc, PermissionError))
    tries: list = []
    assert verdict.when_free(_refusing(3, tries, PermissionError(13, "in use")), 5.0) == "done" and len(tries) == 4
    tries, started = [], time.monotonic()
    with pytest.raises(PermissionError):
        verdict.when_free(_refusing(10 ** 9, tries, PermissionError(13, "in use")), 0.05)
    assert 0.05 <= time.monotonic() - started < 2 and 1 < len(tries) < 40
    tries = []
    with pytest.raises(FileNotFoundError):                                     # any other error: at once
        verdict.when_free(_refusing(9, tries, FileNotFoundError(2, "gone")), 5.0)
    assert len(tries) == 1


def test_only_windows_refuses_for_an_open_file(monkeypatch) -> None:
    from backend.core.sovereign_observer import verdict
    monkeypatch.setattr(verdict, "sys", type("Windows", (), {"platform": "win32"}))
    assert verdict._busy(PermissionError(13, "in use")) and not verdict._busy(FileNotFoundError(2, "gone"))
    monkeypatch.setattr(verdict, "sys", type("Mac", (), {"platform": "darwin"}))
    assert not verdict._busy(PermissionError(13, "not ours"))


def test_the_publisher_waits_as_long_as_the_policy_says(tmp_path: Path, monkeypatch) -> None:
    from backend.core.sovereign_observer import verdict
    waited: list = []
    monkeypatch.setattr(verdict, "when_free", lambda act, wait_s: waited.append(wait_s) or act())
    path = str(tmp_path / S.file_name)
    ss.Publisher(S, path, BOOT).offer({"free_mb": 6000, "inactive_mb": 0, "swap_used_mb": 0}, 1)
    ss.read(Path(path), boot=BOOT, s=S)
    ss.Follower(Path(path), boot=BOOT, s=S).poll()
    assert waited == [S.busy_wait_s] * 4                                       # last count, rename, two reads


# -- the Schmitt trigger --------------------------------------------------------------------------------

def test_a_fall_below_a_rung_takes_it_at_once_even_several() -> None:
    gate = ss.TierGate(S)
    assert gate.observe(6000, 0) == "GREEN"
    assert gate.observe(1000, 1 * SEC) == "HIGH"
    assert gate.observe(700, 2 * SEC) == "CRITICAL"


def test_release_is_one_rung_and_only_after_the_dwell_above_the_exit_band() -> None:
    gate = ss.TierGate(S)
    gate.observe(700, 0)
    t = 0
    for headroom in (1200, 1240, 1100, 1249):                     # inside CRITICAL's band: held
        t += 10 * SEC
        assert gate.observe(headroom, t) == "CRITICAL"
    t += SEC
    assert gate.observe(1300, t) == "CRITICAL"                   # above the band: the dwell starts
    assert gate.observe(1300, t + 29 * SEC) == "CRITICAL"
    assert gate.observe(1300, t + 30 * SEC) == "HIGH"            # one rung, not straight to GREEN
    assert gate.observe(9000, t + 31 * SEC) == "HIGH"            # the next rung waits its own dwell
    assert gate.observe(9000, t + 61 * SEC) == "ELEVATED"


def test_headroom_hovering_at_a_rungs_entry_never_flaps() -> None:
    gate = ss.TierGate(S)
    seen = {gate.observe(2990 if n % 2 else 3010, n * 10 * SEC) for n in range(40)}
    assert seen == {"GREEN", "ELEVATED"} and gate.tier == "ELEVATED"
    changes = 0
    gate, last = ss.TierGate(S), "GREEN"
    for n in range(40):
        now = gate.observe(2990 if n % 2 else 3010, n * 10 * SEC)
        changes += now != last
        last = now
    assert changes == 1


def test_a_fast_fall_attacks_before_the_rung_is_reached() -> None:
    gate = ss.TierGate(S)
    gate.observe(9000, 0)
    assert gate.observe(8000, 1 * SEC) == "ELEVATED"            # -1000 MB/s, EWMA -500: past 200
    assert gate.velocity_mb_s < -S.attack_mb_s


def test_one_fast_fall_acts_one_rung_early_however_many_readings_it_lasts() -> None:
    """2026-12-31 22:46:37-41, a reading every half second: 1.3 GB went in four seconds and the fall ended
    at 4.8 GB. Each reading took another rung, so it read CRITICAL and O+V was stopped."""
    gate = ss.TierGate(S)
    seen = [gate.observe(mb, n * SEC // 2)
            for n, mb in enumerate((6115, 6115, 5881, 5629, 5409, 5363, 4991, 4928, 4840, 4821))]
    assert gate.velocity_mb_s < 0 and set(seen) == {"GREEN", "ELEVATED"} and seen[-1] == "ELEVATED"


def test_a_fast_fall_acts_one_rung_ahead_of_the_rung_its_reading_is_in() -> None:
    for reading, tier in ((3500, "ELEVATED"), (2900, "HIGH"), (1400, "CRITICAL"), (700, "CRITICAL")):
        gate = ss.TierGate(S)
        gate.observe(9000, 0)
        for n in range(1, 6):                                   # still falling fast, five readings long
            last = gate.observe(reading - n, n)
        assert gate.velocity_mb_s < -S.attack_mb_s and last == tier, reading


def test_the_first_reading_of_a_fall_takes_one_rung_or_the_readings_own() -> None:
    gate = ss.TierGate(S)
    gate.observe(9000, 0)
    assert gate.observe(2900, 1) == "ELEVATED"


def test_the_bands_and_the_attack_rate_are_exclusive() -> None:
    gate = ss.TierGate(S)
    assert gate.observe(S.tiers[0].enter_below_mb, 0) == "GREEN"            # at the entry: not below it
    gate.observe(S.tiers[0].enter_below_mb - 1, 10 * SEC)
    for n in range(2, 20):                                                   # at the exit band: not above it
        assert gate.observe(S.tiers[0].exit_above_mb, n * 10 * SEC) == "ELEVATED"
    gate = ss.TierGate(S)
    gate.observe(9000, 0)
    assert gate.observe(9000 - S.attack_mb_s / S.ewma_alpha, SEC) == "GREEN"
    assert gate.velocity_mb_s == -S.attack_mb_s                              # at the rate: not faster


def test_the_dwell_does_not_run_while_headroom_is_still_falling_fast() -> None:
    gate = ss.TierGate(S)
    for n in range(6):                                          # 300 MB/s for 50 s, all of it above the exit band
        assert gate.observe(30000 - 3000 * n, n * 10 * SEC) == ("ELEVATED" if n > 1 else "GREEN"), n
    assert gate.observe(15000, 51 * SEC) == "ELEVATED"          # level from here: the dwell starts now
    for n in range(5):
        gate.observe(15000, (52 + n) * SEC)
    assert gate.observe(15000, 80 * SEC) == "ELEVATED"
    assert gate.observe(15000, 120 * SEC) == "GREEN"


def test_a_slow_fall_does_not_attack() -> None:
    gate = ss.TierGate(S)
    for n in range(20):
        assert gate.observe(9000 - 50 * n, n * SEC) == "GREEN"


# -- the policy -------------------------------------------------------------------------------------------

def test_the_policy_gives_valid_settings() -> None:
    real = ss.settings()
    assert real.tiers and real.stale_posture and real.headroom_terms
    assert real.lease_ttl_s > 0


def _section(**changes):
    base = {"file_name": "f.json", "lease_missed_samples": 3, "stale_posture": "STALE", "calm_tier": "GREEN",
            "headroom_terms": {"darwin": ["free_mb"], "linux": ["available_mb"], "win32": ["available_mb"]},
            "min_dwell_s": 30, "ewma_alpha": 0.3, "attack_mb_s": 200, "busy_wait_ms": 250,
            "tiers": [{"name": "A", "enter_below_mb": 3000, "exit_above_mb": 4000},
                      {"name": "B", "enter_below_mb": 1500, "exit_above_mb": 2500}]}
    base.update(changes)
    return base


@pytest.mark.parametrize("changes, key", [
    ({"lease_missed_samples": 0}, "lease_missed_samples"),
    ({"lease_missed_samples": 1.5}, "lease_missed_samples"),
    ({"headroom_terms": ["free_mb"]}, "headroom_terms is not a mapping"),
    ({"headroom_terms": {"darwin": [], "linux": ["available_mb"], "win32": ["a"]}}, "headroom_terms.darwin"),
    ({"headroom_terms": {"linux": ["available_mb"], "win32": ["a"]}}, "headroom_terms.darwin"),
    ({"ewma_alpha": 1.5}, "ewma_alpha"),
    ({"busy_wait_ms": 0}, "busy_wait_ms"),
    ({"stale_posture": ""}, "stale_posture"),
    ({"tiers": []}, "tiers"),
    ({"tiers": [{"name": "A", "enter_below_mb": 3000, "exit_above_mb": 2000}]}, "exits at or below"),
    ({"tiers": [{"name": "B", "enter_below_mb": 1500, "exit_above_mb": 2500},
                {"name": "A", "enter_below_mb": 3000, "exit_above_mb": 4000}]}, "mildest first"),
])
def test_a_policy_that_is_wrong_is_named(changes, key) -> None:
    with pytest.raises(ValueError, match=key):
        ss.parse(_section(**changes), 5.0, "darwin")


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_every_os_reads_headroom_from_its_own_fields(platform) -> None:
    from backend.core import policy_file
    section = policy_file.section("memory_sovereign")["state"]
    terms = ss.parse(section, 5.0, platform).headroom_terms
    assert terms == tuple(section["headroom_terms"][platform]) and terms


def test_a_backend_that_cannot_measure_gpu_memory_writes_null(tmp_path: Path) -> None:
    path = str(tmp_path / S.file_name)
    written = ss.Publisher(S, path, BOOT).offer({k: v for k, v in MEMORY.items() if k != "gpu_in_use_mb"}, 0)
    assert written.wired_gpu_mb is None and ss.decode(Path(path).read_text()) == written
    assert '"wired_gpu_mb":null' in Path(path).read_text()


@pytest.mark.parametrize("field", ["swap_used_mb", "available_headroom_mb", "pressure_tier", "generation_seq"])
def test_only_a_reading_an_os_may_lack_can_be_null(field) -> None:
    """GPU memory may be null (an OS that cannot measure it); a null anywhere else is not the contract."""
    import json
    data = json.loads(ss.encode(state()))
    data[field] = None
    with pytest.raises(ss.ContractError, match=field):
        ss.decode(json.dumps(data))


def test_the_clock_counts_through_sleep_by_name() -> None:
    name = ss.clock()
    if sys.platform == "win32":
        assert name == "QueryInterruptTime" and 0 < ss.now_ns() <= ss.now_ns()
        return
    assert name in ("CLOCK_BOOTTIME", "CLOCK_MONOTONIC") and hasattr(time, name)
    assert abs(ss.now_ns() - time.clock_gettime_ns(getattr(time, name))) < SEC


# -- watching, without polling ------------------------------------------------------------------------------

def _run(coro):
    import asyncio
    return asyncio.run(asyncio.wait_for(coro, 10))


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no file watch here: the lease is the longest wait")
def test_watch_wakes_when_the_verdict_is_renamed_over(tmp_path: Path) -> None:
    path = tmp_path / S.file_name
    ss.publish(state(generation_seq=1), path)

    async def go():
        import asyncio
        seen = []
        async for reading in ss.watch(path, boot=BOOT, s=S):
            seen.append(reading.state.generation_seq if reading.state else None)
            if len(seen) == 1:
                asyncio.get_running_loop().call_later(0.2, ss.publish, state(generation_seq=2), path)
            if seen[-1] == 2:
                return seen

    started = time.monotonic()
    assert _run(go()) == [1, 2]
    assert time.monotonic() - started < S.lease_ttl_s              # woken by the kernel, not the lease


def test_watch_turns_stale_when_the_lease_runs_out_with_no_file_event(tmp_path: Path) -> None:
    short = replace(S, lease_ttl_s=0.3)
    path = tmp_path / S.file_name
    ss.publish(state(lease_ttl_ns=int(0.3 * SEC)), path)

    async def go():
        postures = []
        async for reading in ss.watch(path, boot=BOOT, s=short):
            postures.append(reading.posture)
            if reading.posture == short.stale_posture:
                return postures

    assert _run(go()) == ["GREEN", short.stale_posture]


def test_without_a_kernel_watch_a_new_verdict_is_seen_by_the_lease(tmp_path: Path, monkeypatch) -> None:
    from backend.core import file_watch
    monkeypatch.setattr(file_watch, "available", lambda: False)
    monkeypatch.setattr(file_watch, "_kind", lambda: None)
    short, path = replace(S, lease_ttl_s=0.5), tmp_path / S.file_name
    ss.publish(state(generation_seq=1, lease_ttl_ns=int(0.5 * SEC)), path)

    async def go():
        import asyncio
        async for reading in ss.watch(path, boot=BOOT, s=short):
            if reading.state and reading.state.generation_seq == 2:
                return True
            if reading.state:
                asyncio.get_running_loop().call_later(0.1, ss.publish, state(generation_seq=2), path)

    assert _run(go())


def test_watch_still_reads_when_the_kernel_watch_fails(tmp_path: Path, monkeypatch) -> None:
    from backend.core import file_watch

    async def broken(paths):
        raise OSError("no watch")
        yield  # pragma: no cover

    monkeypatch.setattr(file_watch, "follow", broken)
    path = tmp_path / S.file_name
    ss.publish(state(generation_seq=4), path)

    async def go():
        async for reading in ss.watch(path, boot=BOOT, s=S):
            return reading.state.generation_seq if reading.state else None

    assert _run(go()) == 4


def test_the_shared_fixture_is_this_schema_exactly() -> None:
    """The Swift twin (JARVISKit SovereignState) reads this same file."""
    text = (Path(__file__).resolve().parents[1] / "fixtures" / "sovereign_state" / "v1.json").read_text()
    assert ss.encode(ss.decode(text)) == text.strip()


def test_the_lease_is_missed_samples_of_the_observers_longest_interval() -> None:
    assert ss.parse(_section(lease_missed_samples=4), 2.5).lease_ttl_s == 10.0


def test_the_wait_for_an_open_file_is_the_policys_in_seconds() -> None:
    assert ss.parse(_section(busy_wait_ms=250), 2.5).busy_wait_s == 0.25


# -- the writer --------------------------------------------------------------------------------------------

MEMORY = {"free_mb": 2000.0, "inactive_mb": 3000.0, "swap_used_mb": 12.5, "gpu_in_use_mb": 300.0}


def test_the_publisher_writes_the_verdict_for_a_reading(tmp_path: Path) -> None:
    path = str(tmp_path / S.file_name)
    written = ss.Publisher(S, path, BOOT).offer(MEMORY, 0)
    assert written == ss.decode(Path(path).read_text())
    assert (written.available_headroom_mb, written.pressure_tier, written.generation_seq) == (5000.0, "GREEN", 1)
    assert (written.wired_gpu_mb, written.swap_used_mb, written.writer_pid) == (300.0, 12.5, os.getpid())
    assert written.lease_ttl_ns == 15 * SEC and written.writer_boot_session_uuid == BOOT


def test_velocity_is_positive_while_headroom_is_taken(tmp_path: Path) -> None:
    publisher = ss.Publisher(S, str(tmp_path / S.file_name), BOOT)
    publisher.offer(MEMORY, 0)
    taken = publisher.offer({**MEMORY, "free_mb": 1900.0}, SEC)
    assert taken.pressure_velocity_mb_s == 50.0               # 100 MB/s taken, EWMA alpha 0.5


def test_a_restarted_writer_carries_on_counting_in_the_same_boot_only(tmp_path: Path) -> None:
    path = str(tmp_path / S.file_name)
    first = ss.Publisher(S, path, BOOT)
    first.offer(MEMORY, 0)
    first.offer(MEMORY, SEC)
    assert ss.Publisher(S, path, BOOT).offer(MEMORY, 0).generation_seq == 3
    assert ss.Publisher(S, path, "boot-b").offer(MEMORY, 0).generation_seq == 1


def test_a_writer_without_a_boot_id_writes_nothing(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="boot"):
        ss.Publisher(S, str(tmp_path / S.file_name), "")
    assert not list(tmp_path.iterdir())


def test_a_reading_without_a_headroom_term_publishes_nothing(tmp_path: Path) -> None:
    path = tmp_path / S.file_name
    with pytest.raises(KeyError):
        ss.Publisher(S, str(path), BOOT).offer({k: v for k, v in MEMORY.items() if k != "inactive_mb"}, 0)
    assert not path.exists()


# -- what judges share ------------------------------------------------------------------------------------

def test_rung_counts_from_the_calm_tier_and_refuses_an_unknown_name() -> None:
    assert [ss.rung(S, name) for name in ("GREEN", "ELEVATED", "HIGH", "CRITICAL")] == [0, 1, 2, 3]
    with pytest.raises(ValueError, match="not a tier"):
        ss.rung(S, "ORANGE")


def test_the_deficit_is_what_leaves_the_tier_by_its_exit_band() -> None:
    assert ss.deficit_mb(S, state(pressure_tier="HIGH", available_headroom_mb=1000.0)) == 1500.0
    assert ss.deficit_mb(S, state(pressure_tier="HIGH", available_headroom_mb=2600.0)) == 0.0
    assert ss.deficit_mb(S, state(pressure_tier="GREEN", available_headroom_mb=10.0)) == 0.0


def test_each_judge_names_its_tier_in_the_policy() -> None:
    real = ss.settings()
    assert ss.act_at(real, "model_lifecycle", "free_at_tier") >= 1
    with pytest.raises(ValueError, match="no_such_judge"):
        ss.act_at(real, "no_such_judge", "free_at_tier")


def test_a_sleep_ends_at_the_first_of_its_ends():
    async def main():
        began = time.monotonic()
        await ss._sleep(asyncio.Event(), 0.05, 30.0)
        await ss._sleep(asyncio.Event(), None, 0.05)
        assert 0.09 <= time.monotonic() - began < 5
        woken = asyncio.Event()
        asyncio.get_running_loop().call_later(0.05, woken.set)
        await asyncio.wait_for(ss._sleep(woken, None, None), 5)                # no end of its own
    asyncio.run(main())
