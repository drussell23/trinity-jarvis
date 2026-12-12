"""Tests for Exercise 6.5. Run: pytest docs/architecture/paper_assets/exercises/part-vi -k ex_6_5"""
from __future__ import annotations

import copy
import json
import random

import pytest

from _exlib import load

m = load("ex_6_5_jprime_protocol")

SCHEMA = {"type": "object", "required": ["schema_version", "candidates"],
          "properties": {"schema_version": {"const": "2b.1"}, "candidates": {"type": "array"}}}

OV_BODY = {
    "model": "qwen3-coder-30b", "messages": [{"role": "system", "content": "sys"},
                                             {"role": "user", "content": "fix it"}],
    "format": SCHEMA, "keep_alive": "5m",
    "options": {"num_ctx": 32768, "temperature": 0.2, "num_predict": 4096, "seed": 7,
                "num_gpu": 99, "draft_num_predict": 8},
}
DEFAULTS = {"temperature": 0.7, "top_k": 20, "repeat_penalty": 1.05, "stop": ["<|im_end|>"],
            "num_ctx": 4096, "mystery": 1}


@pytest.mark.parametrize("fmt, want", [
    (None, None), ("", None), ({}, None), ("yaml", None), (["x"], None),
    ("json", {"type": "json_object"}),
    (SCHEMA, {"type": "json_schema", "json_schema": {"name": "response", "schema": SCHEMA, "strict": True}}),
])
def test_response_format(fmt, want):
    assert m.response_format(fmt) == want


def test_prepare_an_ov_request():
    out, num_ctx, keep_alive, stream = m.prepare_ollama_chat(copy.deepcopy(OV_BODY), DEFAULTS)
    assert (num_ctx, keep_alive, stream) == (32768, "5m", True)
    assert out["response_format"]["json_schema"]["strict"] is True
    assert out["temperature"] == 0.2 and out["top_k"] == 20 and out["seed"] == 7   # request wins
    assert out["max_tokens"] == 4096 and out["stop"] == ["<|im_end|>"]
    assert out["stream_options"] == {"include_usage": True}
    for dropped in ("options", "keep_alive", "format", "num_ctx", "num_gpu", "draft_num_predict", "mystery"):
        assert dropped not in out
    assert out["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "fix it"}]


def test_options_edge_cases():
    out = {"max_tokens": 10}
    assert m.apply_options(out, {"num_ctx": "8192", "num_predict": 99, "top_p": 0.9}) == 8192
    assert out == {"max_tokens": 10, "top_p": 0.9}
    out = {}
    assert m.apply_options(out, {"num_ctx": "lots", "num_predict": 0}) is None and out == {}
    out = {}
    m.apply_options(out, {"num_predict": 512.7, "num_ctx": 1024})
    assert out == {"max_tokens": 512}
    out = {"top_k": 1}
    m.apply_defaults(out, {"top_k": 40, "min_p": 0.05, "num_ctx": 2048})
    assert out == {"top_k": 1, "min_p": 0.05}


def test_not_streaming_and_tools():
    body = {"model": "x", "stream": False, "messages": [], "tools": [{"type": "function"}]}
    out, _, _, stream = m.prepare_ollama_chat(body, {})
    assert stream is False and "stream_options" not in out and out["tools"] == [{"type": "function"}]


def test_convert_message():
    assert m.convert_message({}) == {"role": "user", "content": ""}
    img = m.convert_message({"role": "user", "content": "see", "images": ["QUJD", "data:image/jpeg;base64,Zg=="]})
    assert img["content"] == [
        {"type": "text", "text": "see"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,Zg=="}}]
    tc = m.convert_message({"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "read_file", "arguments": {"path": "a.py"}}},
        {"id": "c9", "function": {"name": "bash", "arguments": "{\"cmd\": \"ls\"}"}}]})
    assert tc["tool_calls"] == [
        {"id": "call_0", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.py"}'}},
        {"id": "c9", "type": "function", "function": {"name": "bash", "arguments": '{"cmd": "ls"}'}}]
    tool = m.convert_message({"role": "tool", "content": "ok", "tool_call_id": "c9", "tool_name": "bash"})
    assert tool == {"role": "tool", "content": "ok", "tool_call_id": "c9", "name": "bash"}


def sse(events) -> bytes:
    parts = []
    for e in events:
        if e is None:
            parts.append(b"data: [DONE]\n\n")
        else:
            parts.append(b"data: " + json.dumps(e).encode() + b"\n\n")
    return b"".join(parts)


def test_parse_sse_whole():
    buf = (b": keep-alive\n\n" + b'data:{"a":1}\n\n' + b"data: not-json\n\n" + b"event: x\ndata: {\"b\":2}\n\n"
           + b"data: [DONE]\n\n" + b'data: {"c"')
    events, rest = m.parse_sse(buf)
    assert events == [{"a": 1}, {"b": 2}, None] and rest == b'data: {"c"'
    assert m.parse_sse(b"") == ([], b"")


def test_parse_sse_is_chunking_invariant():
    rng = random.Random(65)
    for _ in range(200):
        evs = [{"i": i, "s": "x" * rng.randint(0, 5)} for i in range(rng.randint(0, 8))] + [None]
        stream = sse(evs)
        cuts = sorted(rng.sample(range(len(stream) + 1), k=min(6, len(stream) + 1)))
        got, buf, prev = [], b"", 0
        for c in cuts + [len(stream)]:
            buf += stream[prev:c]
            prev = c
            e, buf = m.parse_sse(buf)
            got += e
        assert got == evs and buf == b""


def frames():
    return [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]},
        {"choices": [{"index": 0, "delta": {"content": "{\"schema"}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 1, "function": {"name": "bash", "arguments": "{\"cmd\""}},
            {"index": 0, "function": {"name": "read_", "arguments": "{\"pa"}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"name": "file", "arguments": "th\": \"a.py\"}"}},
            {"index": 1, "function": {"arguments": ": \"ls\"}"}}]}}]},
        {"choices": [{"index": 0, "delta": {"content": "_version\"}"}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 20},
         "timings": {"prompt_ms": 12.5, "predicted_ms": 200.0, "prompt_n": 999}},
    ]


