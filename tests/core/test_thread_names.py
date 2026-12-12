"""Every Python thread tells the OS its name (``backend/core/thread_names``).

A thread can only be named from inside it, so the naming runs in each new
thread at its first Python call, then steps out of the way. Tests use a
recording setter in place of the OS call; one macOS test reads the names
back from the kernel.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from backend.core import thread_names as tn

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def fresh(monkeypatch):
    """The module as a process that never installed it; the process's own profile hook put back after."""
    before = threading.getprofile()
    monkeypatch.setattr(tn, "_state", {})
    yield
    threading.setprofile(before)


@pytest.fixture
def recorded(fresh, monkeypatch):
    """A setter that records ``(the thread that called it, the bytes it was given)``."""
    calls = []
    monkeypatch.setitem(tn.SETTERS, sys.platform, lambda: lambda raw: calls.append((threading.get_ident(), raw)) or True)
    monkeypatch.setitem(tn.LIMITS, sys.platform, 63)
    return calls


def started(*threads):
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    return [t.ident for t in threads]


# -- the name handed over -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, limit, raw", [
    ("worker", 63, b"worker"), ("x" * 100, 63, b"x" * 63), ("x" * 63, 63, b"x" * 63), ("", 63, b""),
    ("é" * 40, 63, "é".encode() * 31), ("ab\0cd", 63, b"abcd"), ("worker", 0, b""), ("worker", -3, b""),
    ("a" * 62 + "é", 63, b"a" * 62), ("日本語スレッド", 10, "日本語".encode()), (12, 63, b"12"),
])
def test_a_name_is_cut_to_the_limit_between_characters(name, limit, raw):
    assert tn.clamp(name, limit) == raw and len(raw) <= max(0, limit)
    raw.decode("utf-8")                                                    # never half a character


def test_macos_keeps_63_bytes():
    assert tn.LIMITS["darwin"] == 63 and "darwin" in tn.SETTERS


# -- naming the calling thread ------------------------------------------------------------------------------------

def test_the_calling_thread_is_named_by_its_threading_name_unless_one_is_given(recorded):
    assert tn.name_this_thread() is True and tn.name_this_thread("given") is True
    assert recorded == [(threading.get_ident(), threading.current_thread().name.encode()), (threading.get_ident(), b"given")]


def test_the_setter_is_made_once(fresh, monkeypatch):
    made = []
    monkeypatch.setitem(tn.SETTERS, sys.platform, lambda: made.append(1) or (lambda raw: True))
    assert tn.name_this_thread("a") and tn.name_this_thread("b") and made == [1]


def test_a_setter_that_cannot_be_made_is_not_tried_again(fresh, monkeypatch):
    tries = []

    def fail():
        tries.append(1)
        raise OSError("no library")
    monkeypatch.setitem(tn.SETTERS, sys.platform, fail)
    assert tn._setter() is None and tn._setter() is None                   # said as "none", never raised
    assert tn.name_this_thread("a") is False and tn.install() is False and tries == [1]


def test_an_empty_name_is_not_handed_over(recorded):
    assert tn.name_this_thread("") is False and tn.name_this_thread("\0") is False and recorded == []


def test_the_os_refusing_is_said(fresh, monkeypatch):
    monkeypatch.setitem(tn.SETTERS, sys.platform, lambda: lambda raw: False)
    assert tn.name_this_thread("worker") is False


@pytest.mark.parametrize("broken", ["make", "call"])
def test_a_setter_that_cannot_be_made_or_fails_never_raises(fresh, monkeypatch, broken):
    def fail(*_a):
        raise OSError("no library")
    monkeypatch.setitem(tn.SETTERS, sys.platform, fail if broken == "make" else (lambda: fail))
    assert tn.name_this_thread("worker") is False and tn.install() is (broken == "call")


def test_an_os_with_no_setter_changes_nothing(fresh, monkeypatch):
    monkeypatch.delitem(tn.SETTERS, sys.platform, raising=False)
    before = threading.getprofile()
    assert tn.install() is False and tn.name_this_thread("worker") is False
    assert threading.getprofile() is before and "installed" not in tn._state


# -- every thread started afterwards ------------------------------------------------------------------------------

def test_install_names_the_calling_thread_and_every_thread_started_afterwards(recorded):
    assert tn.install() is True
    assert recorded == [(threading.get_ident(), threading.current_thread().name.encode())]

    class Sub(threading.Thread):
        def run(self):
            pass
    ids = started(threading.Thread(target=lambda: None, name="plain"), Sub(name="subclass"),
                  threading.Thread(target=lambda: None, name="x" * 100))
    assert recorded[1:] == [(ids[0], b"plain"), (ids[1], b"subclass"), (ids[2], b"x" * 63)]    # each from inside itself


def test_pool_and_timer_threads_are_named_too(recorded):
    tn.install()
    with ThreadPoolExecutor(1, thread_name_prefix="pool") as pool:
        pool.submit(lambda: None).result(10)
    timer = threading.Timer(0, lambda: None)
    timer.name = "timer"
    started(timer)
    assert {raw for _ident, raw in recorded[1:]} == {b"pool_0", b"timer"}


def test_a_thread_is_named_once_and_then_left_alone(recorded):
    tn.install()
    seen = {}

    def work():
        for _ in range(50):
            len("call after call")
        seen["hook"] = sys.getprofile()
    ident, = started(threading.Thread(target=work, name="busy"))
    assert [raw for i, raw in recorded if i == ident] == [b"busy"] and seen["hook"] is None


