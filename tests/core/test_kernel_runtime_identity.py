"""The kernel's record of the code it runs, the drift it says, and the CLIs'
check against it (kernel_runtime_identity, git_head, code_drift)."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Dict, Iterator, List

import pytest

from backend.core import code_drift, git_head, kernel_checkout, kernel_runtime_identity as kri
from backend.core import process_identity


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.com")
    git(r, "config", "user.name", "T")
    git(r, "config", "commit.gpgsign", "false")
    for name in ("a", "b"):
        (r / name).write_text(name)
        git(r, "add", name)
        git(r, "commit", "-q", "-m", name)
    git(r, "branch", "side", "HEAD~1")
    return r


@pytest.fixture
def kernel() -> Iterator[subprocess.Popen]:
    proc = subprocess.Popen(["sleep", "300"])
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait()


@pytest.fixture
def no_spawn(monkeypatch):
    """Fail any process spawn: git_head and the drift look must read files."""
    def refuse(*_a, **_k):
        raise AssertionError("a process was spawned")
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(os, "posix_spawn", refuse, raising=False)


def identity_for(repo: Path, pid: int, **over) -> kri.Identity:
    at = git_head.head(git_head.git_dir_of(repo))
    base = dict(run="r", pid=pid, started=process_identity.process_started_at(pid) or 0.0,
                boot=kri._boot_time() or 0.0, exe="", checkout_root=os.path.realpath(repo),
                git_dir=str(git_head.git_dir_of(repo)), boot_sha=at.sha, boot_branch_ref=at.ref,
                boot_dirty=False, preparation_hash="p1", written_at=0.0)
    base.update(over)
    return kri.Identity(**base)


# -- git_head: read from files, never a process --------------------------------------------------------

def test_head_reads_a_loose_branch_without_a_process(repo, no_spawn):
    head = git_head.head(repo / ".git")
    assert head.ref == "refs/heads/main"
    assert head.sha and len(head.sha) == 40


def test_head_reads_packed_refs_after_gc(repo):
    expected = git(repo, "rev-parse", "HEAD")
    git(repo, "pack-refs", "--all")
    assert not (repo / ".git" / "refs" / "heads" / "main").exists()
    assert git_head.head(repo / ".git") == git_head.Head(expected, "refs/heads/main")
    assert git_head.read_ref(repo / ".git", "refs/heads/side") == git(repo, "rev-parse", "side")


def test_head_detached_and_unborn(repo, tmp_path):
    git(repo, "switch", "-q", "--detach", "side")
    assert git_head.head(repo / ".git") == git_head.Head(git(repo, "rev-parse", "side"), None)
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q", "-b", "trunk")
    assert git_head.head(empty / ".git") == git_head.Head(None, "refs/heads/trunk")


def test_a_linked_worktree_reads_branches_from_the_common_dir(repo, tmp_path):
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(wt), "side")
    gd = git_head.git_dir_of(wt)
    assert gd == Path(os.path.realpath(repo / ".git" / "worktrees" / "wt"))
    assert git_head.common_dir(gd) == Path(os.path.realpath(repo / ".git"))
    assert git_head.head(gd) == git_head.Head(git(repo, "rev-parse", "side"), "refs/heads/side")
    assert gd / "HEAD" in git_head.ref_files(gd)
    assert Path(os.path.realpath(repo / ".git")) / "refs/heads/side" in git_head.ref_files(gd)


def test_reftable_is_refused_not_guessed(repo):
    with (repo / ".git" / "config").open("a") as out:
        out.write("[extensions]\n\trefStorage = reftable\n")
    with pytest.raises(git_head.GitHeadError, match="reftable"):
        git_head.head(repo / ".git")


def test_head_errors_are_git_head_errors(tmp_path, repo):
    with pytest.raises(git_head.GitHeadError):
        git_head.git_dir_of(tmp_path / "nowhere")
    (repo / ".git" / "HEAD").write_text("garbage\n")
    with pytest.raises(git_head.GitHeadError):
        git_head.head(repo / ".git")
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/loop\n")
    (repo / ".git" / "refs" / "heads" / "loop").write_text("ref: refs/heads/loop\n")
    with pytest.raises(git_head.GitHeadError, match="symbolic"):
        git_head.head(repo / ".git")


def test_head_said():
    assert git_head.Head("a" * 40, "refs/heads/main").said() == "aaaaaaaaaa (main)"
    assert git_head.Head("b" * 40, None).said() == "bbbbbbbbbb (detached)"
    assert git_head.Head(None, "refs/heads/x").said() == "no commit (x)"


# -- the record ---------------------------------------------------------------------------------------

def test_observe_records_this_kernel_and_its_code(repo):
    me = kri.observe(repo)
    assert me.pid == os.getpid()
    assert me.started == process_identity.process_started_at(os.getpid())
    assert me.checkout_root == os.path.realpath(repo)
    assert me.boot_sha == git(repo, "rev-parse", "HEAD") and me.boot_branch_ref == "refs/heads/main"
    assert me.boot_dirty is False
    (repo / "a").write_text("edited")
    assert kri.observe(repo).boot_dirty is True
    from backend.core.run_id import RUN
    assert me.run == RUN


def test_the_record_is_private_and_round_trips(repo, tmp_path):
    where = tmp_path / "rt" / kri.NAME
    me = kri.observe(repo)
    kri.write(me, where)
    assert stat.S_IMODE(where.stat().st_mode) == 0o600
    assert kri.read(where) == me
    assert kri.read_live(where) == me
    assert not list(where.parent.glob(kri.NAME + ".*"))      # no temporary left


@pytest.mark.parametrize("raw", ["{not json", json.dumps({"v": 99}), json.dumps({"v": 1, "pid": 1})])
def test_a_record_that_cannot_be_understood_is_unknown(tmp_path, raw):
    where = tmp_path / kri.NAME
    where.write_text(raw)
    with pytest.raises(kri.IdentityUnknown):
        kri.read(where)


def test_no_record_is_no_kernel(tmp_path):
    assert kri.read(tmp_path / kri.NAME) is None
    assert kri.read_live(tmp_path / kri.NAME) is None


def test_liveness_is_pid_and_start_and_boot(repo, kernel, monkeypatch):
    live = identity_for(repo, kernel.pid)
    assert kri.is_live(live)
    assert not kri.is_live(identity_for(repo, kernel.pid, started=live.started - 60))
    assert not kri.is_live(identity_for(repo, kernel.pid, boot=live.boot - 86400))
    assert kri.is_live(identity_for(repo, kernel.pid, boot=0.0))       # no boot time recorded: start time decides
    monkeypatch.setattr(process_identity, "is_same_process", lambda pid, started: None)
    with pytest.raises(kri.IdentityUnknown):
        kri.is_live(live)


def test_a_dead_kernel_is_not_live(repo, tmp_path):
    gone = subprocess.Popen(["true"])
    gone.wait()
    where = tmp_path / kri.NAME
    kri.write(identity_for(repo, gone.pid, started=1.0), where)
    assert kri.read_live(where) is None


def test_boot_records_and_starts_the_monitor(repo, tmp_path, monkeypatch):
    where = tmp_path / kri.NAME
    monkeypatch.setattr(kri, "path", lambda: where)
    started: List[kri.Identity] = []
    monkeypatch.setattr(code_drift, "start", started.append)
    identity = asyncio.run(kri.boot(repo))
    assert identity is not None and kri.read(where) == identity and started == [identity]


def test_boot_never_blocks_the_kernel(tmp_path, monkeypatch):
    monkeypatch.setattr(kri, "path", lambda: tmp_path / kri.NAME)
    assert asyncio.run(kri.boot(tmp_path / "not_a_checkout")) is None
    assert not (tmp_path / kri.NAME).exists()


def test_the_supervisor_records_its_identity_once_it_is_the_kernel():
    source = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text()
    acquired = source.index('Startup lock acquired (method:')
    recorded = source.index("await _runtime_identity.boot(Path(__file__).resolve().parent, self.logger)")
    heartbeat = source.index("SupervisorHeartbeat.start()", acquired)
    assert acquired < recorded < heartbeat


# -- kernel_checkout answers from the record -------------------------------------------------------------

def test_kernel_checkout_answers_from_the_live_record(repo, kernel, tmp_path, monkeypatch):
    where = tmp_path / kri.NAME
    monkeypatch.setattr(kri, "path", lambda: where)
    monkeypatch.setattr(kernel_checkout, "_running_supervisor",
                        lambda: pytest.fail("the record answers; the supervisor's state is not asked"))
    kri.write(identity_for(repo, kernel.pid), where)
    assert kernel_checkout.running_from(repo) == kernel_checkout.Holder(kernel.pid, Path(os.path.realpath(repo)))
    assert kernel_checkout.running_from(tmp_path) is None


def test_kernel_checkout_holds_on_an_unreadable_record(tmp_path, monkeypatch):
    where = tmp_path / kri.NAME
    where.write_text("{not json")
    monkeypatch.setattr(kri, "path", lambda: where)
    with pytest.raises(kri.IdentityUnknown):
        kernel_checkout.running_from(tmp_path)


def test_kernel_checkout_without_a_record_asks_the_supervisor(tmp_path, monkeypatch):
    monkeypatch.setattr(kri, "path", lambda: tmp_path / kri.NAME)
    state = {"pid": 7, "command_line": f"python {tmp_path}/unified_supervisor.py", "working_dir": "/"}
    monkeypatch.setattr(kernel_checkout, "_running_supervisor", lambda: state)
    assert kernel_checkout.running_from(tmp_path) == kernel_checkout.Holder(7, Path(os.path.realpath(tmp_path)))


# -- the CLI parity check -----------------------------------------------------------------------------------

@pytest.fixture
def live_kernel(repo, kernel, tmp_path) -> Dict[str, object]:
    where = tmp_path / kri.NAME
    kri.write(identity_for(repo, kernel.pid), where)
    return {"target": where, "repo": repo}


def parity(live_kernel, mode, *, root=None, prep="p1", **kw):
    return kri.check_kernel_code_parity(mode, target=live_kernel["target"], code_root=root or live_kernel["repo"],
                                        preparation_hash=lambda: prep, **kw)


def test_parity_same_code_says_nothing(live_kernel):
    assert parity(live_kernel, kri.WRITE) == kri.Parity(True, "")
    assert parity(live_kernel, kri.READ, prep=None) == kri.Parity(True, "")


def test_parity_no_kernel_is_ok(tmp_path, repo):
    assert kri.check_kernel_code_parity(kri.WRITE, target=tmp_path / "none", code_root=repo) == kri.Parity(True, "")


def test_parity_a_moved_checkout_warns_a_reader_and_refuses_a_writer(live_kernel):
    repo = live_kernel["repo"]
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    read = parity(live_kernel, kri.READ)
    assert read.ok and "not the running kernel's" in read.said and "Restart JARVIS" in read.said
    write = parity(live_kernel, kri.WRITE)
    assert not write.ok and "Nothing was changed" in write.said and "--allow-skew" in write.said
    forced = parity(live_kernel, kri.WRITE, allow_skew=True)
    assert forced.ok and "Going on anyway" in forced.said


def test_parity_another_voice_preparation_refuses_a_writer(live_kernel):
    write = parity(live_kernel, kri.WRITE, prep="p2")
    assert not write.ok and "prepares voices as p1, this tool as p2" in write.said


def test_parity_unknown_kernel_refuses_a_writer_only(tmp_path, repo):
    where = tmp_path / kri.NAME
    where.write_text("{not json")
    read = kri.check_kernel_code_parity(kri.READ, target=where, code_root=repo)
    write = kri.check_kernel_code_parity(kri.WRITE, target=where, code_root=repo)
    assert read.ok and "Cannot tell" in read.said
    assert not write.ok and "--allow-skew" in write.said
    assert kri.check_kernel_code_parity(kri.WRITE, target=where, code_root=repo, allow_skew=True).ok


def test_parity_an_unreadable_tool_checkout_is_a_difference(live_kernel, tmp_path):
    write = parity(live_kernel, kri.WRITE, root=tmp_path / "nowhere")
    assert not write.ok and "this tool's commit cannot be read" in write.said


def test_parity_mode_is_closed():
    with pytest.raises(ValueError):
        kri.check_kernel_code_parity("delete")


# -- the drift monitor ---------------------------------------------------------------------------------------

def monitor_for(repo: Path, tmp_path: Path, pid: int = None) -> code_drift.Monitor:
    return code_drift.Monitor(identity_for(repo, pid or os.getpid()), record=tmp_path / code_drift.NAME)


def test_drift_a_moved_head_is_said_once_then_its_return(repo, tmp_path, caplog):
    m = monitor_for(repo, tmp_path)
    assert m.settle(m.look([])) is None                       # the kernel's own code: nothing
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    said = m.settle(m.look([]))
    assert said and "the checkout is now" in said and "nothing is restarted" in said
    rec = json.loads((tmp_path / code_drift.NAME).read_text())
    assert rec["boot_sha"] == m.identity.boot_sha and rec["head_sha"] == git(repo, "rev-parse", "HEAD")
    assert stat.S_IMODE((tmp_path / code_drift.NAME).stat().st_mode) == 0o600
    assert m.settle(m.look([])) is None                       # the same state: not said again
    git(repo, "reset", "-q", "--hard", m.identity.boot_sha)
    assert m.settle(m.look([])) == "the checkout is back at the code this kernel runs"
    assert not (tmp_path / code_drift.NAME).exists()


def test_drift_a_branch_switch_at_the_same_commit_is_said(repo, tmp_path):
    m = monitor_for(repo, tmp_path)
    git(repo, "switch", "-q", "-c", "twin")
    said = m.settle(m.look([]))
    assert said and "(twin)" in said


def test_drift_a_loaded_module_changed_on_disk(repo, tmp_path, no_spawn):
    module = repo / "mod.py"
    module.write_text("x = 1\n")
    m = monitor_for(repo, tmp_path)
    outside = tmp_path / "elsewhere.py"
    outside.write_text("y = 1\n")
    files = [str(module), str(outside)]
    assert m.settle(m.look(files)) is None                    # first seen: as loaded
    st = module.stat()
    os.utime(module, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    outside.write_text("y = 2\n")                             # not the checkout's: never named
    said = m.settle(m.look(files))
    assert said and "1 loaded module(s) changed on disk since loaded: mod.py" in said
    module.unlink()                                           # gone is changed too
    assert m.look(files).changed == ("mod.py",)


def test_drift_a_save_by_rename_is_seen(repo, tmp_path):
    module = repo / "mod.py"
    module.write_text("x = 1\n")
    m = monitor_for(repo, tmp_path)
    m.look([str(module)])
    replacement = repo / "mod.py.tmp"
    replacement.write_text("x = 1\n")
    st = module.stat()
    os.replace(replacement, module)
    os.utime(module, ns=(st.st_atime_ns, st.st_mtime_ns))     # same mtime: the inode tells
    assert m.look([str(module)]).changed == ("mod.py",)


def test_drift_an_unreadable_head_is_said(repo, tmp_path):
    m = monitor_for(repo, tmp_path)
    (repo / ".git" / "HEAD").write_text("garbage")
    said = m.settle(m.look([]))
    assert said and "cannot be read" in said


def test_module_files_copies_sys_modules_names():
    class M:
        __file__ = "/x/y.py"

    class N:
        __file__ = None
    assert code_drift.module_files([M(), N(), object()]) == ["/x/y.py"]
    assert any(f.endswith("code_drift.py") for f in code_drift.module_files())


def test_backstop_policy_env_and_bounds(monkeypatch):
    from backend.core import policy_file
    monkeypatch.delenv("JARVIS_LIVE_CHECKOUT_DRIFT_BACKSTOP_S", raising=False)
    monkeypatch.setattr(policy_file, "section", lambda name: {"drift_backstop_s": 45} if name == "live_checkout" else {})
    assert code_drift.backstop_s() == 45
    monkeypatch.setenv("JARVIS_LIVE_CHECKOUT_DRIFT_BACKSTOP_S", "1")
    assert code_drift.backstop_s() == 5
    monkeypatch.setenv("JARVIS_LIVE_CHECKOUT_DRIFT_BACKSTOP_S", "99999")
    assert code_drift.backstop_s() == 3600
    monkeypatch.setenv("JARVIS_LIVE_CHECKOUT_DRIFT_BACKSTOP_S", "soon")
    assert code_drift.backstop_s() == 45
    monkeypatch.setattr(policy_file, "section", lambda name: {"watch_loaded_modules": False})
    assert code_drift.watches_modules() is False


def test_the_shipped_policy_declares_live_checkout():
    import yaml
    policy = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    section = yaml.safe_load(policy.read_text())["live_checkout"]
    assert section == {"drift_backstop_s": 30, "watch_loaded_modules": True}


def test_the_running_monitor_wakes_on_a_git_change(repo, tmp_path, monkeypatch):
    """kqueue wakes the monitor: with an hour's backstop, a reset is said at once."""
    monkeypatch.setenv("JARVIS_LIVE_CHECKOUT_DRIFT_BACKSTOP_S", "3600")
    m = monitor_for(repo, tmp_path)

    async def scenario() -> str:
        said = asyncio.Event()
        settle = m.settle
        loop = asyncio.get_running_loop()

        def noting(drift):                                    # runs off the loop
            out = settle(drift)
            if out and "the checkout is now" in out:
                loop.call_soon_threadsafe(said.set)
            return out
        m.settle = noting
        task = asyncio.get_running_loop().create_task(m.run(modules=lambda: []))
        await asyncio.sleep(0.3)
        await asyncio.get_running_loop().run_in_executor(None, git, repo, "reset", "-q", "--hard", "HEAD~1")
        try:
            await asyncio.wait_for(said.wait(), timeout=10)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return json.loads((tmp_path / code_drift.NAME).read_text())["head_sha"]
    assert asyncio.run(scenario()) == git(repo, "rev-parse", "HEAD")


