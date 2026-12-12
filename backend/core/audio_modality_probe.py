"""
audio_modality_probe - can a paid model hear? Asked with a sealed synthetic tone, and answered from ground truth (D-4.1).

No model name says whether a model accepts audio, and the provider's catalog
does not either. So each priced model of the policy's provider that the
modality ledger has no audio answer for is asked: a sealed synthetic probe
(``synthetic_audio.SyntheticAudioProbe`` -- a tone JARVIS renders itself,
never a voice) of a RANDOM number of beeps, and "how many beeps?".

Discriminative, not "did it answer 200": many OpenAI-compatible gateways drop
an unknown ``input_audio`` part silently and answer anyway. Only a model that
counts the beeps right, every trial, heard them:

* ``audio_verified``            every trial's count right;
* ``audio_accepted_unverified`` answered (200), but not with the right count;
* ``audio_unsupported``         refused the audio part (400 / 422);
* ``probe_transient_error``     429 / 5xx / a timeout or a stalled stream:
                                asked again after the policy's wait, never
                                kept as "unsupported".

A failure that says nothing about hearing (the lane switched off, no key, out
of credit, the spend cap, an unpriced model) records nothing and is reported.

Every model is found from the price table at the time it runs
(``paid_prices.priced_models``): a model priced later is probed then, with no
code change. The calls go through the paid seam (``voice_brain_lane.paid_call``,
job ``modality_probe`` -- the diagnostics pool's cap), and the seam lets the
audio through only because it is a sealed probe.

Run: ``python -m backend.core.audio_modality_probe`` (``--force`` asks every
priced model again). Every public function NEVER raises.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import secrets
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

JOB = "modality_probe:audio"
PROMPT = ("Listen to the audio. It is a series of short beeps. How many beeps are there? "
          "Answer with the number only.")

_KEYS = ("enabled", "provider", "trials", "beeps_min", "beeps_max", "beep_ms", "gap_ms", "freq_hz",
         "sample_rate", "level", "max_seconds", "max_output_tokens", "timeout_s", "transient_retry_s")
_NUMBER = re.compile(r"\b(\d{1,3})\b")
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "ten": 10}
#: BrainFault kinds that say nothing about whether the model hears: nothing is recorded.
_NOT_A_MODALITY_FACT = frozenset({"lane_off", "auth", "economic", "spend_cap", "unpriced", "ledger",
                                  "unsanitized", "not_configured", "model_missing", "yield_to_live"})


def policy() -> Optional[Dict[str, Any]]:
    """``asr_audio_probe``, validated; None (nothing probed) when it does not hold. NEVER raises."""
    try:
        from backend.core import policy_file
        found = policy_file.section("asr_audio_probe")
        out = {k: found[k] for k in _KEYS}
        out["enabled"], out["provider"] = bool(out["enabled"]), str(out["provider"])
        for k in ("trials", "beeps_min", "beeps_max", "sample_rate", "max_output_tokens"):
            out[k] = int(out[k])
        for k in ("beep_ms", "gap_ms", "freq_hz", "level", "max_seconds", "timeout_s", "transient_retry_s"):
            out[k] = float(out[k])
        if out["trials"] < 1 or not 1 <= out["beeps_min"] < out["beeps_max"]:
            raise ValueError("at least one trial, and beeps_min below beeps_max")
        if out["timeout_s"] <= 0 or out["transient_retry_s"] <= 0 or out["max_output_tokens"] < 1:
            raise ValueError("positive timeout, retry wait and answer budget")
        from backend.core.synthetic_audio import seconds_of
        if seconds_of(out["beeps_max"], out["beep_ms"], out["gap_ms"]) > out["max_seconds"]:
            raise ValueError("the longest probe is past max_seconds")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[AudioProbe] asr_audio_probe is not in the policy (%s): no model is asked", exc)
        return None


def heard_count(text: str) -> Optional[int]:
    """The number an answer gives (digits or a word), or None. NEVER raises."""
    try:
        m = _NUMBER.search(text or "")
        if m:
            return int(m.group(1))
        for word in re.findall(r"[a-z]+", (text or "").lower()):
            if word in _WORDS:
                return _WORDS[word]
        return None
    except Exception:  # noqa: BLE001
        return None


@dataclass
class Trial:
    beeps: int
    answer: str = ""
    heard: Optional[int] = None
    status: int = 0
    fault: str = ""


@dataclass
class Result:
    model: str
    verdict: str = ""                  # an AUDIO_* verdict, or "" (nothing learned)
    trials: List[Trial] = field(default_factory=list)
    reason: str = ""


def _probe(found: Mapping[str, Any], beeps: int) -> Any:
    from backend.core.synthetic_audio import SyntheticAudioProbe
    return SyntheticAudioProbe(beeps=beeps, beep_ms=found["beep_ms"], gap_ms=found["gap_ms"],
                               freq_hz=found["freq_hz"], rate=found["sample_rate"], level=found["level"],
                               max_seconds=found["max_seconds"])


async def ask(model: str, beeps: int, found: Mapping[str, Any]) -> Trial:
    """One trial: the probe of *beeps* sent to *model* through the seam.
    Raises ``BrainFault`` (and a timeout) for the caller to read."""
    from backend.core import synthetic_audio, voice_brain_lane as lane
    from backend.core.paid_prices import usage_from_openai

    provider = found["provider"]
    decision = lane.lane_decision()
    if not decision.allowed:
        raise lane.BrainFault("lane_off", decision.reason)
    transport = lane._transport(provider, decision)
    if transport is None:
        raise lane.BrainFault("not_configured", f"nothing streams from {provider}")
    messages = [{"role": "user", "content": [{"type": "text", "text": PROMPT},
                                              {"type": "input_audio", "input_audio": _probe(found, beeps)}]}]
    trial = Trial(beeps=beeps)
    async with lane.paid_call(provider, model, job=JOB, decision=decision, payload={"messages": messages},
                              max_output_tokens=found["max_output_tokens"]) as paid:
        body = {"model": model, "max_tokens": found["max_output_tokens"],
                "messages": synthetic_audio.to_wire(paid.payload["messages"])}
        said: List[str] = []
        try:
            async for event in transport.stream_completion(body, caller_id=f"audio-probe-{model}",
                                                           first_chunk_timeout_s=found["timeout_s"],
                                                           think_budget_s=found["timeout_s"],
                                                           spend_scope=decision.spend_scope()):
                paid.sent()
                if getattr(event, "content", ""):
                    said.append(event.content)
                if getattr(event, "usage", None):
                    (paid.report if getattr(event, "final", False) else paid.report_input)(
                        usage_from_openai(event.usage))
        except (asyncio.CancelledError, lane.BrainFault):
            raise
        except Exception as exc:  # noqa: BLE001 -- classified: its status kept
            raise lane.classify(exc) from exc
    trial.answer = "".join(said).strip()[:200]
    trial.heard = heard_count(trial.answer)
    trial.status = 200
    return trial


def verdict_of(trials: List[Trial]) -> str:
    """The audio verdict of a model's answered trials (all 200)."""
    from backend.core.ouroboros.governance.dw_modality_ledger import AUDIO_ACCEPTED_UNVERIFIED, AUDIO_VERIFIED
    return AUDIO_VERIFIED if trials and all(t.heard == t.beeps for t in trials) else AUDIO_ACCEPTED_UNVERIFIED


