"""A length stop is its own outcome, and prompts fit by the model's own count."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.governance import context_budget as cb
from backend.core.ouroboros.governance import local_inference_director as lid
from backend.core.ouroboros.governance import providers
from backend.core.ouroboros.governance.observability import training_handoff as th


# ---------------------------------------------------------------- length stops
@pytest.mark.parametrize("data,want", [
    ({"choices": [{"message": {"content": "x"}, "finish_reason": "length"}]}, "length"),
    ({"choices": [{"message": {"content": "x"}, "finish_reason": "stop"}]}, "stop"),
    ({"message": {"content": "x"}, "done_reason": "length"}, "length"),
    ({"message": {"content": "x"}}, ""),
    ("not a dict", ""),
])
def test_either_dialect_names_its_stop(data, want):
    assert lid._finish_reason_of(data) == want


def test_a_stream_keeps_the_reason_beside_the_content_of_its_frame():
    lid._stream_finish.set("")
    frame = b'data: {"choices": [{"delta": {"content": "end"}, "finish_reason": "length"}]}'
    assert lid._parse_sse_delta(frame) == "end"
    assert lid._stream_finish.get() == "length"


def test_a_stream_frame_without_a_reason_leaves_the_last_one_alone():
    lid._stream_finish.set("length")
    assert lid._parse_sse_delta(b'data: {"choices": [{"delta": {"content": "x"}}]}') == "x"
    assert lid._stream_finish.get() == "length"


def test_the_native_stream_names_its_stop():
    lid._stream_finish.set("")
    lid._parse_ndjson_delta(b'{"message": {"content": ""}, "done": true, "done_reason": "length", "eval_count": 3}')
    assert lid._stream_finish.get() == "length"


def test_only_a_length_stop_is_a_cut_answer():
    cut = SimpleNamespace(metadata={"finish_reason": "length"})
    assert providers._output_cut_failure(cut, "jprime") == "jprime_content_failure:output_cut_at_token_limit"
    for fine in (SimpleNamespace(metadata={"finish_reason": "stop"}), SimpleNamespace(metadata={}),
                 SimpleNamespace(metadata=None), SimpleNamespace(), None):
        assert providers._output_cut_failure(fine, "jprime") is None


def test_a_measurement_reports_the_stop():
    class Client:
        async def complete(self, **_kw):
            return SimpleNamespace(text="{unfinished", finish_reason="length")

    reply = asyncio.run(th.measured_completion(Client(), "p", timeout_s=5.0))
    assert reply.text == "{unfinished" and reply.cut


def test_a_measurement_of_a_finished_answer_is_not_cut():
    class Client:
        async def complete(self, **_kw):
            return SimpleNamespace(text="{}", finish_reason="stop")

    assert not asyncio.run(th.measured_completion(Client(), "p", timeout_s=5.0)).cut


# ---------------------------------------------------------------- true tokens
def _fit(prompt, rebuild, count, ceiling):
    return asyncio.run(cb.fit_to_ceiling(prompt, rebuild, count, ceiling))


async def _tokens_at_three_chars(text):
    return len(text) // 3


def test_a_prompt_that_fits_is_never_rebuilt():
    async def rebuild():
        raise AssertionError("rebuilt a prompt that fits")

    assert _fit("x" * 30, rebuild, _tokens_at_three_chars, 10) == "x" * 30


def test_an_unknown_count_keeps_the_prompt():
    async def rebuild():
        raise AssertionError("rebuilt without a count")

    async def unknown(_text):
        return None

    assert _fit("x" * 300, rebuild, unknown, 10) == "x" * 300


def test_a_dense_prompt_is_rebuilt_at_its_measured_density():
    seen = []

    async def rebuild():
        seen.append(cb.prompt_chars_per_token())
        return "x" * int(10 * cb.prompt_chars_per_token())

    out = _fit("x" * 60, rebuild, _tokens_at_three_chars, 10)
    assert seen == [3.0] and len(out) // 3 <= 10
    assert cb.prompt_chars_per_token() == float(cb.chars_per_token())     # the scope closed


def test_later_rounds_tighten_by_what_the_last_one_missed():
    seen = []

    async def rebuild():
        seen.append(cb.prompt_chars_per_token())
        return "x" * int(12 * cb.prompt_chars_per_token())      # always a fifth over

    _fit("x" * 60, rebuild, _tokens_at_three_chars, 10)
    assert len(seen) > 1 and seen[1] < seen[0]


def test_a_prompt_that_cannot_shrink_returns_its_smallest_and_warns(caplog):
    async def rebuild():
        return "x" * 90

    with caplog.at_level("WARNING", logger="Ouroboros.ContextBudget"):
        assert _fit("x" * 60, rebuild, _tokens_at_three_chars, 10) == "x" * 60
    assert "ceiling" in caplog.text


def test_a_failing_rebuild_keeps_the_prompt():
    async def rebuild():
        raise OSError("disk")

    assert _fit("x" * 60, rebuild, _tokens_at_three_chars, 10) == "x" * 60


def test_the_snapshot_allowance_reads_the_measured_density(monkeypatch):
    monkeypatch.delenv("JARVIS_CODEGEN_MAX_FILE_CHARS", raising=False)
    monkeypatch.setattr(cb, "measured_ingest_ceiling_tokens", lambda endpoint=None: 1000)
    assert providers._snapshot_allowance_chars(100, False) == 1000 * cb.chars_per_token() - 100
    with cb.measured_density(3.0):
        assert providers._snapshot_allowance_chars(100, False) == 2900


def test_the_measured_density_crosses_to_a_builder_thread():
    async def go():
        with cb.measured_density(3.0):
            return await asyncio.to_thread(cb.prompt_chars_per_token)

    assert asyncio.run(go()) == 3.0


def test_an_unmeasured_lane_keeps_the_prompt_as_built(monkeypatch):
    monkeypatch.setattr(cb, "measured_ingest_ceiling_tokens", lambda endpoint=None: None)

    async def rebuild():
        raise AssertionError("rebuilt for an unmeasured lane")

    assert asyncio.run(providers._fit_codegen_prompt("x" * 900, rebuild)) == "x" * 900


def test_the_tokenize_client_never_raises():
    cfg = SimpleNamespace(base_url="http://127.0.0.1:9", model_name="m")
    assert asyncio.run(lid.count_prompt_tokens("abc", cfg=cfg)) is None


# ------------------------------------------------------------- bounded answers
@pytest.fixture
def clean_budget(monkeypatch):
    monkeypatch.delenv("JARVIS_LOCAL_OUTPUT_CAP_TOKENS", raising=False)
    monkeypatch.delenv("JARVIS_CONTEXT_OUTPUT_RESERVE_FRACTION", raising=False)
    monkeypatch.delenv("JARVIS_CONTEXT_INGEST_CEILING_TOKENS", raising=False)
    cb.reset_cache()
    yield
    cb.reset_cache()


def _prime(window):
    async def negotiate(_endpoint):
        return window
    return asyncio.run(cb.prime_budget("http://e", negotiate))


def test_the_cap_is_the_served_windows_output_reserve(clean_budget):
    _prime(32768)
    assert cb.output_cap_tokens("http://e") == 10922
    assert cb.output_cap_tokens("http://e") == cb.current_budget("http://e").output_reserve_tokens


def test_a_declared_window_needs_no_priming(clean_budget):
    assert cb.output_cap_tokens("http://unknown", 32768) == 10922


def test_no_window_means_no_cap_rather_than_a_floor(clean_budget):
    assert cb.output_cap_tokens("http://e") is None
    _prime(None)                 # a negotiation that answered nothing primes a floor
    assert cb.output_cap_tokens("http://e") is None


@pytest.mark.parametrize("raw,want", [("5000", 5000), ("0", None), ("-1", None), ("junk", 10922)])
def test_the_operator_sets_or_lifts_the_cap(clean_budget, monkeypatch, raw, want):
    _prime(32768)
    monkeypatch.setenv("JARVIS_LOCAL_OUTPUT_CAP_TOKENS", raw)
    assert cb.output_cap_tokens("http://e") == want


class _Reply:
    status = 200
    headers = {}

    def __init__(self, payload):
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def json(self, content_type=None):
        return self._payload

    async def text(self):
        import json as _json
        return _json.dumps(self._payload)

    async def read(self):
        import json as _json
        return _json.dumps(self._payload).encode()


def _client_seeing_bodies(bodies, finish="stop"):
    class Session:
        closed = False

        def post(self, _url, json=None, **_kw):
            bodies.append(json)
            return _Reply({"choices": [{"message": {"content": "{}"}, "finish_reason": finish}],
                           "usage": {"prompt_tokens": 3, "completion_tokens": 2}})

    cfg = lid.LocalConfig.from_env()
    cfg = lid._dc_replace(cfg, base_url="http://e", model_name="m", num_ctx=None)
    client = lid.LocalPrimeClient(cfg)
    client._session = Session()
    return client


def _cap_of(body):
    """The cap in either dialect: OpenAI max_tokens, or native options.num_predict."""
    return body.get("max_tokens", (body.get("options") or {}).get("num_predict"))


def _complete(client, **kw):
    return asyncio.run(client.complete(system="", user="u", prompt_tokens=1, stream=False,
                                       response_format=None, **kw))


def test_a_request_with_no_cap_carries_the_bound(clean_budget):
    _prime(32768)
    bodies = []
    _complete(_client_seeing_bodies(bodies))
    assert _cap_of(bodies[0]) == 10922


def test_a_callers_own_cap_is_left_alone(clean_budget):
    _prime(32768)
    bodies = []
    _complete(_client_seeing_bodies(bodies), max_tokens=16384)
    assert _cap_of(bodies[0]) == 16384


def test_with_no_known_window_the_request_stays_uncapped_and_warns_once(clean_budget, monkeypatch, caplog):
    monkeypatch.setattr(lid, "_uncapped_warned", False)
    bodies = []
    with caplog.at_level("WARNING"):
        client = _client_seeing_bodies(bodies)
        _complete(client)
        _complete(client)
    assert _cap_of(bodies[0]) is None
    assert sum("no served window known" in r.getMessage() for r in caplog.records) == 1


# ------------------------------------------------------------------ monitoring
@pytest.fixture
def ledger(monkeypatch):
    from backend.core.ouroboros.governance import reachability_ledger as rl
    book = rl.ReachabilityLedger(path=None)
    monkeypatch.setattr(rl, "_default", book)
    monkeypatch.delenv("JARVIS_REACHABILITY_FAILING_STREAK", raising=False)
    return book


def _ended(finish, tokens=10922):
    return lid.LocalCompletion(text="x", output_tokens=tokens, ttft_ms=1.0, total_ms=2.0,
                               prompt_tokens=20000, tokens_estimated=False, finish_reason=finish)


def _state(book):
    return book._states.get(lid.ANSWER_FINISHED_CAPABILITY)


def test_a_cut_answer_is_logged_and_counted(ledger, caplog):
    with caplog.at_level("WARNING"):
        asyncio.run(lid._note_answer_end(_ended("length"), model="m", max_tokens=10922))
    state = _state(ledger)
    assert (state.invoked, state.failed) == (1, 1)
    assert "cut at 10922 output tokens, prompt 20000, cap 10922, model m" in state.last_failure
    assert any("answer cut off" in r.getMessage() for r in caplog.records)
    assert ledger.health_report()["degraded"][0]["capability"] == lid.ANSWER_FINISHED_CAPABILITY


def test_consecutive_cuts_raise_the_health_alarm_and_a_finish_clears_it(ledger, caplog):
    with caplog.at_level("WARNING"):
        for _ in range(3):
            asyncio.run(lid._note_answer_end(_ended("length"), model="m", max_tokens=None))
        assert _state(ledger).failing
        assert any("HEALTH ALARM" in r.getMessage() for r in caplog.records)
        asyncio.run(lid._note_answer_end(_ended("stop"), model="m", max_tokens=None))
    assert not _state(ledger).failing
    assert any("RECOVERED" in r.getMessage() for r in caplog.records)


def test_an_engine_that_names_no_stop_says_nothing_either_way(ledger):
    asyncio.run(lid._note_answer_end(_ended(""), model="m", max_tokens=None))
    assert _state(ledger) is None


def test_every_real_completion_reaches_the_ledger(clean_budget, ledger):
    _complete(_client_seeing_bodies([], finish="length"))
    assert _state(ledger).failed == 1


def test_the_cut_report_names_the_cap_the_client_applied(clean_budget, ledger):
    _prime(32768)
    _complete(_client_seeing_bodies([], finish="length"))
    assert "cap 10922" in _state(ledger).last_failure


def test_a_finished_answer_keeps_the_capability_from_reading_inert(ledger):
    asyncio.run(lid._note_answer_end(_ended("stop", 800), model="m", max_tokens=10922))
    state = _state(ledger)
    assert state.effective == 1 and not state.inert


def test_a_broken_ledger_never_fails_a_generation(monkeypatch):
    from backend.core.ouroboros.governance import reachability_ledger as rl

    def boom():
        raise RuntimeError("no ledger")

    monkeypatch.setattr(rl, "default_ledger", boom)
    asyncio.run(lid._note_answer_end(_ended("length"), model="m", max_tokens=None))


def test_a_run_summary_counts_how_answers_ended():
    from backend.core.ouroboros.governance.observability import heldout_benchmark as hb

    def row(tid, finish, tokens):
        return hb.TaskResult(task_id=tid, gain=0.0, share=0.0, accepted=False,
                             finish_reason=finish, output_tokens=tokens)

    s = hb.summarize([row("a", "length", 10922), row("b", "stop", 800), row("c", "", 0)])
    assert (s["output_cut"], s["finish_unreported"], s["output_tokens_max"]) == (1, 1, 10922)


def test_a_measurement_reports_its_token_count():
    class Client:
        async def complete(self, **_kw):
            return SimpleNamespace(text="{}", finish_reason="stop", output_tokens=7)

    assert asyncio.run(th.measured_completion(Client(), "p", timeout_s=5.0)).output_tokens == 7