def test_start_replaces_an_earlier_monitor(repo, tmp_path, monkeypatch):
    async def scenario():
        async def forever(self, **_):
            await asyncio.sleep(3600)
        monkeypatch.setattr(code_drift.Monitor, "run", forever)
        first = code_drift.start(identity_for(repo, os.getpid()))
        second = code_drift.start(identity_for(repo, os.getpid()))
        await asyncio.sleep(0)
        assert first.cancelled() or first.cancelling()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)
    asyncio.run(scenario())


# -- a git hook's interpreter may have no psutil ------------------------------------------------------------

@pytest.mark.skipif(not hasattr(process_identity, "_libc"), reason="the kernel's own reader is macOS's")
def test_the_start_time_is_read_without_psutil(kernel, monkeypatch):
    import sys
    import psutil
    expected = psutil.Process(kernel.pid).create_time()
    assert process_identity._native_started_at(kernel.pid) == pytest.approx(expected, abs=1e-6)
    gone = subprocess.Popen(["true"])
    gone.wait()
    assert process_identity._native_started_at(gone.pid) is None
    boot = psutil.boot_time()
    monkeypatch.setitem(sys.modules, "psutil", None)          # import psutil -> ImportError
    assert process_identity.process_started_at(kernel.pid) == pytest.approx(expected, abs=1e-6)
    assert process_identity.machine_boot_time() == pytest.approx(boot, abs=1.0)
    assert process_identity.is_same_process(kernel.pid, expected) is True