async def probe_model(model: str, found: Mapping[str, Any]) -> Result:
    """Every trial of *model*, each with a fresh random count, and the verdict
    they make -- or the fault that ended them. NEVER raises (but for a cancellation)."""
    from backend.core import voice_brain_lane as lane
    from backend.core.ouroboros.governance.dw_modality_ledger import (AUDIO_PROBE_TRANSIENT, AUDIO_UNSUPPORTED,
                                                                     AUDIO_VERIFIED)

    result = Result(model)
    for _ in range(found["trials"]):
        beeps = found["beeps_min"] + secrets.randbelow(found["beeps_max"] - found["beeps_min"] + 1)
        try:
            trial = await asyncio.wait_for(ask(model, beeps, found), timeout=found["timeout_s"])
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            result.trials.append(Trial(beeps=beeps, fault="timeout"))
            result.verdict, result.reason = AUDIO_PROBE_TRANSIENT, "timed out"
            return result
        except lane.BrainFault as fault:
            result.trials.append(Trial(beeps=beeps, status=fault.status, fault=f"{fault.kind}: {fault.detail}"[:300]))
            if fault.status in (400, 415, 422):
                result.verdict, result.reason = AUDIO_UNSUPPORTED, f"refused the audio ({fault.status})"
            elif fault.kind in _NOT_A_MODALITY_FACT:
                result.verdict, result.reason = "", f"not asked: {fault.kind}"
            else:
                result.verdict, result.reason = AUDIO_PROBE_TRANSIENT, f"{fault.kind} ({fault.status or 'no status'})"
            return result
        except Exception as exc:  # noqa: BLE001 -- a probe that broke learns nothing
            result.trials.append(Trial(beeps=beeps, fault=f"{type(exc).__name__}: {exc}"[:300]))
            result.verdict, result.reason = "", "the probe itself failed"
            return result
        result.trials.append(trial)
    result.verdict = verdict_of(result.trials)
    result.reason = "counted every probe" if result.verdict == AUDIO_VERIFIED else "answered without the right count"
    return result


