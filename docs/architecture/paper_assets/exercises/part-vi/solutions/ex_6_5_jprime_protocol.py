"""Reference solution for Exercise 6.5 — J-Prime's protocol translation (§39.5 step 26)."""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

OPTION_MAP = {
    "temperature": "temperature", "top_p": "top_p", "top_k": "top_k", "min_p": "min_p",
    "typical_p": "typical_p", "repeat_penalty": "repeat_penalty", "repeat_last_n": "repeat_last_n",
    "presence_penalty": "presence_penalty", "frequency_penalty": "frequency_penalty",
    "seed": "seed", "stop": "stop", "mirostat": "mirostat", "mirostat_tau": "mirostat_tau",
    "mirostat_eta": "mirostat_eta",
}


def response_format(fmt: Any) -> Optional[Dict[str, Any]]:
    if not fmt:
        return None
    if fmt == "json":
        return {"type": "json_object"}
    if isinstance(fmt, dict):
        # strict: llama-server compiles the schema to a grammar, so a missing required field
        # cannot be sampled at all -- the point of sending O+V's full answer schema.
        return {"type": "json_schema", "json_schema": {"name": "response", "schema": fmt, "strict": True}}
    return None


def apply_options(out: Dict[str, Any], options: Dict[str, Any]) -> Optional[int]:
    num_ctx = None
    for k, v in (options or {}).items():
        if k == "num_ctx":
            try:
                num_ctx = int(v)
            except (TypeError, ValueError):
                pass
        elif k == "num_predict":
            if isinstance(v, (int, float)) and v > 0 and "max_tokens" not in out:
                out["max_tokens"] = int(v)
        elif k in OPTION_MAP and OPTION_MAP[k] not in out:
            out[OPTION_MAP[k]] = v
    return num_ctx


def apply_defaults(out: Dict[str, Any], defaults: Dict[str, Any]) -> None:
    for k, v in (defaults or {}).items():
        field = OPTION_MAP.get(k)
        if field and field not in out:
            out[field] = v


def convert_message(m: Dict[str, Any]) -> Dict[str, Any]:
    msg: Dict[str, Any] = {"role": m.get("role", "user")}
    content = m.get("content", "")
    images = m.get("images") or []
    if images:
        parts: List[Dict[str, Any]] = [{"type": "text", "text": content or ""}]
        for b64 in images:
            url = b64 if str(b64).startswith("data:") else f"data:image/png;base64,{b64}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        msg["content"] = parts
    else:
        msg["content"] = content
    if m.get("tool_calls"):
        calls = []
        for i, tc in enumerate(m["tool_calls"]):
            fn = tc.get("function") or {}
            args = fn.get("arguments", {})
            calls.append({"id": tc.get("id") or f"call_{i}", "type": "function",
                          "function": {"name": fn.get("name", ""),
                                       "arguments": args if isinstance(args, str) else json.dumps(args)}})
        msg["tool_calls"] = calls
    if m.get("role") == "tool":
        if m.get("tool_call_id"):
            msg["tool_call_id"] = m["tool_call_id"]
        if m.get("tool_name"):
            msg["name"] = m["tool_name"]
    return msg


def prepare_ollama_chat(body: Dict[str, Any], defaults: Dict[str, Any]
                        ) -> Tuple[Dict[str, Any], Optional[int], Any, bool]:
    stream = bool(body.get("stream", True))
    out: Dict[str, Any] = {
        "model": body.get("model", ""),
        "messages": [convert_message(x) for x in body.get("messages") or []],
        "stream": stream,
    }
    if body.get("tools"):
        out["tools"] = body["tools"]
    rf = response_format(body.get("format"))
    if rf:
        out["response_format"] = rf
    # Request options first, model defaults second: "not already set" makes the request win.
    num_ctx = apply_options(out, body.get("options") or {})
    apply_defaults(out, defaults)
    if stream:
        out["stream_options"] = {"include_usage": True}   # so the final frame carries usage
    return out, num_ctx, body.get("keep_alive"), stream


def parse_sse(buffer: bytes) -> Tuple[List[Optional[Dict[str, Any]]], bytes]:
    events: List[Optional[Dict[str, Any]]] = []
    # Find complete events by scanning forward; slicing once at the end keeps this linear.
    start = 0
    while True:
        end = buffer.find(b"\n\n", start)
        if end < 0:
            break
        for line in buffer[start:end].splitlines():
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                events.append(None)
            elif data:
                try:
                    events.append(json.loads(data))
                except ValueError:
                    continue
        start = end + 2
    return events, buffer[start:]


def _tool_calls(calls: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for c in calls or []:
        fn = c.get("function") or {}
        args = fn.get("arguments", "{}")
        try:
            args = json.loads(args) if isinstance(args, str) else args
        except ValueError:
            args = {"_raw": args}
        out.append({"function": {"name": fn.get("name", ""), "arguments": args}})
    return out


class StreamTranslator:
    def __init__(self, model: str) -> None:
        self.model = model
        self.usage: Dict[str, Any] = {}
        self.timings: Dict[str, Any] = {}
        self.finish: Optional[str] = None
        self._tool_acc: Dict[int, Dict[str, Any]] = {}

    def feed(self, frame: Dict[str, Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if frame.get("usage"):
            self.usage = frame["usage"]
        if frame.get("timings"):
            self.timings = frame["timings"]
        for ch in frame.get("choices") or []:
            if ch.get("finish_reason"):
                self.finish = ch["finish_reason"]
            delta = ch.get("delta") or {}
            # Tool calls arrive as fragments keyed by index; only the final chunk carries them.
            for tc in delta.get("tool_calls") or []:
                acc = self._tool_acc.setdefault(int(tc.get("index", 0)),
                                                {"function": {"name": "", "arguments": ""}})
                fn = tc.get("function") or {}
                acc["function"]["name"] += fn.get("name") or ""
                acc["function"]["arguments"] += fn.get("arguments") or ""
            piece = delta.get("content")
            if piece:
                out.append({"model": self.model,
                            "message": {"role": "assistant", "content": piece}, "done": False})
        return out

    def final(self, wall_s: float) -> Dict[str, Any]:
        ns = 1_000_000
        u, t = self.usage, self.timings
        body: Dict[str, Any] = {
            "model": self.model, "done": True, "done_reason": self.finish or "stop",
            "total_duration": int(wall_s * 1e9), "load_duration": 0,
            "prompt_eval_count": int(u.get("prompt_tokens") or t.get("prompt_n") or 0),
            "prompt_eval_duration": int(float(t.get("prompt_ms") or 0) * ns),
            "eval_count": int(u.get("completion_tokens") or t.get("predicted_n") or 0),
            "eval_duration": int(float(t.get("predicted_ms") or 0) * ns),
        }
        msg: Dict[str, Any] = {"role": "assistant", "content": ""}
        if self._tool_acc:
            msg["tool_calls"] = _tool_calls(self._tool_acc[i] for i in sorted(self._tool_acc))
        body["message"] = msg
        return body
