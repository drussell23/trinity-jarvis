"""Which op the transcript follows (ui/op_focus): the operator's, else the oldest."""
from __future__ import annotations

from backend.core.ouroboros.ui import op_focus as F


def _focus(mine=()):
    return F.OpFocus(is_operators=lambda op: op in mine, mode=F.AUTO)


def test_the_oldest_op_holds_focus_until_it_ends():
    f = _focus()
    f.open("op-a"); f.open("op-b")
    assert f.current() == "op-a" and f.in_focus("op-a") and not f.in_focus("op-b")
    f.open("op-a")                               # re-announced: keeps its place
    assert f.current() == "op-a"
    f.close("op-a")
    assert f.current() == "op-b"


def test_the_operators_op_takes_focus():
    f = _focus(mine={"op-goal"})
    f.open("op-a"); f.open("op-goal")
    assert f.current() == "op-goal"
    f.close("op-goal")
    assert f.current() == "op-a"


def test_an_op_never_opened_renders_flat():
    """A gate can hold an op before it announces itself; that is news, not a
    background step."""
    f = _focus()
    f.open("op-a")
    assert f.in_focus("op-held-before-intent")


def test_steering():
    f = _focus()
    f.open("op-01aaa"); f.open("op-01bbb")
    assert "following op-01bbb" == f.steer("op-01b")
    assert f.current() == "op-01bbb" and f.mode == F.PINNED
    f.close("op-01bbb")                          # the pin ends with its op
    assert f.mode == F.AUTO and f.current() == "op-01aaa"
    f.steer("all")
    f.open("op-01ccc")
    assert f.in_focus("op-01aaa") and f.in_focus("op-01ccc")
    assert "no running op" in f.steer("op-zzz")


def test_steer_reaches_only_a_live_transcript():
    f = _focus()
    F.set_active(f)
    f.open("op-x")
    assert F.steer_active("op-x") == "following op-x"
    del f
    import gc; gc.collect()
    assert F.steer_active("op-x") == ""         # a transcript that is gone steers nothing


def test_an_operators_predicate_that_raises_counts_as_not_theirs():
    def boom(_op):
        raise RuntimeError("registry gone")
    f = F.OpFocus(is_operators=boom, mode=F.AUTO)
    f.open("op-a")
    assert f.current() == "op-a"
