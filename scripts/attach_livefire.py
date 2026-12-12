#!/usr/bin/env python3
"""attach_livefire — behavioral proof of the multi-modal pipeline.

Drives a single ``/attach``-style op through the full Ouroboros stack
to a live Anthropic API call and checks what came back for THAT op.

Usage
-----
    PYTHONPATH=. python3 scripts/attach_livefire.py \\
        <pdf_path> <prompt_text> --expect "<words the reply must contain>"

The harness's own ``run()`` is a blocking lifecycle loop (boot →
await shutdown_event → teardown). We kick it off as a task, wait for
intake to reach ACTIVE, record this op's messages on the harness's own
CommProtocol, submit the envelope, wait for the op's terminal message,
then trip the shutdown event to let the harness clean up.

What passes (:func:`judge`) -- every check is tied to THIS run's op id:

* the intake hoist line ``attachments_hoisted op=<op_id>`` is in the
  debug.log of the session this harness created (its own ``_session_dir``,
  not the newest folder on disk);
* a provider's ``multi_modal op=<op_id>`` line is in that log: the
  attachment reached a model request. Any provider counts (Claude, J-Prime
  and DoubleWord write the same line), because routing picks one;
* the op ended: a DECISION or POSTMORTEM for ``op_id`` on the comm wire;
* no ``op.attachment`` event (an attachment refused or withheld) for
  ``op_id`` on the event spine since this run began;
* the ``--expect`` words are in what the op's terminal message says (the
  model's reason, a failure's detail, a diff's summary) -- not anywhere in
  the log.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

#: The comm-wire messages that end an op.
TERMINAL_TYPES = ("DECISION", "POSTMORTEM")
#: The spine event an attachment refused or withheld is recorded as.
WITHHELD_KIND = "op.attachment"


def _load_env_files() -> None:
    for path in (Path(".env"), Path("backend/.env")):
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip("'\"")
            if k and k not in os.environ:
                os.environ[k] = v


async def _wait_for_intake_active(harness, timeout_s: float = 30.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        intake = getattr(harness, "_intake_service", None)
        if intake is not None:
            router = getattr(intake, "_router", None)
            if router is not None:
                return True
        await asyncio.sleep(0.5)
    return False


class OpRecorder:
    """A CommProtocol transport that keeps the messages of ONE op and says
    when it ended (a DECISION or POSTMORTEM)."""

    def __init__(self, op_id: str) -> None:
        self.op_id = op_id
        self.messages: List[Dict[str, Any]] = []
        self.ended = asyncio.Event()

    async def send(self, msg: Any) -> None:
        if str(getattr(msg, "op_id", "")) != self.op_id:
            return
        kind = str(getattr(getattr(msg, "msg_type", None), "value", getattr(msg, "msg_type", "")))
        self.messages.append({"type": kind, "payload": dict(getattr(msg, "payload", {}) or {})})
        if kind in TERMINAL_TYPES:
            self.ended.set()


@dataclass
class Verdict:
    passed: bool
    failures: List[str] = field(default_factory=list)
    hoist_line: Optional[str] = None
    multi_modal_line: Optional[str] = None
    reply: Optional[str] = None


def _line(pattern: str, op_id: str, log_text: str) -> Optional[str]:
    found = re.search(pattern + r" op=" + re.escape(op_id) + r"(?![\w-])[^\n]*", log_text)
    return found.group(0) if found else None


def _words_of(payload: Mapping[str, Any]) -> Iterable[str]:
    for value in payload.values():
        if isinstance(value, str) and value.strip():
            yield value


def _reply_with(messages: Sequence[Mapping[str, Any]], expect: str) -> Optional[str]:
    wanted = expect.strip().lower()
    for message in messages:
        if message.get("type") not in TERMINAL_TYPES:
            continue
        for words in _words_of(message.get("payload") or {}):
            if wanted and wanted in words.lower():
                return words
    return None


def _withheld(events: Iterable[Mapping[str, Any]], op_id: str) -> List[Mapping[str, Any]]:
    return [e for e in events if e.get("kind") == WITHHELD_KIND
            and str((e.get("data") or {}).get("op_id", "")) == op_id]


def judge(op_id: str, log_text: str, messages: Sequence[Mapping[str, Any]],
          spine_events: Iterable[Mapping[str, Any]], expect: str) -> Verdict:
    """Whether THIS op shipped the attachment and replied from it. Pure."""
    verdict = Verdict(passed=False)
    verdict.hoist_line = _line(r"\[IntakeRouter\] attachments_hoisted", op_id, log_text)
    verdict.multi_modal_line = _line(r"\[\w+Provider\] multi_modal", op_id, log_text)
    verdict.reply = _reply_with(messages, expect)
    if verdict.hoist_line is None:
        verdict.failures.append(f"no attachments_hoisted line for op={op_id} in this session's log")
    if verdict.multi_modal_line is None:
        verdict.failures.append(f"no provider multi_modal line for op={op_id}: the attachment never reached a model")
    if not any(m.get("type") in TERMINAL_TYPES for m in messages):
        verdict.failures.append(f"op {op_id} never ended (no DECISION or POSTMORTEM)")
    for event in _withheld(spine_events, op_id):
        verdict.failures.append(f"attachment withheld: {event.get('say', '')}")
    if not expect.strip():
        verdict.failures.append("no --expect words to look for")
    elif verdict.reply is None:
        verdict.failures.append(f"the op's terminal message does not contain {expect!r}")
    verdict.passed = not verdict.failures
    return verdict


def _spine_position() -> int:
    """The event spine's newest number now (0 when there is no spine)."""
    from backend.core import event_spine
    s = event_spine.settings()
    return event_spine.Ring(event_spine.directory(), s).last_seq() if s is not None else 0