def test_installing_again_changes_nothing(recorded):
    assert tn.install() and tn.install() and tn.install()
    assert threading.getprofile() is tn._first_call and tn._state["before"] is not tn._first_call
    ident, = started(threading.Thread(target=lambda: None, name="once"))
    assert [raw for i, raw in recorded if i == ident] == [b"once"]


def test_a_hook_that_was_there_before_gets_the_thread_and_its_first_event(recorded):
    events = []

    def earlier(frame, event, arg):
        events.append((threading.current_thread().name, event, sys.getprofile() is earlier))
    threading.setprofile(earlier)
    tn.install()
    assert tn._state["before"] is earlier
    ident, = started(threading.Thread(target=lambda: len("x"), name="profiled"))
    mine = [e for e in events if e[0] == "profiled"]
    assert (ident, b"profiled") in recorded
    assert mine and mine[0][1] == "call" and all(still for _n, _e, still in mine) and len(mine) > 1


def test_the_earlier_hook_misses_no_event_of_the_thread(recorded):
    """With the naming in front of it, the earlier hook sees what it sees alone: the first event too."""
    events = {}

    def earlier(frame, event, arg):
        events.setdefault(threading.current_thread().name, []).append((event, frame.f_code.co_name))

    def work():
        len("x")
    threading.setprofile(earlier)
    started(threading.Thread(target=work, name="alone"))
    tn.install()
    started(threading.Thread(target=work, name="named"))
    assert events["named"] == events["alone"] and len(events["alone"]) >= 3


def test_a_thread_that_cannot_be_named_still_runs(fresh, monkeypatch):
    def fail(raw):
        raise OSError("refused")
    monkeypatch.setitem(tn.SETTERS, sys.platform, lambda: fail)
    tn.install()
    ran = []
    started(threading.Thread(target=lambda: ran.append(1), name="unnamed"))
    assert ran == [1]


# -- on this Mac, read back from the kernel ------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS setter")
def test_the_kernel_knows_each_threads_name():
    """In a process of the test's own: install, start threads, read their names back through libproc."""
    code = (
        "import os, threading\n"
        "from concurrent.futures import ThreadPoolExecutor\n"
        "from backend.core import thread_names\n"
        "from backend.core.sovereign_observer import darwin\n"
        "assert thread_names.install() is True\n"
        "hold = threading.Event()\n"
        "pool = ThreadPoolExecutor(1, thread_name_prefix='pool')\n"
        "pool.submit(hold.wait, 20)\n"
        "long = threading.Thread(target=hold.wait, args=(20,), name='L' * 100)\n"
        "long.start()\n"
        "names = set()\n"
        "for _ in range(2000):\n"
        "    names = {t.name for t in darwin.threads(os.getpid())}\n"
        "    if {'pool_0', 'L' * 63} <= names: break\n"
        "    hold.wait(0.005)\n"
        "hold.set(); long.join(); pool.shutdown()\n"
        "print(sorted(names))\n")
    done = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), capture_output=True, text=True, timeout=120,
                          env={**os.environ, "PYTHONPATH": str(REPO)})
    assert done.returncode == 0, done.stderr[-2000:]
    names = ast.literal_eval(done.stdout.strip().splitlines()[-1])
    assert {"MainThread", "pool_0", "L" * 63} <= set(names)


# -- where it is installed -----------------------------------------------------------------------------------------

def test_the_kernel_installs_it_at_its_entry_point_only():
    source = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    at = source.index("_thread_names.install()")
    block = source[source.rindex("\nif _KERNEL_ENTRYPOINT:", 0, at):at]
    assert source.count("_thread_names.install()") == 1 and "\nif " not in block[1:] and "\ndef " not in block
    assert "from backend.core import thread_names as _thread_names" in block


def test_ov_installs_it_when_its_entry_point_is_called_not_when_the_script_is_imported():
    source = (REPO / "scripts" / "ouroboros_battle_test.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    assert [d.id for d in main.decorator_list if isinstance(d, ast.Name)] == ["_names_its_threads"]
    wrapper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_names_its_threads")
    installs = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "install"
                and isinstance(n.value, ast.Name) and n.value.id == "thread_names"]
    inner = next(n for n in wrapper.body if isinstance(n, ast.FunctionDef))
    assert len(installs) == 1 and installs[0] in list(ast.walk(inner))


def test_the_ov_wrapper_installs_then_runs_the_entry_and_never_fails_on_the_naming(recorded, monkeypatch):
    source = (REPO / "scripts" / "ouroboros_battle_test.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    wrapper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_names_its_threads")
    scope = {"Any": object}
    exec(compile(ast.Module(body=[wrapper], type_ignores=[]), "wrapper", "exec"), scope)   # noqa: S102 -- this repo's own function

    @scope["_names_its_threads"]
    def entry(a, b=2):
        """the entry"""
        return ("ran", a, b, len(recorded))
    assert entry(1, b=3) == ("ran", 1, 3, 1) and entry.__doc__ == "the entry" and entry.__name__ == "entry"

    def broken():
        raise RuntimeError("no naming")
    monkeypatch.setattr(tn, "install", broken)
    assert entry(5)[:3] == ("ran", 5, 2)


def test_the_module_needs_only_the_standard_library():
    tree = ast.parse((REPO / "backend" / "core" / "thread_names.py").read_text(encoding="utf-8"))
    names = {n.module if isinstance(n, ast.ImportFrom) else a.name for n in ast.walk(tree)
             if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    assert names <= {"__future__", "ctypes", "sys", "threading", "typing"}