def candidates(found: Mapping[str, Any], ledger: Any, *, force: bool = False) -> List[str]:
    """The priced models of the provider the ledger has no audio answer for
    (or whose transient wait is over) -- read from the price table now, so a
    model priced later is a candidate with no code change."""
    from backend.core.paid_prices import priced_models
    models = list(priced_models(found["provider"]))
    return models if force else [m for m in models if ledger.needs_audio_probe(m)]


def _excerpt(result: Result) -> str:
    return json.dumps([{"beeps": t.beeps, "heard": t.heard, "answer": t.answer, "status": t.status,
                        "fault": t.fault} for t in result.trials], ensure_ascii=False)[:512]


async def run(*, force: bool = False, ledger: Any = None) -> List[Result]:
    """Ask every candidate, one after another, and record each verdict.
    NEVER raises (but for a cancellation)."""
    found = policy()
    if found is None or not found["enabled"]:
        return []
    from backend.core.ouroboros.governance.dw_modality_ledger import AUDIO_PROBE_TRANSIENT, ModalityLedger
    ledger = ledger if ledger is not None else ModalityLedger()
    results: List[Result] = []
    for model in candidates(found, ledger, force=force):
        result = await probe_model(model, found)
        results.append(result)
        if result.verdict:
            ledger.record_audio_probe(model, verdict=result.verdict, excerpt=_excerpt(result),
                                      retry_after_s=found["transient_retry_s"]
                                      if result.verdict == AUDIO_PROBE_TRANSIENT else 0.0)
        logger.info("[AudioProbe] %s: %s (%s)", model, result.verdict or "nothing learned", result.reason)
    return results


_BOOT: Dict[str, Any] = {"task": None}


def supervisor_boot() -> bool:
    """The kernel's boot hook: the candidates asked in the background (the
    boot never waits on a paid call). True when a run was started. NEVER raises."""
    try:
        found = policy()
        if found is None or not found["enabled"]:
            return False
        task = _BOOT["task"]
        if task is not None and not task.done():
            return False                               # one run at a time
        _BOOT["task"] = asyncio.get_running_loop().create_task(run(), name="audio-modality-probe")
        return True
    except Exception as exc:  # noqa: BLE001 -- not asked now: the next boot asks
        logger.debug("[AudioProbe] not started: %s", exc)
        return False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Can a paid model hear? Ask it with a sealed synthetic tone.")
    parser.add_argument("--force", action="store_true", help="ask every priced model again")
    args = parser.parse_args(argv)
    # The lane's keys and switches, as the kernel reads them (never `source .env`).
    from backend.core.env_bootstrap import load_env_once
    load_env_once()
    async def once() -> List[Result]:
        from backend.core.voice_brain_lane import reset_providers
        try:
            return await run(force=args.force)
        finally:
            await reset_providers()                     # this process's own connections, closed before it ends
    results = asyncio.run(once())
    print(json.dumps([asdict(r) for r in results], indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["JOB", "PROMPT", "Result", "Trial", "ask", "candidates", "heard_count", "main", "policy",
           "probe_model", "run", "supervisor_boot", "verdict_of"]