def _spine_since(position: int) -> List[Dict[str, Any]]:
    from backend.core import event_spine
    return list(event_spine.read(after=position).events)


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Live-fire one /attach-style op and judge its reply.")
    ap.add_argument("pdf_path")
    ap.add_argument("prompt")
    ap.add_argument("--expect", required=True,
                    help="words from the attachment the op's reply must contain")
    return ap.parse_args(argv)


def _prepare_env() -> Optional[str]:
    """Process environment for the run; an error message when it cannot run."""
    _load_env_files()
    os.environ["JARVIS_GENERATE_ATTACHMENTS_ENABLED"] = "true"
    os.environ.setdefault("JARVIS_GITHUB_ISSUE_SENSOR_ENABLED", "false")
    os.environ.setdefault("JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED", "false")
    os.environ.setdefault("JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED", "false")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return "ANTHROPIC_API_KEY not set"
    return None


def _envelope(pdf_path: str, prompt: str) -> Any:
    from backend.core.ouroboros.governance.intake.intent_envelope import make_envelope
    # The /attach evidence shape, at critical urgency (IMMEDIATE, so Claude, which
    # reads PDFs natively); /attach itself sends urgency="normal".
    return make_envelope(
        source="voice_human", description=prompt, target_files=(), repo="jarvis",
        confidence=0.95, urgency="critical",
        evidence={"user_attachments": [{"path": pdf_path, "kind": "user_provided"}],
                  "attach_source": "livefire_script"},
        requires_human_ack=False,
    )


async def _stop(harness: Any, run_task: "asyncio.Task[Any]") -> None:
    shutdown = getattr(harness, "_shutdown_event", None)
    if shutdown is not None:
        shutdown.set()
    try:
        await asyncio.wait_for(run_task, timeout=45)
    except asyncio.TimeoutError:
        print("[livefire] warning: harness shutdown exceeded 45s; cancelling")
        run_task.cancel()
        try:
            await run_task
        except BaseException:  # noqa: BLE001
            pass


async def _drive(harness: Any, env: Any, budget_s: float) -> Optional[OpRecorder]:
    """Submit *env* with its op's messages recorded; None when the harness has no comm wire."""
    comm = getattr(getattr(harness, "_governance_stack", None), "comm", None)
    if comm is None:
        return None
    recorder = OpRecorder(env.causal_id)            # the router's op_id is the causal id
    comm._transports.append(recorder)
    verdict = await harness._intake_service._router.ingest(env)  # type: ignore[attr-defined]
    print(f"[livefire] router.ingest → {verdict}")
    try:
        await asyncio.wait_for(recorder.ended.wait(), timeout=budget_s)
    except asyncio.TimeoutError:
        print(f"[livefire] op {env.causal_id} did not end within {budget_s:.0f}s")
    return recorder


def _report(op_id: str, pdf_path: str, log_path: Path, verdict: Verdict) -> int:
    print("\n  ATTACH LIVE-FIRE REPORT")
    print(f"target_op_id:  {op_id}\npdf:           {pdf_path}\nsession log:   {log_path}")
    print(f"hoisted:       {verdict.hoist_line or 'not observed'}")
    print(f"multi_modal:   {verdict.multi_modal_line or 'not observed'}")
    if verdict.passed:
        print(f"REPLY (from the op's terminal message):\n{verdict.reply}")
        return 0
    for failure in verdict.failures:
        print(f"FAIL: {failure}")
    return 1


async def _run(args: argparse.Namespace, pdf_path: str) -> int:
    from backend.core.ouroboros.battle_test.harness import BattleTestHarness, HarnessConfig

    harness = BattleTestHarness(HarnessConfig(repo_path=Path(".").resolve(), cost_cap_usd=0.50,
                                              idle_timeout_s=240))
    log_path = Path(harness._session_dir).resolve() / "debug.log"  # this run's own session
    spine_from = _spine_position()
    run_task = asyncio.create_task(harness.run())
    if not await _wait_for_intake_active(harness, timeout_s=45.0):
        print("[livefire] FATAL: intake service never became active", file=sys.stderr)
        await _stop(harness, run_task)
        return 3
    env = _envelope(pdf_path, args.prompt)
    print(f"[livefire] op: causal_id={env.causal_id}; watching {log_path}")
    recorder = await _drive(harness, env, budget_s=240.0)
    await _stop(harness, run_task)
    if recorder is None:
        print("[livefire] FATAL: the harness has no comm protocol to record the op on", file=sys.stderr)
        return 3
    log_text = log_path.read_text(errors="replace") if log_path.exists() else ""
    verdict = judge(env.causal_id, log_text, recorder.messages, _spine_since(spine_from), args.expect)
    return _report(env.causal_id, pdf_path, log_path, verdict)


async def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    pdf_path = os.path.abspath(args.pdf_path)
    if not os.path.isfile(pdf_path):
        print(f"[livefire] FATAL: PDF not found: {pdf_path}", file=sys.stderr)
        return 2
    problem = _prepare_env()
    if problem:
        print(f"[livefire] FATAL: {problem}", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s %(message)s")
    return await _run(args, pdf_path)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