def test_translator_streams_content_and_accumulates_tools():
    tr = m.StreamTranslator("qwen")
    chunks = [c for f in frames() for c in tr.feed(f)]
    assert [c["message"]["content"] for c in chunks] == ["{\"schema", "_version\"}"]
    assert all(c == {"model": "qwen", "message": {"role": "assistant", "content": c["message"]["content"]},
                     "done": False} for c in chunks)
    fin = tr.final(1.5)
    assert fin["done"] is True and fin["done_reason"] == "tool_calls"
    assert fin["message"]["tool_calls"] == [
        {"function": {"name": "read_file", "arguments": {"path": "a.py"}}},
        {"function": {"name": "bash", "arguments": {"cmd": "ls"}}}]
    assert (fin["prompt_eval_count"], fin["eval_count"]) == (1000, 20)
    assert (fin["prompt_eval_duration"], fin["eval_duration"]) == (12_500_000, 200_000_000)
    assert fin["total_duration"] == 1_500_000_000 and fin["load_duration"] == 0


def test_translator_edge_cases():
    tr = m.StreamTranslator("m")
    tr.feed({"choices": [{"delta": {"tool_calls": [{"function": {"name": "x", "arguments": "{bad"}}]}}]})
    fin = tr.final(0.0)
    assert fin["done_reason"] == "stop"
    assert fin["message"]["tool_calls"] == [{"function": {"name": "x", "arguments": {"_raw": "{bad"}}}]
    tr2 = m.StreamTranslator("m")
    tr2.feed({"timings": {"prompt_n": 7, "predicted_n": 3}})
    fin2 = tr2.final(0.25)
    assert (fin2["prompt_eval_count"], fin2["eval_count"], fin2["eval_duration"]) == (7, 3, 0)
    assert "tool_calls" not in fin2["message"]


def random_body(rng: random.Random) -> dict:
    opts = {k: rng.choice([0.1, 3, "7", None]) for k in rng.sample(
        list(m.OPTION_MAP) + ["num_ctx", "num_predict", "num_gpu", "keep_alive"], k=rng.randint(0, 6))}
    body = {"model": rng.choice(["", "jarvis-prime", "q"]),
            "messages": [{"role": rng.choice(["user", "assistant", "tool", "system"]),
                          "content": rng.choice(["", "hi"]),
                          **({"images": ["QQ=="]} if rng.random() < 0.2 else {}),
                          **({"tool_calls": [{"function": {"name": "f", "arguments": {"a": 1}}}]}
                             if rng.random() < 0.2 else {}),
                          **({"tool_call_id": "t1", "tool_name": "f"} if rng.random() < 0.3 else {})}
                         for _ in range(rng.randint(0, 3))],
            "format": rng.choice([None, "json", SCHEMA, "other"]), "options": opts}
    if rng.random() < 0.5:
        body["stream"] = rng.choice([True, False, 0, 1])
    if rng.random() < 0.5:
        body["keep_alive"] = rng.choice([0, "5m", -1])
    if rng.random() < 0.3:
        body["tools"] = [{"type": "function", "function": {"name": "f"}}]
    return body


@pytest.mark.oracle
def test_agrees_with_the_jprime_engine():
    p = pytest.importorskip("jarvis_prime.engine.protocol")
    assert p._OPTION_MAP == m.OPTION_MAP
    rng = random.Random(4065)
    for _ in range(400):
        body = random_body(rng)
        defaults = {k: rng.choice([1, 0.5, ["s"]]) for k in rng.sample(list(m.OPTION_MAP) + ["x"], k=3)}
        assert p.prepare_ollama_chat(copy.deepcopy(body), defaults) == \
            m.prepare_ollama_chat(copy.deepcopy(body), defaults)
    for _ in range(100):
        stream = sse([{"i": i} for i in range(rng.randint(0, 5))] + [None]) + b'data: {"tail"'
        k = rng.randint(0, len(stream))
        assert p.parse_sse(stream[:k]) == m.parse_sse(stream[:k])
    real, mine = p.OllamaStreamTranslator("qwen", "chat"), m.StreamTranslator("qwen")
    for f in frames():
        lines = [json.loads(x) for x in real.feed(f)]
        for x in lines:
            x.pop("created_at")
        assert lines == mine.feed(f)
    want = json.loads(real.final())
    got = mine.final(0.0)
    for x in (want, got):
        x.pop("created_at", None)
        x.pop("total_duration")
    assert want == got