# -- enroll_voiceprint asks before it changes anything ---------------------------------------------------------

@pytest.mark.parametrize("argv, writes", [
    (["status"], False), (["history"], False), (["anchor"], False), (["anchor", "show"], False),
    (["adversarial", "status"], False), (["anchor", "adopt"], True), (["adversarial", "ingest", "d"], True),
    (["adversarial", "capture", "--kind", "genuine"], True), (["recalibrate"], True), (["impostors"], True),
    (["rollback"], True), (["enroll"], True)])
def test_enroll_voiceprint_knows_which_commands_change_state(argv, writes, monkeypatch):
    import argparse
    from backend.voice_unlock import enroll_voiceprint as ev
    seen = {}

    def capture(args: argparse.Namespace) -> int:
        seen["writes"] = ev._changes_state(args)
        return 0

    def parity(mode, allow_skew=False):
        seen["mode"] = mode
        return kri.Parity(True, "")
    monkeypatch.setattr(ev, "check_kernel_code_parity", parity)
    for name in ("cmd_status", "cmd_history", "cmd_anchor", "cmd_adversarial", "cmd_recalibrate",
                 "cmd_impostors", "cmd_rollback", "cmd_enroll"):
        monkeypatch.setattr(ev, name, capture)
    assert ev.main(argv) == 0
    assert seen["writes"] is writes and seen["mode"] == (kri.WRITE if writes else kri.READ)


