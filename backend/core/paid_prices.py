"""What a paid call costs: the one price table, read.

The table is ``paid_model_prices`` in ``brain_selection_policy.yaml`` (the
policy file the voice lane already reads its models from). Each priced model
has four buckets -- input (uncached), output, cache read, and cache writes as
a multiplier of input per cache TTL -- per execution mode where the provider
prices modes apart (DoubleWord: realtime, async, batch), or one row with a
mode multiplier (Anthropic: batch is half of every bucket), and prompt-size
tiers where the price changes with the prompt (Claude Haiku 5.5 at 100K
tokens: the whole request is billed at the tier its prompt is in).

A model that is not in the table is not priced: :func:`price_of` answers
None and the spend ledger refuses the call. A guess is how the costs we had
were wrong -- the DoubleWord prices the code carried were pattern-matched
estimates, off by a third in both directions (2026-11-22).

Two questions, one answer each:

* :meth:`Price.upper_bound` -- before the call: the most it can cost, from
  the most prompt it can carry and the most it may write back. What the
  ledger reserves.
* :meth:`Price.cost` -- after: what the provider's usage report says it cost.
  What the ledger settles to.

Usage reports come in two dialects (:func:`usage_from_anthropic`,
:func:`usage_from_openai`), both read into one :class:`Usage`.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

logger = logging.getLogger("JARVIS.PaidPrices")

PER_MILLION = 1_000_000.0
REALTIME = "realtime"
ASYNC = "async"
BATCH = "batch"


@dataclass(frozen=True)
class Rates:
    """USD per token for the three priced token kinds (writes are input x a multiplier)."""

    input: float
    output: float
    cache_read: float


@dataclass(frozen=True)
class Usage:
    """Tokens one call used, as the provider reported them. ``input`` is the
    uncached prompt; the prompt's whole size is :attr:`prompt`."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: Tuple[Tuple[str, int], ...] = ()      # (ttl, tokens): ("5m", n), ("1h", n)

    @property
    def prompt(self) -> int:
        return self.input + self.cache_read + sum(n for _ttl, n in self.cache_write)


@dataclass(frozen=True)
class Price:
    provider: str
    model: str
    version: str
    #: ((max_prompt_tokens or None, {mode: Rates}), ...) -- the first tier whose ceiling holds the prompt.
    tiers: Tuple[Tuple[Optional[int], Mapping[str, Rates]], ...]
    cache_write_multiplier: Mapping[str, float]

    @property
    def modes(self) -> Tuple[str, ...]:
        return tuple(self.tiers[0][1])

    def rates(self, mode: str, prompt_tokens: int) -> Optional[Rates]:
        for ceiling, by_mode in self.tiers:
            if ceiling is None or prompt_tokens <= ceiling:
                return by_mode.get(mode)
        return None

    def cost(self, usage: Usage, mode: str = REALTIME) -> Optional[float]:
        """USD for *usage* in *mode*. None when the mode or a cache TTL it
        used is not priced (the caller then settles at what it reserved)."""
        rates = self.rates(mode, usage.prompt)
        if rates is None:
            return None
        total = usage.input * rates.input + usage.output * rates.output + usage.cache_read * rates.cache_read
        for ttl, tokens in usage.cache_write:
            multiplier = self.cache_write_multiplier.get(ttl)
            if multiplier is None:
                return None
            total += tokens * rates.input * multiplier
        return total

    def upper_bound(self, prompt_tokens: int, max_output_tokens: int, mode: str = REALTIME,
                    cache_write_ttl: Optional[str] = None) -> Optional[float]:
        """The most the call can cost: the whole prompt billed at the
        dearest way it can be (written to cache at *cache_write_ttl*'s
        multiplier if the call asks for a cache write, else uncached input),
        at the tier the prompt falls in, plus every output token allowed."""
        rates = self.rates(mode, prompt_tokens)
        if rates is None:
            return None
        multiplier = 1.0
        if cache_write_ttl is not None:
            if cache_write_ttl not in self.cache_write_multiplier:
                return None
            multiplier = max(1.0, self.cache_write_multiplier[cache_write_ttl])
        return prompt_tokens * rates.input * multiplier + max_output_tokens * rates.output


# ---------------------------------------------------------------------------
# The table
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_table: Optional[Dict[Tuple[str, str], Price]] = None
_version = ""


def _rates(row: Mapping[str, Any], multiplier: float = 1.0) -> Rates:
    def per_token(key: str) -> float:
        value = float(row[key])
        if value < 0:
            raise ValueError(f"negative {key}")
        return value * multiplier / PER_MILLION
    return Rates(per_token("input"), per_token("output"), per_token("cache_read"))


