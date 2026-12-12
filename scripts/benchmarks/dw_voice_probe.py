#!/usr/bin/env python3
"""Paid measurement probe: which DoubleWord models can be JARVIS's fast voice brain and its agentic brain?

Run from anywhere; the repo root is found from this file's location:

    python3 scripts/benchmarks/dw_voice_probe.py            # free: lists the catalog and the plan, no paid call
    python3 scripts/benchmarks/dw_voice_probe.py --yes      # paid: runs the plan (cost estimate printed first)

What it measures, per model, over several interleaved trials (realtime lane, streaming SSE):
  * fast role  - a spoken-style turn: time to headers, first chunk, first thinking, first answer token, first
                 *speakable sentence* (cut by JARVIS's own SentenceSplitter), end; with thinking left on and
                 with ``reasoning_effort: "none"`` (DoubleWord's documented switch); output tokens/s.
  * deep role  - an agentic turn with tool schemas: does a tool call arrive, how soon, do the arguments
                 stream, are they valid JSON, and how long the model thinks first.
  * cancel     - barge-in: the stream is closed as soon as the first output (thinking, answer or tool call)
                 arrives; records how
                 long the close took and the request id headers, so the bill for a cut stream can be checked
                 in the DoubleWord console (the docs do not say whether a cancelled stream is billed).

Shared code, not copies: SSE deltas are split by O+V's ``reasoning_stream.split_delta`` (every thinking field
DoubleWord uses) and sentences by ``speech_segments.SentenceSplitter``; the key comes from
``DOUBLEWORD_API_KEY`` or O+V's allowlisted credential loader. The key is never printed. Nothing is written
under .jarvis; results go to --out (default .ouroboros/benchmarks/dw_voice_probe_<UTC timestamp>/, the
diagnostics directory dw_sse_smoke.py uses, which git ignores).
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence

REPO = Path(__file__).resolve().parents[2]  # the jarvis repo root, wherever the script is run from

# Role preferences: substrings matched (case-insensitive, punctuation-insensitive) against the LIVE /models
# ids, in order. Taken from DoubleWord's public catalog as read on 2026-11-08;
# override with --fast / --deep or DW_PROBE_FAST / DW_PROBE_DEEP (comma-separated).
DEFAULT_PREFS = {
    "fast": "deepseek-v4.1-flash,glm-5.3-flash,qwen3.5-35b-a3b",
    "deep": "glm-5.3,kimi-k3.1-pro,kimi-k3,deepseek-v4.1-pro,qwen3.5-397b",
}

FAST_SYSTEM = (
    "You are JARVIS, a spoken voice assistant. Your reply is read aloud. Answer in one or two short, "
    "natural sentences. No markdown, no lists."
)
FAST_TURNS = [
    "Hey JARVIS, what's a good way to wind down after a long day of coding?",
    "Quick one: how many minutes are there in three and a half hours?",
    "Remind me, what's the difference between a process and a thread?",
]
DEEP_SYSTEM = (
    "You are JARVIS's planning brain. Use the tools to act. Call a tool when the request needs one; "
    "do not invent results."
)
DEEP_TURNS = [
    "Check my calendar for tomorrow afternoon, and if I'm free at 3 pm, email Sam that I can meet then.",
    "Find the latest test failures in the jarvis repo and summarise which module they come from.",
]
TOOLS = [
    {"type": "function", "function": {
        "name": "calendar_search", "description": "List calendar events in a time range.",
        "parameters": {"type": "object", "properties": {
            "start": {"type": "string", "description": "ISO 8601 start"},
            "end": {"type": "string", "description": "ISO 8601 end"}}, "required": ["start", "end"]}}},
    {"type": "function", "function": {
        "name": "send_email", "description": "Send an email on the user's behalf.",
        "parameters": {"type": "object", "properties": {
            "to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}},
            "required": ["to", "body"]}}},
    {"type": "function", "function": {
        "name": "run_shell", "description": "Run a read-only shell command in the repo.",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                       "required": ["command"]}}},
]


# --------------------------------------------------------------------------- shared repo code (no copies)

def _load(name: str, rel: str):
    """Load one repo module by path, without importing its (heavy) package __init__."""
    path = REPO / rel
    if not path.exists():
        sys.exit(f"{rel} not found under {REPO}; keep this script in the jarvis repo's scripts/benchmarks/")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses look the module up while it runs
    spec.loader.exec_module(mod)
    return mod


RS = _load("ov_reasoning_stream", "backend/core/ouroboros/governance/reasoning_stream.py")
SS = _load("ov_speech_segments", "backend/core/speech_segments.py")


CRED_NAMES = ("DOUBLEWORD_API_KEY", "DOUBLEWORD_BASE_URL")
CRED_SOURCES: Dict[str, str] = {}  # name -> "shell" | ".env" | "default"; values are never kept here


def get_key() -> str:
    """The key, through O+V's credential loader for EVERY name: an exported value wins, and a missing one
    (often DOUBLEWORD_BASE_URL - keys are region-bound) still comes from .env. The loader never logs values;
    its conflict report holds redacted fingerprints only, and is printed so a stale shell export is visible."""
    cred = _load("ov_cred_loader", "backend/core/ouroboros/aegis/credential_env_loader.py")
    rep = cred.load_provider_credentials(allowlist=CRED_NAMES, dotenv_path=str(REPO / ".env"))
    for name in CRED_NAMES:
        CRED_SOURCES[name] = ("shell" if name in rep.already_present
                              else ".env" if name in rep.loaded else "default")
    print("credentials: " + ", ".join(f"{n} from {s}" for n, s in CRED_SOURCES.items())
          + ("" if rep.dotenv_present else f" (no .env at {REPO / '.env'})"))
    if rep.error:
        print(f"credential loader: {rep.error}")
    for name, fp in (rep.conflicts or {}).items():
        print(f"WARNING: {name} exported in this shell differs from .env ({fp}); the shell value is used. "
              f"Run with `env -u {name}` to use .env.")
    key = os.environ.get("DOUBLEWORD_API_KEY", "").strip()
    if not key:
        sys.exit("DOUBLEWORD_API_KEY not found in the environment or .env")
    return key


def auth_hint(status: int) -> str:
    """What to check after an auth failure, from where each credential came from (no values)."""
    if status not in (401, 403):
        return ""
    return (f"\nhint: the key came from {CRED_SOURCES.get('DOUBLEWORD_API_KEY')}, the base URL from "
            f"{CRED_SOURCES.get('DOUBLEWORD_BASE_URL')}. DoubleWord keys are region-bound: the base URL must be "
            f"the regional endpoint the key was created in (shown in the DoubleWord console).")


def base_url() -> str:
    base = os.environ.get("DOUBLEWORD_BASE_URL", "https://api.doubleword.ai/v1").rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


# --------------------------------------------------------------------------- measurement

@dataclass
class Trial:
    model: str
    role: str
    variant: str
    trial: int
    status: Optional[int] = None
    error: Optional[str] = None
    request_ids: Dict[str, str] = field(default_factory=dict)
    t: Dict[str, float] = field(default_factory=dict)  # seconds from request start
    chunks: int = 0
    max_gap_s: Optional[float] = None
    finish_reason: Optional[str] = None
    usage: Optional[Dict[str, Any]] = None
    answer_chars: int = 0
    thinking_chars: int = 0
    first_sentence: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    tool_args_valid_json: Optional[bool] = None
    tool_arg_chunks: int = 0
    cancelled: bool = False
    close_s: Optional[float] = None

    @property
    def tokens_per_s(self) -> Optional[float]:
        out = (self.usage or {}).get("completion_tokens")
        start, end = self.t.get("first_chunk"), self.t.get("end")
        if not out or start is None or end is None or end <= start:
            return None
        return round(out / (end - start), 1)


def _norm(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


def resolve(models: Sequence[str], prefs: Sequence[str], limit: int) -> List[str]:
    """First *limit* live ids matching the preference list, in preference order (no duplicates).
    A preference matches an id whose normalised form contains it; among several, the shortest id
    (the plainest variant) wins, so 'glm-5.3' does not pick 'glm-5.3-flash'."""
    picked: List[str] = []
    for pref in prefs:
        p = _norm(pref)
        hits = sorted((m for m in models if p and p in _norm(m) and m not in picked), key=len)
        if hits:
            picked.append(hits[0])
        if len(picked) >= limit:
            break
    return picked


async def _sse(resp) -> AsyncIterator[Dict[str, Any]]:
    """Parsed SSE events from an aiohttp response; tolerant of comments, keep-alives and split lines."""
    buf = b""
    async for piece in resp.content.iter_any():
        buf += piece
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            text = line.decode("utf-8", "replace").strip()
            if not text.startswith("data:"):
                continue
            data = text[5:].strip()
            if data == "[DONE]":
                return
            try:
                yield json.loads(data)
            except json.JSONDecodeError:
                continue


async def run_trial(session, key: str, tr: Trial, body: Dict[str, Any], timeout_s: float,
                    cancel_on_first_output: bool) -> Trial:
    import aiohttp

    t0 = time.monotonic()
    last: Optional[float] = None
    content: List[str] = []
    thinking_n = 0
    tool_args: Dict[int, List[str]] = {}
    tool_names: Dict[int, str] = {}
    queue: asyncio.Queue = asyncio.Queue()

    async def sentences_feed() -> AsyncIterator[str]:
        while True:
            tok = await queue.get()
            if tok is None:
                return
            yield tok

    async def first_sentence() -> None:
        async for sent in SS.SentenceSplitter().split(sentences_feed()):
            tr.t.setdefault("first_sentence", time.monotonic() - t0)
            tr.first_sentence = sent[:160]
            break
        while (await queue.get()) is not None:  # drain so the producer never blocks
            pass

    splitter = asyncio.create_task(first_sentence())
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
               "Accept": "text/event-stream", "User-Agent": "jarvis-voice-probe/1"}
    try:
        async with session.post(f"{base_url()}/chat/completions", json=body, headers=headers,
                                timeout=aiohttp.ClientTimeout(total=timeout_s)) as resp:
            tr.status = resp.status
            tr.t["headers"] = time.monotonic() - t0
            tr.request_ids = {k: v for k, v in resp.headers.items()
                              if "id" in k.lower() and "auth" not in k.lower()}
            if resp.status != 200:
                tr.error = f"HTTP {resp.status}: {(await resp.text())[:400]}"
                return tr
            async for ev in _sse(resp):
                now = time.monotonic() - t0
                tr.t.setdefault("first_chunk", now)
                if last is not None:
                    tr.max_gap_s = max(tr.max_gap_s or 0.0, now - last)
                last = now
                tr.chunks += 1
                if ev.get("usage"):
                    tr.usage = ev["usage"]
                for ch in ev.get("choices") or []:
                    tr.finish_reason = ch.get("finish_reason") or tr.finish_reason
                delta = RS.delta_of(ev)
                parts = RS.split_delta(delta)
                if parts.reasoning:
                    tr.t.setdefault("first_thinking", now)
                    thinking_n += len(parts.reasoning)
                if parts.content:
                    tr.t.setdefault("first_content", now)
                    content.append(parts.content)
                    queue.put_nowait(parts.content)
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index", 0) or 0)
                    fn = tc.get("function") or {}
                    tr.t.setdefault("first_tool_call", now)
                    if fn.get("name"):
                        tool_names[idx] = fn["name"]
                    if fn.get("arguments"):
                        tool_args.setdefault(idx, []).append(fn["arguments"])
                        tr.tool_arg_chunks += 1
                if cancel_on_first_output and (parts.content or parts.reasoning or delta.get("tool_calls")):
                    tr.cancelled = True
                    c0 = time.monotonic()
                    resp.close()  # barge-in: drop the connection mid-generation
                    tr.close_s = round(time.monotonic() - c0, 4)
                    break
    except asyncio.TimeoutError:
        tr.error = f"timeout after {timeout_s:.0f}s"
    except aiohttp.ClientError as e:
        tr.error = f"{type(e).__name__}: {e}"
    finally:
        tr.t.setdefault("end", time.monotonic() - t0)
        queue.put_nowait(None)
        try:
            await asyncio.wait_for(splitter, timeout=5)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            splitter.cancel()
        tr.t = {k: round(v, 3) for k, v in tr.t.items()}
        tr.max_gap_s = None if tr.max_gap_s is None else round(tr.max_gap_s, 3)
        tr.answer_chars = len("".join(content))
        tr.thinking_chars = thinking_n
        for idx in sorted(set(tool_names) | set(tool_args)):
            raw = "".join(tool_args.get(idx, []))
            try:
                json.loads(raw or "{}")
                ok = True
            except json.JSONDecodeError:
                ok = False
            tr.tool_calls.append({"name": tool_names.get(idx, "?"), "args_chars": len(raw), "valid_json": ok})
            tr.tool_args_valid_json = ok if tr.tool_args_valid_json is None else (tr.tool_args_valid_json and ok)
    return tr


def body_for(model: str, role: str, variant: str, trial: int, args) -> Dict[str, Any]:
    if role == "fast":
        msgs = [{"role": "system", "content": FAST_SYSTEM},
                {"role": "user", "content": FAST_TURNS[trial % len(FAST_TURNS)]}]
        body: Dict[str, Any] = {"model": model, "messages": msgs, "max_tokens": args.fast_max_tokens}
        if variant == "thinking-off":
            body["reasoning_effort"] = "none"
    else:
        msgs = [{"role": "system", "content": DEEP_SYSTEM},
                {"role": "user", "content": DEEP_TURNS[trial % len(DEEP_TURNS)]}]
        body = {"model": model, "messages": msgs, "max_tokens": args.deep_max_tokens,
                "tools": TOOLS, "tool_choice": "auto"}
    body.update({"stream": True, "stream_options": {"include_usage": True}})
    return body


def pct(vals: List[float], q: float) -> Optional[float]:
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    k = max(0, min(len(vals) - 1, round(q * (len(vals) - 1))))
    return round(vals[k], 3)


def summarise(trials: List[Trial]) -> List[Dict[str, Any]]:
    groups: Dict[tuple, List[Trial]] = {}
    for tr in trials:
        groups.setdefault((tr.role, tr.model, tr.variant), []).append(tr)
    rows = []
    for (role, model, variant), ts in sorted(groups.items()):
        ok = [t for t in ts if not t.error]
        row: Dict[str, Any] = {"role": role, "model": model, "variant": variant,
                               "trials": len(ts), "errors": len(ts) - len(ok)}
        for mark in ("headers", "first_chunk", "first_thinking", "first_content", "first_sentence",
                     "first_tool_call", "end"):
            vals = [t.t[mark] for t in ok if mark in t.t]
            if vals:
                row[f"{mark}_p50"] = pct(vals, 0.5)
                row[f"{mark}_p90"] = pct(vals, 0.9)
        tps = [t.tokens_per_s for t in ok if t.tokens_per_s]
        row["tokens_per_s_p50"] = pct(tps, 0.5)
        row["thought"] = sum(1 for t in ok if t.thinking_chars) if ok else 0
        if role == "deep" and variant != "cancel":
            row["tool_call_rate"] = round(sum(1 for t in ok if t.tool_calls) / len(ok), 2) if ok else None
            row["tool_args_valid"] = all(t.tool_args_valid_json for t in ok if t.tool_calls) if ok else None
            row["tool_args_streamed"] = any(t.tool_arg_chunks > 1 for t in ok)
        if variant == "cancel":
            row["close_s_max"] = max((t.close_s or 0) for t in ok) if ok else None
        row["first_error"] = next((t.error for t in ts if t.error), None)
        rows.append(row)
    return rows


async def main_async(args) -> None:
    import aiohttp

    key = get_key()
    print(f"base URL: {base_url()} ({'DOUBLEWORD_BASE_URL' if os.environ.get('DOUBLEWORD_BASE_URL') else 'default'})")
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(f"{base_url()}/models", headers={"Authorization": f"Bearer {key}"},
                                   timeout=aiohttp.ClientTimeout(total=60)) as r:
                if r.status != 200:
                    sys.exit(f"/models failed: HTTP {r.status} {(await r.text())[:300]}{auth_hint(r.status)}")
                catalog = (await r.json(content_type=None)).get("data", [])
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            sys.exit(f"/models failed at {base_url()}: {type(e).__name__}: {e}")
        ids = [m.get("id", "") for m in catalog if m.get("id")]
        print(f"catalog: {len(ids)} models")
        for m in sorted(ids):
            print(f"  {m}")

        prefs = {role: [p.strip() for p in (getattr(args, role) or os.environ.get(f"DW_PROBE_{role.upper()}")
                                             or DEFAULT_PREFS[role]).split(",") if p.strip()]
                 for role in ("fast", "deep")}
        chosen = {role: resolve(ids, prefs[role], args.per_role) for role in prefs}
        plan: List[tuple] = []  # (role, model, variant, trial, cancel)
        for t in range(args.trials):  # interleave models so drift over time hits all of them alike
            for m in chosen["fast"]:
                plan.append(("fast", m, "thinking-on", t, False))
                plan.append(("fast", m, "thinking-off", t, False))
            for m in chosen["deep"]:
                plan.append(("deep", m, "tools", t, False))
        for m in chosen["fast"] + chosen["deep"]:
            role = "fast" if m in chosen["fast"] else "deep"
            plan.append((role, m, "cancel", 0, True))

        out_tok = sum(args.fast_max_tokens if r == "fast" else args.deep_max_tokens for r, *_ in plan)
        print(f"\nfast role -> {chosen['fast'] or 'NONE MATCHED'}")
        print(f"deep role -> {chosen['deep'] or 'NONE MATCHED'}")
        print(f"plan: {len(plan)} streaming requests, at most {out_tok:,} output tokens in total "
              f"(fast cap {args.fast_max_tokens}, deep cap {args.deep_max_tokens}; prompts are ~100-250 tokens). "
              f"At the research's realtime prices (<= $15 per million output tokens) that bounds the run "
              f"under ${out_tok * 15 / 1e6:.2f}.")
        if not (chosen["fast"] or chosen["deep"]):
            sys.exit("no model matched; pass --fast/--deep with ids from the catalog above")
        if not args.yes:
            print("\ndry run: no paid request sent. Re-run with --yes to measure.")
            return

        out = Path(args.out).expanduser() if args.out else (
            REPO / ".ouroboros" / "benchmarks" / time.strftime("dw_voice_probe_%Y%m%dT%H%M%SZ", time.gmtime()))
        out.mkdir(parents=True, exist_ok=True)
        trials: List[Trial] = []
        for i, (role, model, variant, t, cancel) in enumerate(plan, 1):
            tr = Trial(model=model, role=role, variant=variant, trial=t)
            timeout = args.fast_timeout_s if role == "fast" else args.deep_timeout_s
            await run_trial(session, key, tr, body_for(model, role, variant, t, args), timeout, cancel)
            trials.append(tr)
            mark = tr.t.get("first_sentence") or tr.t.get("first_tool_call") or tr.t.get("first_content")
            line = ("ERR " + tr.error[:60]) if tr.error else "first={}s end={}s".format(mark, tr.t.get("end"))
            print(f"[{i:>3}/{len(plan)}] {role:4} {variant:12} {model:48} {line}")
            (out / "trials.jsonl").open("a").write(json.dumps(asdict(tr)) + "\n")

    rows = summarise(trials)
    (out / "summary.json").write_text(json.dumps(rows, indent=2))
    print("\nsummary (seconds; p50 / p90):")
    for r in rows:
        key_mark = "first_sentence" if r["role"] == "fast" else "first_tool_call"
        print(f"  {r['role']:4} {r['variant']:12} {r['model']:48} "
              f"{key_mark}={r.get(key_mark + '_p50')}/{r.get(key_mark + '_p90')} "
              f"first_token={r.get('first_content_p50')} thought={r['thought']}/{r['trials'] - r['errors']} "
              f"tok/s={r.get('tokens_per_s_p50')} errors={r['errors']}"
              + (f" tool_rate={r.get('tool_call_rate')} valid={r.get('tool_args_valid')}" if r["role"] == "deep" and r["variant"] != "cancel" else "")
              + (f" close={r.get('close_s_max')}s" if r["variant"] == "cancel" else "")
              + (f"\n       first error: {r['first_error'][:160]}" if r.get("first_error") else ""))
    cancels = [t for t in trials if t.variant == "cancel"]
    print("\ncancelled streams (check these in the DoubleWord console's usage page to see what was billed):")
    for t in cancels:
        print(f"  {t.model}: request ids {t.request_ids or 'none returned'}; cut after {t.t.get('end')}s")
    print(f"\nfiles: {out}/summary.json, trials.jsonl")


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--yes", action="store_true", help="send the paid requests (default: dry run)")
    ap.add_argument("--fast", help="comma-separated id substrings for the fast role (in preference order)")
    ap.add_argument("--deep", help="comma-separated id substrings for the deep role (in preference order)")
    ap.add_argument("--per-role", type=int, default=int(os.environ.get("DW_PROBE_PER_ROLE", "3")))
    ap.add_argument("--trials", type=int, default=int(os.environ.get("DW_PROBE_TRIALS", "3")))
    ap.add_argument("--fast-max-tokens", type=int, default=int(os.environ.get("DW_PROBE_FAST_MAX_TOKENS", "160")))
    ap.add_argument("--deep-max-tokens", type=int, default=int(os.environ.get("DW_PROBE_DEEP_MAX_TOKENS", "1500")))
    ap.add_argument("--fast-timeout-s", type=float, default=float(os.environ.get("DW_PROBE_FAST_TIMEOUT_S", "90")))
    ap.add_argument("--deep-timeout-s", type=float, default=float(os.environ.get("DW_PROBE_DEEP_TIMEOUT_S", "420")))
    ap.add_argument("--out", help="output directory")
    args = ap.parse_args()
    if min(args.per_role, args.trials, args.fast_max_tokens, args.deep_max_tokens) < 1:
        sys.exit("--per-role, --trials and the token caps must be >= 1")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