def test_enroll_voiceprint_refuses_to_write_with_another_kernel_code(monkeypatch, capsys):
    from backend.voice_unlock import enroll_voiceprint as ev
    calls = []
    monkeypatch.setattr(ev, "cmd_recalibrate", lambda args: calls.append(args) or 0)
    monkeypatch.setattr(ev, "cmd_status", lambda args: calls.append(args) or 0)

    def skewed(mode, allow_skew=False):
        if mode == kri.WRITE and not allow_skew:
            return kri.Parity(False, "SKEW refused")
        return kri.Parity(True, "SKEW said")
    monkeypatch.setattr(ev, "check_kernel_code_parity", skewed)
    assert ev.main(["recalibrate"]) == 4 and calls == []
    assert "SKEW refused" in capsys.readouterr().err
    assert ev.main(["recalibrate", "--allow-skew"]) == 0 and len(calls) == 1
    assert ev.main(["status"]) == 0 and len(calls) == 2
    assert "SKEW said" in capsys.readouterr().err


# -- edges the mutants found -------------------------------------------------------------------------------

def test_pseudo_refs_are_read_from_the_worktrees_own_git_dir(repo, tmp_path):
    """ORIG_HEAD and its kind live in each worktree's git dir, not the common one."""
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(wt), "side")
    git(wt, "reset", "-q", "--hard", git(repo, "rev-parse", "main"))
    gd = git_head.git_dir_of(wt)
    assert git_head.read_ref(gd, "ORIG_HEAD") == git(wt, "rev-parse", "ORIG_HEAD")
    assert git_head.read_ref(gd, "ORIG_HEAD") != git_head.read_ref(repo / ".git", "ORIG_HEAD")