def _parse(raw: Mapping[str, Any]) -> Tuple[str, Dict[Tuple[str, str], Price]]:
    section = raw.get("paid_model_prices") or {}
    version = str(section.get("version") or "")
    table: Dict[Tuple[str, str], Price] = {}
    for provider, spec in (section.get("providers") or {}).items():
        writes = {str(k): float(v) for k, v in (spec.get("cache_write_multiplier") or {}).items()}
        mode_multiplier = {str(k): float(v) for k, v in (spec.get("mode_multiplier") or {REALTIME: 1.0}).items()}
        for model, entry in (spec.get("models") or {}).items():
            try:
                if "modes" in entry:                    # priced per mode by the provider
                    tiers = ((None, {str(m): _rates(r) for m, r in entry["modes"].items()}),)
                else:                                   # one row (or tiers of rows) x the mode multiplier
                    rows = entry.get("tiers") or [entry]
                    tiers = tuple((int(row["max_prompt_tokens"]) if row.get("max_prompt_tokens") else None,
                                   {m: _rates(row, k) for m, k in mode_multiplier.items()}) for row in rows)
                    if tiers[-1][0] is not None:
                        raise ValueError("the last tier must have no ceiling")
                table[(str(provider), str(model))] = Price(str(provider), str(model), version, tiers, writes)
            except (KeyError, TypeError, ValueError) as exc:
                # One bad row is that model refused, never priced by a guess.
                logger.warning("[PaidPrices] %s/%s is not priced: its row is malformed (%s)", provider, model, exc)
    return version, table


def _load() -> Dict[Tuple[str, str], Price]:
    global _table, _version
    with _lock:
        if _table is None:
            try:
                from backend.core import policy_file

                _version, _table = _parse(policy_file.sections())     # the one parse of the file
            except Exception as exc:  # noqa: BLE001 -- no table: nothing is priced, every paid call refused
                logger.warning("[PaidPrices] the price table could not be read (%s): no paid call is priced", exc)
                _version, _table = "", {}
        return _table


def price_of(provider: str, model: str) -> Optional[Price]:
    """The price of *model* on *provider* (its canonical paid-lane name), or
    None when the table does not price it. NEVER raises."""
    from backend.core.ouroboros.governance.paid_lanes import lane_for

    lane = lane_for(provider)
    name = lane.name if lane is not None else (provider or "").strip().lower()
    return _load().get((name, (model or "").strip()))


def realtime_per_token(model: str) -> Optional[Tuple[float, float]]:
    """``(input, output)`` USD per token of *model*'s realtime rate (its
    first tier), on whichever provider prices it; None when none does. For
    forecasters that need a rate, not a bound (``s2_pricing``): the one
    table, so a retired or repriced model cannot linger in a second one.
    NEVER raises."""
    try:
        wanted = (model or "").strip()
        for (_provider, name), price in _load().items():
            if name == wanted:
                rates = price.rates(REALTIME, 0)
                if rates is not None:
                    return rates.input, rates.output
    except Exception:  # noqa: BLE001
        logger.debug("[PaidPrices] no per-token rate for %s", model, exc_info=True)
    return None


def priced_models(provider: str) -> Tuple[str, ...]:
    from backend.core.ouroboros.governance.paid_lanes import lane_for

    lane = lane_for(provider)
    name = lane.name if lane is not None else provider
    return tuple(sorted(m for p, m in _load() if p == name))


def table_version() -> str:
    _load()
    return _version


def reload() -> None:
    """Forget the table (tests; an edited policy file)."""
    global _table
    with _lock:
        _table = None


# ---------------------------------------------------------------------------
# Usage reports
# ---------------------------------------------------------------------------

def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def usage_from_anthropic(report: Any) -> Usage:
    """Anthropic's ``usage``: ``input_tokens`` is already the uncached part;
    cache writes are broken down by TTL in ``cache_creation`` when present."""
    get = report.get if isinstance(report, Mapping) else (lambda k, d=None: getattr(report, k, d))
    writes = get("cache_creation") or {}
    wget = writes.get if isinstance(writes, Mapping) else (lambda k, d=None: getattr(writes, k, d))
    by_ttl = (("5m", _count(wget("ephemeral_5m_input_tokens"))), ("1h", _count(wget("ephemeral_1h_input_tokens"))))
    by_ttl = tuple((ttl, n) for ttl, n in by_ttl if n)
    total_writes = _count(get("cache_creation_input_tokens"))
    if total_writes > sum(n for _ttl, n in by_ttl):    # no breakdown: the default TTL (5 minutes)
        by_ttl = by_ttl + (("5m", total_writes - sum(n for _ttl, n in by_ttl)),)
    return Usage(input=_count(get("input_tokens")), output=_count(get("output_tokens")),
                 cache_read=_count(get("cache_read_input_tokens")), cache_write=by_ttl)


def usage_from_openai(report: Any) -> Usage:
    """The OpenAI-compatible ``usage`` (DoubleWord): ``prompt_tokens`` is the
    whole prompt, of which ``prompt_tokens_details.cached_tokens`` were read
    from cache. A cache write is counted only where the report names one
    (implicit caching bills none)."""
    get = report.get if isinstance(report, Mapping) else (lambda k, d=None: getattr(report, k, d))
    details = get("prompt_tokens_details") or {}
    dget = details.get if isinstance(details, Mapping) else (lambda k, d=None: getattr(details, k, d))
    prompt, cached = _count(get("prompt_tokens")), _count(dget("cached_tokens"))
    written = _count(get("cache_creation_input_tokens"))
    cached = min(cached, prompt)
    written = min(written, prompt - cached)
    return Usage(input=prompt - cached - written, output=_count(get("completion_tokens")), cache_read=cached,
                 cache_write=(("5m", written),) if written else ())


__all__ = ["ASYNC", "BATCH", "Price", "REALTIME", "Rates", "Usage", "price_of", "priced_models", "reload",
           "table_version", "usage_from_anthropic", "usage_from_openai"]
