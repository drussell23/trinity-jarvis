"""Held-out benchmark: tasks no training row can contain, scored by hidden tests.

Pins the parts that decide what the benchmark CLAIMS: which commits can be
tasks (never O+V's), what a score means (partial credit against the code
left alone, never the training reward), that a task set cannot be altered
unnoticed, and that two runs are compared task by task on the same set.
The live parts -- snapshots, O+V's test runner, J-Prime -- are exercised by
building and running a set, not here.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from backend.core.ouroboros.governance.observability import heldout_benchmark as hb


def _log(*commits):
    out = []
    for sha, parents, opid, files in commits:
        out.append(f"@@{sha}|{parents}|2026-09-01T10:00:00-07:00|{opid}")
        out.extend(f"{s}\t{p}" for s, p in files)
        out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Which commits can be tasks
# ---------------------------------------------------------------------------

def test_a_human_single_source_change_with_tests_is_a_candidate():
    (c,) = hb.parse_log(_log(("a" * 40, "p1", "", [("M", "backend/x/mod.py"), ("A", "tests/x/test_mod.py")])))
    assert c.target == "backend/x/mod.py" and c.tests == ("tests/x/test_mod.py",) and c.parent == "p1"


@pytest.mark.parametrize("why, commit", [
    ("O+V made it: it may be in the training corpus",
     ("b" * 40, "p1", "op-123", [("M", "backend/x/mod.py"), ("A", "tests/x/test_mod.py")])),
    ("a merge has no single parent to snapshot",
     ("c" * 40, "p1 p2", "", [("M", "backend/x/mod.py"), ("A", "tests/x/test_mod.py")])),
    ("two source files: the task is not one change",
     ("d" * 40, "p1", "", [("M", "backend/a.py"), ("M", "backend/b.py"), ("A", "tests/test_a.py")])),
    ("a CREATED source file has no prior code to change",
     ("e" * 40, "p1", "", [("A", "backend/new.py"), ("A", "tests/test_new.py")])),
    ("no tests: nothing can judge it",
     ("f" * 40, "p1", "", [("M", "backend/x/mod.py"), ("M", "docs/x.md")])),
    ("a rename is not a plain edit",
     ("g" * 40, "p1", "", [("R100", "backend/old.py\tbackend/new.py"), ("A", "tests/test_x.py")])),
    ("a deleted test file is not a hidden test",
     ("h" * 40, "p1", "", [("M", "backend/x/mod.py"), ("D", "tests/x/test_mod.py")])),
])
def test_what_is_not_a_task(why, commit):
    assert hb.parse_log(_log(commit)) == [], why


def test_selection_is_deterministic_and_content_independent():
    cands = hb.parse_log(_log(*[(f"{i:040x}", "p", "", [("M", "backend/m.py"), ("A", "tests/test_m.py")])
                                for i in range(20)]))
    order = [c.commit for c in sorted(cands, key=hb.selection_key)]
    assert order == [c.commit for c in sorted(reversed(cands), key=hb.selection_key)]
    assert order != [c.commit for c in cands]          # not history order: spread across it


# ---------------------------------------------------------------------------
# What a score means
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("share, before, expected", [
    (1.0, 0.25, 1.0),          # all hidden tests pass
    (0.25, 0.25, 0.0),         # no better than leaving the code alone
    (0.625, 0.25, 0.5),        # closed half the gap
    (0.0, 0.25, 0.0),          # broke what already passed: clipped, not negative
    (0.5, 1.0, 0.0),           # no room: never a division by zero
])
def test_gain_is_the_share_of_the_gap_closed(share, before, expected):
    assert hb.gain(share, before) == pytest.approx(expected)


def test_a_test_run_that_collected_nothing_scores_zero():
    assert hb.TestScore(total=0, failed=0).share == 0.0
    assert hb.TestScore(total=8, failed=2).share == pytest.approx(0.75)


# ---------------------------------------------------------------------------
# A frozen task set
# ---------------------------------------------------------------------------

def _task(i, before=0.25):
    return hb.Task(task_id=f"t{i}", commit=f"{i:040x}", parent="p", committed_at="2026-09-01",
                   target="backend/m.py", description=f"change {i}", prompt=f"prompt {i}",
                   contract="diff_capable", tests={"tests/test_m.py": f"def test_{i}(): pass\n"},
                   before=before, hidden_total=4)


def _write_set(path, tasks):
    header = {"schema": hb.TASKSET_SCHEMA, "fingerprint": hb.fingerprint(tasks), "tasks": len(tasks)}
    path.write_text("\n".join([json.dumps({"header": header})] +
                              [json.dumps(hb.asdict(t)) for t in tasks]) + "\n")


def test_a_task_set_round_trips(tmp_path):
    f = tmp_path / "set.jsonl"
    _write_set(f, [_task(1), _task(2)])
    header, tasks = hb.load_taskset(f)
    assert [t.task_id for t in tasks] == ["t1", "t2"] and header["tasks"] == 2


@pytest.mark.parametrize("field, value", [("prompt", "a different prompt"), ("before", 0.0),
                                          ("tests", {"tests/test_m.py": "def test_x(): assert 1\n"})])
def test_an_altered_task_set_is_refused(tmp_path, field, value):
    f = tmp_path / "set.jsonl"
    tasks = [_task(1), _task(2)]
    _write_set(f, tasks)
    lines = f.read_text().splitlines()
    row = json.loads(lines[1])
    row[field] = value
    lines[1] = json.dumps(row)
    f.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError, match="altered"):
        hb.load_taskset(f)


def test_the_fingerprint_ignores_order_but_not_content():
    a, b = _task(1), _task(2)
    assert hb.fingerprint([a, b]) == hb.fingerprint([b, a])
    assert hb.fingerprint([a, b]) != hb.fingerprint([a, _task(3)])


# ---------------------------------------------------------------------------
# Paired comparison
# ---------------------------------------------------------------------------

def _run(fp, gains, rewards=None):
    rewards = rewards or [None] * len(gains)
    return {"fingerprint": fp, "results": [{"task_id": f"t{i}", "gain": g, "reward": r}
                                           for i, (g, r) in enumerate(zip(gains, rewards))]}


def test_runs_of_different_task_sets_are_never_compared():
    assert hb.compare(_run("x", [1.0]), _run("y", [0.0]))["verdict"] == "incomparable"


def test_a_consistent_improvement_is_better():
    out = hb.compare(_run("x", [1.0] * 10), _run("x", [0.0] * 10), alpha=0.05)
    assert out["verdict"] == "better" and out["wins"] == 10 and out["p_better"] == pytest.approx(1 / 1024)


def test_a_consistent_regression_is_worse():
    assert hb.compare(_run("x", [0.0] * 10), _run("x", [0.5] * 10), alpha=0.05)["verdict"] == "worse"


def test_ties_carry_no_evidence():
    out = hb.compare(_run("x", [0.5] * 9 + [1.0]), _run("x", [0.5] * 10), alpha=0.05)
    assert out["ties"] == 9 and out["wins"] == 1
    assert out["verdict"] == "undecidable"                        # one win is not evidence


def test_too_few_differing_tasks_is_not_reported_as_no_difference():
    four = hb.compare(_run("x", [1.0] * 4 + [0.0] * 26), _run("x", [0.0] * 30), alpha=0.05)
    five = hb.compare(_run("x", [1.0] * 5 + [0.0] * 25), _run("x", [0.0] * 30), alpha=0.05)
    assert four["verdict"] == "undecidable" and four["p_better"] == pytest.approx(1 / 16)
    assert five["verdict"] == "better"


def test_a_decidable_split_with_no_winner_is_no_detectable_difference():
    out = hb.compare(_run("x", [1.0] * 3 + [0.0] * 3), _run("x", [0.0] * 3 + [1.0] * 3), alpha=0.05)
    assert out["verdict"] == "no_detectable_difference"


def test_the_interval_is_repeatable_and_brackets_the_mean():
    new, old = _run("x", [1.0, 0.0, 0.5, 1.0]), _run("x", [0.0, 0.0, 0.5, 0.5])
    out = hb.compare(new, old)
    assert out["mean_gain_delta_interval"] == hb.compare(new, old)["mean_gain_delta_interval"]
    low, high = out["mean_gain_delta_interval"]
    assert low <= out["mean_gain_delta"] <= high


def test_excluded_tasks_leave_the_comparison():
    new, old = _run("x", [1.0] * 6), _run("x", [0.0] * 6)
    assert hb.compare(new, old, alpha=0.05)["verdict"] == "better"
    out = hb.compare(new, old, alpha=0.05, exclude=["t0", "t1"])
    assert out["tasks"] == 4 and out["excluded"] == 2 and out["verdict"] == "undecidable"


def test_a_rising_reward_without_rising_capability_is_flagged():
    out = hb.compare(_run("x", [0.5] * 6, rewards=[0.9] * 6), _run("x", [0.5] * 6, rewards=[0.6] * 6))
    assert out["mean_reward_delta"] == pytest.approx(0.3)
    assert out["reward_without_capability"] is True


def test_summary_counts_solved_and_mean():
    rs = [hb.TaskResult(task_id="a", gain=1.0, share=1.0, accepted=True, reward=0.8),
          hb.TaskResult(task_id="b", gain=0.0, share=0.2, accepted=False)]
    s = hb.summarize(rs)
    assert s == {"tasks": 2, "mean_gain": 0.5, "solved": 1, "accepted": 1, "mean_reward": 0.8,
                 "output_cut": 0, "finish_unreported": 2, "output_tokens_max": None}


# ---------------------------------------------------------------------------
# Which arm a run may claim to be
# ---------------------------------------------------------------------------

def _identity(version="", source="no_adapter", engine="J-Prime", **extra):
    return {"engine": {"name": engine}, "adapter": {"version": version, "source": source, **extra}}


def _refusal(arm, identity, **over):
    kw = {"organism_pid": None, "cycle_running": False, "lease_state": "serving", **over}
    return hb.arm_refusal(arm, identity, **kw)


def test_each_arm_runs_on_what_it_claims():
    assert _refusal(hb.ARM_CONTROL, _identity()) is None
    assert _refusal(hb.ARM_ADAPTER, _identity("20261007-143931", "registry:20261007-143931")) is None


@pytest.mark.parametrize("why, arm, identity, over, expected", [
    ("a served adapter is not a control", hb.ARM_CONTROL, _identity("origin", "adapter_file_mtime"), {}, "no adapter"),
    ("an engine with no registry can't vouch for none", hb.ARM_CONTROL, _identity("", "no_registry", "J-Prime"), {}, "no adapter"),
    ("no adapter is not the adapter arm", hb.ARM_ADAPTER, _identity(), {}, "serves no adapter"),
    ("an unreadable adapter is unknown, not absent", hb.ARM_CONTROL, _identity(error="AdapterCutoffUnknown"), {}, "unknown"),
    ("Ollama can't vouch for an adapter", hb.ARM_CONTROL, _identity(engine="Ollama"), {}, "not J-Prime"),
    ("no identity at all", hb.ARM_CONTROL, None, {}, "not J-Prime"),
    ("the organism shares the card", hb.ARM_CONTROL, _identity(), {"organism_pid": 7}, "organism"),
    ("training holds the card", hb.ARM_CONTROL, _identity(), {"cycle_running": True}, "training cycle"),
    ("a held lease means 503s", hb.ARM_CONTROL, _identity(), {"lease_state": "released"}, "not serving"),
    ("an unreadable lease is not a free card", hb.ARM_CONTROL, _identity(), {"lease_state": ""}, "not serving"),
    ("a mistyped arm", "treatment", _identity(), {}, "unknown arm"),
])
def test_a_run_that_could_mislabel_itself_is_refused(why, arm, identity, over, expected):
    assert expected in (_refusal(arm, identity, **over) or ""), why


def test_a_pinned_adapter_must_be_the_one_served():
    identity = _identity("a", "registry:a")
    assert _refusal(hb.ARM_ADAPTER, identity, expect_version="a") is None
    assert "expected adapter" in _refusal(hb.ARM_ADAPTER, identity, expect_version="b")


# ---------------------------------------------------------------------------
# Exposure in the training data
# ---------------------------------------------------------------------------

def test_a_task_whose_target_appears_in_a_row_is_exposed():
    a, b = _task(1), _task(2)
    b.target = "backend/other.py"
    assert hb.exposed_tasks([a, b], ['{"prompt": "see backend/other.py"}']) == ["t2"]


# ---------------------------------------------------------------------------
# A run's wiring, with the engine faked
# ---------------------------------------------------------------------------

class _Client:
    """Answers every call; ``outcomes`` scripts the first ones (an exception
    is raised, anything else is the answer's text)."""

    def __init__(self, outcomes=()):
        self.calls = 0
        self.outcomes = list(outcomes)

    async def complete(self, **_):
        self.calls += 1
        out = self.outcomes.pop(0) if self.outcomes else "answer"
        if isinstance(out, BaseException):
            raise out
        return type("R", (), {"text": out})()


def _fake_engine(monkeypatch, tmp_path, identity, *, score=None, outcomes=()):
    import contextlib

    from backend.core.ouroboros.governance import served_identity
    from backend.core.ouroboros.governance.observability import training_handoff as th

    client = _Client(outcomes)

    @contextlib.asynccontextmanager
    async def scope(model, *, ttl_s):
        yield client

    async def http(method, path, **_):
        return {"state": "serving"}

    async def default_score(repo, t, text):
        return hb.TaskResult(task_id=t.task_id, gain=1.0, share=1.0, accepted=True)

    async def rewards(completions, prompts=()):
        return [None] * len(completions)

    monkeypatch.setenv(hb._ENV_DIR, str(tmp_path))
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_NAME", "base:30b")
    monkeypatch.setattr(hb, "organism_environment", lambda: None)
    monkeypatch.setattr(hb, "_score", score or default_score)
    monkeypatch.setattr(hb, "_reward_scores", rewards)
    monkeypatch.setattr(served_identity, "resolve", lambda **_: identity)
    monkeypatch.setattr(th, "evaluation_scope", scope)
    monkeypatch.setattr(th, "_http", http)
    monkeypatch.setattr(th, "_jprime", lambda: "http://engine")
    monkeypatch.setattr(th, "_organism_live", lambda: None)
    monkeypatch.setattr(th, "cycle_alive", lambda: False)
    return client


async def test_a_refused_run_generates_nothing_and_writes_no_record(monkeypatch, tmp_path):
    f = tmp_path / "set.jsonl"
    _write_set(f, [_task(1)])
    client = _fake_engine(monkeypatch, tmp_path, _identity("origin", "adapter_file_mtime"))
    with pytest.raises(RuntimeError, match="must serve no adapter"):
        await hb.run(f, arm=hb.ARM_CONTROL, repo=tmp_path)
    assert client.calls == 0 and not (tmp_path / "runs").exists()


async def test_a_finished_run_records_its_arm_and_leaves_no_partial(monkeypatch, tmp_path):
    f = tmp_path / "set.jsonl"
    _write_set(f, [_task(1), _task(2)])
    _fake_engine(monkeypatch, tmp_path, _identity())
    rec = await hb.run(f, arm=hb.ARM_CONTROL, repo=tmp_path)
    assert rec["arm"] == hb.ARM_CONTROL and rec["model"] == "base:30b" and rec["summary"]["solved"] == 2
    assert [p.name for p in (tmp_path / "runs").glob("*.partial.jsonl")] == []


async def test_a_crash_mid_run_keeps_the_results_so_far(monkeypatch, tmp_path):
    f = tmp_path / "set.jsonl"
    _write_set(f, [_task(1), _task(2)])

    async def score(repo, t, text):
        if t.task_id == "t2":
            raise KeyboardInterrupt
        return hb.TaskResult(task_id=t.task_id, gain=1.0, share=1.0, accepted=True)

    _fake_engine(monkeypatch, tmp_path, _identity(), score=score)
    with pytest.raises(KeyboardInterrupt):
        await hb.run(f, arm=hb.ARM_CONTROL, repo=tmp_path)
    (partial,) = (tmp_path / "runs").glob("*.partial.jsonl")
    assert [json.loads(x)["task_id"] for x in partial.read_text().splitlines()] == ["t1"]


# ---------------------------------------------------------------------------
# Building a set is part of the measurement
# ---------------------------------------------------------------------------

async def test_building_a_set_teaches_the_organism_nothing(monkeypatch, tmp_path):
    """The build renders production's prompt for every held-out task, and the
    seams on that path learn (seen live 2026-10-31: a CapabilityDegradedWarning
    lesson recorded for each task rendered). Every learning seam must see the
    measurement -- including work spawned as a task, which is how the lesson
    write is scheduled -- and nothing after the build may."""
    import asyncio

    from backend.core.ouroboros.governance.evaluation_scope import measuring_label, suppressed

    seen = []

    async def git(repo, *args, check=True):
        if args[0] == "log":
            return _log((f"{1:040x}", "p", "", [("M", "backend/m.py"), ("A", "tests/test_m.py")]))
        return "head\n"

    async def in_task():
        return suppressed("LessonMemory")

    async def validate(repo, c, served_model):
        spawned = asyncio.get_running_loop().create_task(in_task())
        threaded = await asyncio.to_thread(suppressed, "TrajectoryRecorder")
        seen.append((measuring_label(), await spawned, threaded))
        return _task(1), ""

    monkeypatch.setenv(hb._ENV_DIR, str(tmp_path))
    monkeypatch.setattr(hb, "organism_environment", lambda: None)
    monkeypatch.setattr(hb, "_git", git)
    monkeypatch.setattr(hb, "_validate", validate)
    _negotiated_window(monkeypatch, 32768)
    header = await hb.build_taskset(tmp_path, n=1, served_model="base:30b")
    assert header["tasks"] == 1
    assert seen == [("heldout-build:base:30b", True, True)]
    assert measuring_label() == "" and not suppressed("LessonMemory")


# ---------------------------------------------------------------------------
# An engine refusal is not an answer. 2026-10-31 control run 1: J-Prime
# answered 503 "resident pinned model(s) are never evicted" on every task and
# each was scored 0 -- identical zeros reproduce, and the adapter then "wins".
# ---------------------------------------------------------------------------

def _engine_refusal(retry_after_s=None):
    from backend.core.ouroboros.governance.local_inference_director import LocalEngineError
    return LocalEngineError(503, "need ~21281 MiB, 3927 MiB free, and resident pinned "
                            "model(s) ['qwen3-coder-ov:30b'] are never evicted", None, retry_after_s)


async def test_an_engine_refusal_ends_the_run_and_is_never_scored(monkeypatch, tmp_path):
    f = tmp_path / "set.jsonl"
    _write_set(f, [_task(1), _task(2), _task(3)])
    _fake_engine(monkeypatch, tmp_path, _identity(), outcomes=["answer", _engine_refusal()])
    with pytest.raises(RuntimeError, match=r"aborted at task t2 \(1/3 measured"):
        await hb.run(f, arm=hb.ARM_CONTROL, repo=tmp_path)
    runs = tmp_path / "runs"
    assert list(runs.glob("*.json")) == []                    # no record of a run that did not happen
    (partial,) = runs.glob("*.partial.jsonl")
    assert [json.loads(x)["task_id"] for x in partial.read_text().splitlines()] == ["t1"]


async def test_a_refusal_that_names_its_retry_is_waited_out(monkeypatch, tmp_path):
    f = tmp_path / "set.jsonl"
    _write_set(f, [_task(1)])
    client = _fake_engine(monkeypatch, tmp_path, _identity(), outcomes=[_engine_refusal(retry_after_s=0.01)])
    rec = await hb.run(f, arm=hb.ARM_CONTROL, repo=tmp_path)
    assert client.calls == 2 and rec["summary"]["solved"] == 1


async def test_a_retry_the_budget_cannot_outlast_ends_the_run(monkeypatch, tmp_path):
    f = tmp_path / "set.jsonl"
    _write_set(f, [_task(1)])
    monkeypatch.setenv(hb._ENV_GEN_TIMEOUT, "5")
    client = _fake_engine(monkeypatch, tmp_path, _identity(), outcomes=[_engine_refusal(retry_after_s=60)])
    with pytest.raises(RuntimeError, match="aborted at task t1"):
        await hb.run(f, arm=hb.ARM_CONTROL, repo=tmp_path)
    assert client.calls == 1                                  # no sleep past the task's budget


@pytest.mark.parametrize("status, message", [
    (500, "Internal Server Error"),                                   # J-Prime itself crashed
    (500, "Unexpected empty grammar stack after accepting piece"),    # llama.cpp on bad weights
    (502, "upstream engine unreachable"),
])
async def test_any_engine_error_ends_the_run_whatever_its_status(monkeypatch, tmp_path, status, message):
    # 2026-10-31 second attempt: J-Prime raised NameError on /api/chat and
    # answered a bare 500 on all 600 requests; scored, it reproduced 0 == 0.
    from backend.core.ouroboros.governance.local_inference_director import LocalEngineError
    f = tmp_path / "set.jsonl"
    _write_set(f, [_task(1), _task(2)])
    _fake_engine(monkeypatch, tmp_path, _identity(), outcomes=[LocalEngineError(status, message)])
    with pytest.raises(RuntimeError, match=f"aborted at task t1 .*HTTP {status}"):
        await hb.run(f, arm=hb.ARM_CONTROL, repo=tmp_path)
    assert list((tmp_path / "runs").glob("*.json")) == []


async def test_a_model_that_times_out_is_scored_not_aborted(monkeypatch, tmp_path):
    f = tmp_path / "set.jsonl"
    _write_set(f, [_task(1)])
    _fake_engine(monkeypatch, tmp_path, _identity(), outcomes=[asyncio.TimeoutError()])
    rec = await hb.run(f, arm=hb.ARM_CONTROL, repo=tmp_path)
    assert rec["results"][0]["note"].startswith("TimeoutError") and rec["summary"]["solved"] == 0

def _negotiated_window(monkeypatch, window):
    """Prime the lane budget as the organism's negotiator would answer
    (None: the negotiation found nothing)."""
    from backend.core.ouroboros.governance import candidate_generator as cg
    from backend.core.ouroboros.governance import context_budget as cb

    async def negotiate(endpoint):
        return window

    cb.reset_cache()
    monkeypatch.delenv("JARVIS_CONTEXT_INGEST_CEILING_TOKENS", raising=False)
    monkeypatch.setattr(cg, "negotiate_num_ctx", negotiate)
    monkeypatch.setattr(cg, "local_lane_endpoint", lambda: "http://engine")

    async def served(endpoint, **_kw):
        return "base:30b"
    monkeypatch.setattr(cg, "_resolve_served_model", served)


async def test_a_build_records_the_window_its_prompts_were_sized_for(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance import context_budget as cb

    async def git(repo, *args, check=True):
        if args[0] == "log":
            return _log((f"{1:040x}", "p", "", [("M", "backend/m.py"), ("A", "tests/test_m.py")]))
        return "head\n"

    async def validate(repo, c, served_model):
        return _task(1), ""

    monkeypatch.setenv(hb._ENV_DIR, str(tmp_path))
    monkeypatch.setattr(hb, "organism_environment", lambda: None)
    monkeypatch.setattr(hb, "_git", git)
    monkeypatch.setattr(hb, "_validate", validate)
    _negotiated_window(monkeypatch, 32768)
    header = await hb.build_taskset(tmp_path, n=1, served_model="base:30b")
    expected = cb._budget_from_window("http://engine", 32768, negotiated=True)
    assert header["context_budget"] == {"window_tokens": 32768,
                                        "ingest_ceiling_tokens": expected.ingest_ceiling_tokens,
                                        "negotiated": True}
    cb.reset_cache()


async def test_a_build_without_a_negotiated_window_refuses(monkeypatch, tmp_path):
    """Prompts frozen without the served window would be sized for no model:
    the build refuses before rendering one."""
    from backend.core.ouroboros.governance import context_budget as cb

    validated = []

    async def validate(repo, c, served_model):
        validated.append(c)
        return _task(1), ""

    monkeypatch.setenv(hb._ENV_DIR, str(tmp_path))
    monkeypatch.setattr(hb, "organism_environment", lambda: None)
    monkeypatch.setattr(hb, "_git", lambda *a, **k: _async(""))
    monkeypatch.setattr(hb, "_validate", validate)
    _negotiated_window(monkeypatch, None)
    with pytest.raises(RuntimeError, match="could not be negotiated"):
        await hb.build_taskset(tmp_path, n=1, served_model="base:30b")
    assert validated == []
    cb.reset_cache()


async def _async(value):
    return value