def test_a_packed_line_without_a_commit_name_is_not_a_commit(repo):
    git(repo, "pack-refs", "--all")
    packed = repo / ".git" / "packed-refs"
    packed.write_text(packed.read_text() + "not-a-sha refs/heads/odd\n^" + "a" * 40 + "\n")
    assert git_head.read_ref(repo / ".git", "refs/heads/odd") is None
    assert git_head.read_ref(repo / ".git", "refs/heads/side") == git(repo, "rev-parse", "side")


def test_a_record_of_another_version_is_unknown(repo, tmp_path):
    where = tmp_path / kri.NAME
    kri.write(kri.observe(repo), where)
    record = json.loads(where.read_text())
    for version in (kri.VERSION + 1, True):
        where.write_text(json.dumps({**record, "v": version}))
        with pytest.raises(kri.IdentityUnknown, match="version"):
            kri.read(where)


def test_a_kernel_whose_start_time_cannot_be_read_is_not_recorded(repo, monkeypatch):
    monkeypatch.setattr(process_identity, "process_started_at", lambda pid: None)
    with pytest.raises(kri.IdentityUnknown, match="start time"):
        kri.observe(repo)


@pytest.mark.skipif(not hasattr(process_identity, "_libc"), reason="the kernel's own reader is macOS's")
def test_the_native_reader_refuses_an_answer_about_another_process(monkeypatch):
    """The pid is read back from the kernel's answer: a layout this reader
    does not know (another pid where p_pid should be) answers None."""
    import ctypes
    import struct

    class Libc:
        def sysctl(self, mib, n, buf, size, _new, _newlen):
            raw = struct.pack("<qi", 1_700_000_000, 5).ljust(process_identity._P_PID_OFFSET, b"\0")
            raw += struct.pack("<i", 4242)
            ctypes.memmove(buf, raw, len(raw))
            size._obj.value = process_identity._KINFO_PROC_SIZE
            return 0
    monkeypatch.setattr(process_identity, "_libc", Libc())
    assert process_identity._native_started_at(4242) == pytest.approx(1_700_000_000.000005)
    assert process_identity._native_started_at(4243) is None
