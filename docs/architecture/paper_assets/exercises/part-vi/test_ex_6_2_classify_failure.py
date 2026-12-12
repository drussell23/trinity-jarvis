"""Tests for Exercise 6.2. Run: pytest docs/architecture/paper_assets/exercises/part-vi -k ex_6_2"""
from __future__ import annotations

import asyncio
import random

import pytest

from _exlib import load

m = load("ex_6_2_classify_failure")


def named(name: str, base: type = Exception, **attrs):
    """An exception class with the SDK's class name, as the classifier matches by name."""
    return type(name, (base,), dict(attrs))


def chain(*layers: BaseException, link: str = "__cause__") -> BaseException:
    """layers[0] is outermost; each layer's ``link`` points at the next."""
    for outer, inner in zip(layers, layers[1:]):
        setattr(outer, link, inner)
    return layers[0]


def dw_error(status: int, text: str = "dw failed") -> BaseException:
    e = named("DoublewordInfraError")(text)
    e.status_code = status
    return e


CASES = [
    (asyncio.TimeoutError(), "TIMEOUT"),
    (ConnectionRefusedError("nope"), "CONNECTION_ERROR"),
    (dw_error(429), "RATE_LIMITED"),
    (dw_error(503), "SERVER_ERROR"),
    (dw_error(0, "doubleword_budget_exhausted_op:0.1100"), "TIMEOUT"),
    (RuntimeError("HTTP 502 bad gateway"), "SERVER_ERROR"),
    (TypeError("generate() got an unexpected keyword"), "RATE_LIMITED"),   # "rate" wins first
    (TypeError("unexpected keyword argument 'model_id'"), "LOCAL_DEFECT"),
    (RuntimeError("tool_loop_budget_exceeded: 155000"), "CONTEXT_OVERFLOW"),
    (RuntimeError("diff_apply_failed: hunk 2"), "CONTENT_FAILURE"),
    (RuntimeError("Stale_Diff detected"), "CONTENT_FAILURE"),               # case-insensitive
    (RuntimeError("failed to generate candidates"), "RATE_LIMITED"),        # the substring trap
    (ConnectionError("could not generate"), "RATE_LIMITED"),                # before isinstance
    (RuntimeError("prompt was 1500 tokens"), "SERVER_ERROR"),               # "500" in "1500"
    (KeyError("choices"), "TIMEOUT"),                                       # deliberately not ours
    (asyncio.CancelledError(), "TIMEOUT"),
    (named("CircuitBreakerOpen")("open"), "RATE_LIMITED"),
    (named("TemporalBudgetShedError")("x"), "TEMPORAL_SHED"),
    (RuntimeError("temporal_load_shed: batch_chokepoint_rt_exhausted"), "TEMPORAL_SHED"),
    (named("ServerDisconnectedError")("bye"), "CONNECTION_ERROR"),
    (named("StreamRuptureError")("provider_stream_rupture:doubleword:phase=ttft"),
     "TRANSIENT_TRANSPORT"),
]


@pytest.mark.parametrize("exc, mode", CASES, ids=[f"{type(e).__name__}-{mo}" for e, mo in CASES])
def test_single_exceptions(exc, mode):
    assert m.classify(exc) == mode


def test_client_response_error_status():
    e = named("ClientResponseError")("bad")
    e.status = 502
    assert m.classify(e) == "SERVER_ERROR"
    e.status = 429
    assert m.classify(e) == "RATE_LIMITED"


def test_wrapped_transport_flap_gets_the_short_profile():
    outer = named("APIConnectionError")("Connection error.")
    inner = named("RemoteProtocolError")("Server disconnected without sending a response.")
    assert m.classify(chain(outer, inner)) == "TRANSIENT_TRANSPORT"
    assert m.classify(outer.__class__("Connection error.")) == "CONNECTION_ERROR"


def test_inner_layer_beats_outer_timeout():
    e = chain(asyncio.TimeoutError(), RuntimeError("wrapper"), ConnectionRefusedError("x"),
              link="__context__")
    assert m.classify(e) == "CONNECTION_ERROR"


