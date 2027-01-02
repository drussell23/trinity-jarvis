"""The one embedder client of a process."""
from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import os
import re
import sys
import types

import pytest

from backend.core import daemon_handover, load_costs, memory_budget_broker, policy_file, state_dirs
from backend.core.embedder import client as cl, policy as ep, shared, space, weights


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(shared, "_client", None)


def test_every_caller_gets_the_same_one_and_nothing_is_looked_for_yet(monkeypatch):
    def never(*_a):
        raise AssertionError("looked for while it was only asked for")
    monkeypatch.setattr(daemon_handover, "kernel_holder", never)
    monkeypatch.setattr(weights, "folder", never)
    monkeypatch.setattr(state_dirs, "get", never)
    made, real = [], cl.Client

    def counted(*a, **k):
        made.append(1)
        return real(*a, **k)
    monkeypatch.setattr(shared, "Client", counted)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda _n: shared.client(), range(32)))
    assert len({id(c) for c in found}) == 1 and isinstance(found[0], real) and made == [1]


def test_switched_off_is_unavailable_and_on_again_is_not(monkeypatch):
    on = ep.current()
    monkeypatch.setattr(ep, "current", lambda: None)
    with pytest.raises(cl.Unavailable, match="embedder: section"):
        shared.client()
    monkeypatch.setattr(ep, "current", lambda: on)
    assert isinstance(shared.client(), cl.Client)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork there")
def test_a_forked_child_gets_one_of_its_own():
    """Its parent's has no thread in it: a request put there would wait for ever."""
    mine = shared.client()
    pid = os.fork()
    if not pid:
        os._exit(0 if shared._client is None and shared.client() is not mine else 1)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0 and shared.client() is mine


@pytest.mark.parametrize("kernel", [None, 4242])
def test_it_is_the_kernels_while_there_is_one_else_this_processes_own(monkeypatch, tmp_path, kernel):
    monkeypatch.setattr(daemon_handover, "kernel_holder", lambda: kernel)
    monkeypatch.setattr(state_dirs, "get", lambda: types.SimpleNamespace(runtime_dir=tmp_path))
    wanted = (tmp_path / "embedder" / "kernel", 4242) if kernel else (tmp_path / "embedder" / "standalone", os.getpid())
    assert shared.where() == wanted


def test_the_client_is_given_this_place_this_model_and_this_admission(monkeypatch):
    monkeypatch.setattr(weights, "folder", lambda repo: f"kept {repo}")
    found = shared.client()
    assert found._where is shared.where and found._admit is shared.admitted
    assert found._model() == f"kept {ep.current().weights_repo}"


@pytest.mark.parametrize("broken", [None, "", 3, "noslash"])
def test_the_policy_names_the_models_repo(broken):
    raw = dict(policy_file.section("embedder"))
    assert ep.parse(raw).weights_repo == "qdrant/bge-small-en-v1.5-onnx-q"
    with pytest.raises(ValueError, match="weights_repo"):
        ep.parse({**raw, "weights_repo": broken})


# -- which space, with none started ------------------------------------------------------

def _model(tmp_path, monkeypatch):
    for name in (weights.WEIGHTS, weights.TOKENIZER):
        (tmp_path / name).write_text(name)
    monkeypatch.setattr(weights, "folder", lambda repo: tmp_path)


def test_the_space_is_known_from_the_files_and_nothing_is_started(monkeypatch, tmp_path):
    _model(tmp_path, monkeypatch)

    def never(*_a, **_k):
        raise AssertionError("the embedder was asked")
    monkeypatch.setattr(shared, "client", never)
    one = shared.space_digest()
    files = [tmp_path / weights.WEIGHTS, tmp_path / weights.TOKENIZER]
    assert one == space.VectorSpace.from_files(files, **ep.current().how).digest      # as the embedder names it
    (tmp_path / weights.TOKENIZER).write_text("another")
    assert shared.space_digest() != one


@pytest.mark.parametrize("error", [space.SpaceUnavailable("gone"), OSError("gone"), state_dirs.StateDirError("gone")])
def test_a_space_that_cannot_be_named_is_unavailable(monkeypatch, error):
    def fails(_repo):
        raise error
    monkeypatch.setattr(weights, "folder", fails)
    with pytest.raises(cl.Unavailable, match="gone"):
        shared.space_digest()


def test_switched_off_there_is_no_space(monkeypatch):
    monkeypatch.setattr(ep, "current", lambda: None)
    with pytest.raises(cl.Unavailable, match="embedder: section"):
        shared.space_digest()


# -- may it start ---------------------------------------------------------------------

def _says(monkeypatch, tier, authority, broker=True):
    asked = []

    async def room():
        return tier, "the verdict"

    async def may_load(name):
        asked.append(name)
        return authority, "the authority"
    monkeypatch.setattr(shared, "room_for_it", room)
    monkeypatch.setattr(memory_budget_broker, "may_load", may_load)
    monkeypatch.setattr(memory_budget_broker, "get_memory_budget_broker", lambda: object() if broker else None)
    return asked


@pytest.mark.parametrize("tier, authority, answer", [
    (False, True, (False, "the verdict")), (True, False, (False, "the authority")), (True, True, (True, "the authority"))])
def test_where_the_authority_runs_both_must_agree(monkeypatch, tier, authority, answer):
    asked = _says(monkeypatch, tier, authority)
    assert asyncio.run(shared.admitted()) == answer
    assert asked == ([shared.SERVICE] if tier else [])


@pytest.mark.parametrize("tier", [True, False])
def test_elsewhere_the_verdict_decides_and_nobody_waits_for_an_authority(monkeypatch, tier):
    asked = _says(monkeypatch, tier, False, broker=False)
    assert asyncio.run(shared.admitted()) == (tier, "the verdict") and asked == []


def test_what_it_costs_is_measured_not_the_unknown_price():
    assert load_costs.settings().measured_mb[shared.SERVICE] > 0
    assert cl.Client._program() == [sys.executable, "-m", shared.SERVICE]


def test_the_observer_knows_it_by_name():
    roles = policy_file.section("memory_sovereign")["observer"]["roles"]
    line = " ".join([*cl.Client._program(), "--dir", "/x"])
    assert [n for n, pattern in roles.items() if re.search(pattern, line)] == ["embedder"]
