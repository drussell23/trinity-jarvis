"""One DoubleWord attempt after the local engine has failed an op.

The transport, parsing, cost accounting and refusal handling are
:class:`DoublewordProvider`'s. The right to spend is :mod:`paid_lanes`' standby
scope. What lives here is the one thing neither has: a limit on total spend, kept
on disk, because a small prepaid balance does not refill at midnight or when a
process restarts. Each attempt reserves the provider's per-op ceiling before it
starts and settles to the reported cost afterward, so a crash can only overstate
what was spent, and an unreadable record refuses the attempt.

Every setting is required and none has a default: an unset limit or model means
this lane stays closed. Answers carry their own provider name and never reach the
training recorder, which sits in the local providers.
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import dataclasses
import json
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

from .cross_process_jsonl import flock_critical_section
from .paid_lanes import lane_credential, standby_configured, standby_scope

logger = logging.getLogger(__name__)

LANE = "doubleword"
PROVIDER_LABEL = "doubleword-fallback"
CAPABILITY = "generation.dw_fallback"
#: How the provider's response cache labels an answer it served without a call.
_CACHE_MARK = "+cache"
_ENV_MODEL = "JARVIS_DW_FALLBACK_MODEL"
_ENV_LIMIT = "JARVIS_DW_FALLBACK_LIFETIME_USD"
_ENV_LEDGER = "JARVIS_DW_FALLBACK_LEDGER"
_ENV_MIN_RUNWAY = "JARVIS_DW_FALLBACK_MIN_RUNWAY_S"
#: Statuses where the account or the model refused: nothing was generated or billed.
_UNBILLED_STATUSES = range(400, 500)


class SpendRecordUnavailable(RuntimeError):
    """The spend record could not be locked. Refusing is the only safe answer."""


def _env_float(name: str) -> Optional[float]:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return None


def model() -> str:
    return (os.environ.get(_ENV_MODEL) or "").strip()


def lifetime_limit_usd() -> Optional[float]:
    return _env_float(_ENV_LIMIT)


def enabled() -> bool:
    limit = lifetime_limit_usd()
    return standby_configured(LANE) and bool(model()) and limit is not None and limit > 0


def _ledger_path() -> Path:
    raw = os.environ.get(_ENV_LEDGER)
    return Path(raw) if raw else _state_dirs().data_dir / "dw_fallback_ledger.json"


@contextmanager
def _locked_book() -> Iterator[Dict[str, Any]]:
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with flock_critical_section(path) as held:
        if not held:
            raise SpendRecordUnavailable(str(path))
        book: Dict[str, Any] = {"spent_usd": 0.0, "attempts": 0, "answers": 0}
        if path.exists():
            book.update(json.loads(path.read_text(encoding="utf-8")))
        yield book
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(book, indent=1), encoding="utf-8")
        os.replace(tmp, path)


def spent_usd() -> float:
    with _locked_book() as book:
        return float(book["spent_usd"])


def _reserve(ceiling: float, limit: float) -> bool:
    with _locked_book() as book:
        if float(book["spent_usd"]) + ceiling > limit:
            return False
        book["spent_usd"] = float(book["spent_usd"]) + ceiling
        book["attempts"] = int(book["attempts"]) + 1
        return True


def _settle(ceiling: float, actual: float, *, answered: bool) -> float:
    with _locked_book() as book:
        book["spent_usd"] = max(0.0, float(book["spent_usd"]) - ceiling + actual)
        book["answers"] = int(book["answers"]) + int(answered)
        return float(book["spent_usd"])


async def _ledger_note(ok: bool, op_id: str, detail: str) -> None:
    """Report this attempt where a run is watched. NEVER raises."""
    try:
        from .reachability_ledger import Tier, default_ledger  # noqa: PLC0415
        book = default_ledger()
        await book.record(CAPABILITY, Tier.INVOKED, op_id=op_id, detail=detail, durable=False)
        if ok:
            await book.record(CAPABILITY, Tier.EFFECTIVE, op_id=op_id, detail=detail, durable=False)
        await book.settle(CAPABILITY, ok=ok, op_id=op_id, detail=detail)
    except Exception:  # noqa: BLE001
        logger.debug("[DWFallback] ledger note failed", exc_info=True)


async def try_generate(context: Any, deadline: datetime, *, repo_root: Optional[Path] = None,
                       repo_roots: Optional[Dict[str, Path]] = None) -> Any:
    """A :class:`GenerationResult` from DoubleWord, or None, in which case the op
    carries on as if this lane did not exist. NEVER raises, except for cancellation."""
    op_id = str(getattr(context, "op_id", "") or "?")[:16]
    reserved = 0.0
    try:
        if not enabled():
            return None
        runway = (deadline - datetime.now(timezone.utc)).total_seconds()
        if runway < (_env_float(_ENV_MIN_RUNWAY) or 0.0):
            logger.info("[DWFallback] declined: %.0fs left on the op [%s]", runway, op_id)
            return None

        from . import providers  # noqa: PLC0415
        from .doubleword_provider import DoublewordProvider  # noqa: PLC0415
        from .egress_redactor import redact_text  # noqa: PLC0415
        from .topology_sentinel import reset_dw_model_override, set_dw_model_override  # noqa: PLC0415

        preloaded: list = []
        built = await asyncio.to_thread(
            providers._build_codegen_prompt, context, repo_root=repo_root, repo_roots=repo_roots,
            provider_route=str(getattr(context, "provider_route", "") or ""), preloaded_out=preloaded)
        prompt, _report = redact_text(built)

        with standby_scope(LANE):
            provider = DoublewordProvider(api_key=lane_credential(LANE), model=model(),
                                          repo_root=repo_root, repo_roots=repo_roots)
            ceiling = float(provider._max_cost_per_op)
            limit = float(lifetime_limit_usd() or 0.0)
            if not _reserve(ceiling, limit):
                logger.warning("[DWFallback] limit reached: $%.4f spent of $%.2f, and one attempt can "
                               "cost $%.4f. Local-only from here [%s]", spent_usd(), limit, ceiling, op_id)
                return None
            reserved = ceiling
            token = set_dw_model_override(model())
            try:
                result = await provider.generate(context, deadline, prompt_override=prompt)
            finally:
                reset_dw_model_override(token)
                await provider.close()

        cost = float(getattr(result, "cost_usd", 0.0) or 0.0)
        served = str(getattr(result, "provider_name", "") or "")
        cached = served.endswith(_CACHE_MARK)
        # A cached answer made no call. Any other answer with no reported cost
        # keeps its ceiling on the books.
        total = _settle(reserved, 0.0 if cached else (cost or reserved), answered=True)
        reserved = 0.0
        logger.warning("[DWFallback] answered: %s, %d in, %d out, $%.5f, %.0fs; lifetime $%.4f of $%.2f [%s]",
                       model(), result.total_input_tokens, result.total_output_tokens, cost,
                       result.generation_duration_s, total, limit, op_id)
        await _ledger_note(True, op_id, f"${cost:.5f}")
        return dataclasses.replace(result, provider_name=PROVIDER_LABEL + (_CACHE_MARK if cached else ""),
                                   model_id=model(),
                                   prompt_preloaded_files=tuple(preloaded))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- this lane can only add a way to succeed
        logger.warning("[DWFallback] no usable answer: %s: %.200s [%s]", type(exc).__name__, exc, op_id)
        await _ledger_note(False, op_id, f"{type(exc).__name__}: {str(exc)[:160]}")
        if reserved and getattr(exc, "status_code", 0) in _UNBILLED_STATUSES:
            try:
                _settle(reserved, 0.0, answered=False)
            except Exception:  # noqa: BLE001 -- the ceiling simply stays on the books
                logger.warning("[DWFallback] could not release a reservation [%s]", op_id)
        return None