def test_local_defect_only_after_provider_readings():
    assert m.classify(chain(AttributeError("x"), RuntimeError("HTTP 503"))) == "SERVER_ERROR"
    assert m.classify(chain(RuntimeError("opaque"), NameError("y"))) == "LOCAL_DEFECT"


def test_cause_preferred_over_context():
    a, b, c = RuntimeError("outer"), RuntimeError("cause 502"), ConnectionRefusedError("ctx")
    a.__cause__, a.__context__ = b, c
    assert m.walk_chain(a) == (a, b)
    assert m.classify(a) == "SERVER_ERROR"


def test_suppressed_context_is_still_walked():
    try:
        try:
            raise ConnectionRefusedError("inner")
        except ConnectionRefusedError:
            raise RuntimeError("outer") from None
    except RuntimeError as e:
        assert e.__suppress_context__ and m.classify(e) == "CONNECTION_ERROR"


def test_cycle_and_depth_limit():
    a, b = RuntimeError("a"), RuntimeError("b")
    a.__cause__, b.__cause__ = b, a
    assert m.walk_chain(a) == (a, b)
    layers = [RuntimeError(f"layer {i}") for i in range(12)]
    layers[-1] = ConnectionRefusedError("deep")
    e = chain(*layers)
    assert len(m.walk_chain(e)) == 8
    assert m.classify(e) == "TIMEOUT"                 # the connection error is layer 12, not seen
    assert m.walk_chain(e, max_depth=12)[-1] is layers[-1]


LAYER_MAKERS = [
    lambda: RuntimeError("opaque"), lambda: asyncio.TimeoutError(),
    lambda: ConnectionResetError("reset"), lambda: RuntimeError("HTTP 503"),
    lambda: RuntimeError("generate failed"), lambda: TypeError("bad arg"),
    lambda: named("RemoteProtocolError")("x"), lambda: dw_error(429), lambda: dw_error(0),
    lambda: KeyError("k"), lambda: RuntimeError("tool_loop_context_overflow"),
]


def random_chain(rng: random.Random) -> BaseException:
    layers = [rng.choice(LAYER_MAKERS)() for _ in range(rng.randint(1, 11))]
    for outer, inner in zip(layers, layers[1:]):
        setattr(outer, rng.choice(["__cause__", "__context__"]), inner)
    return layers[0]


def test_properties_on_random_chains():
    rng = random.Random(62)
    for _ in range(500):
        e = random_chain(rng)
        walked = m.walk_chain(e)
        assert walked[0] is e and len(walked) <= 8
        mode = m.classify(e)
        names = [type(x).__name__ for x in walked]
        if "RemoteProtocolError" in names:
            assert mode == "TRANSIENT_TRANSPORT"
        else:
            first = next((m.classify_single(x) for x in walked
                          if m.classify_single(x) != "TIMEOUT"), None)
            assert mode == (first or ("LOCAL_DEFECT" if any(isinstance(x, TypeError) for x in walked)
                                      else "TIMEOUT"))


@pytest.mark.oracle
def test_agrees_with_the_real_classifier(monkeypatch):
    cg = pytest.importorskip("backend.core.ouroboros.governance.candidate_generator")
    monkeypatch.delenv("JARVIS_LOCAL_DEFECT_CLASSIFICATION_ENABLED", raising=False)
    assert cg._CONTENT_FAILURE_PATTERNS == m.CONTENT_FAILURE_PATTERNS
    assert cg._TRANSIENT_TRANSPORT_NAMES == m.TRANSIENT_TRANSPORT_NAMES
    assert cg._LOCAL_DEFECT_TYPES == m.LOCAL_DEFECT_TYPES
    real = cg.FailbackStateMachine.classify_exception
    for exc, _ in CASES:
        if type(exc).__name__ in m.STREAM_RUPTURE_NAMES:
            continue                       # the real code matches its own class, not the name
        assert real(exc).name == m.classify(exc)
    rng = random.Random(4062)
    for _ in range(500):
        e = random_chain(rng)
        assert real(e).name == m.classify(e)
        assert tuple(cg._walk_exception_chain(e)) == m.walk_chain(e)
