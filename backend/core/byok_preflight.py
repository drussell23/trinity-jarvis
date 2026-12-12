"""
byok_preflight -- is this Claude key ready for every model the policy names?

One check for the operator (``python -m backend.core.byok_preflight``) and for
the desktop app's bring-your-own-key onboarding (``await verify()``). It
replaces ``setup_claude_api.py`` and ``verify_claude_setup.py``, which named
models in code and grew stale with them.

Stage A costs nothing. It asks Anthropic's catalog (``GET /v1/models``, every
lifecycle stage) through the one client (``voice_brain_lane.claude_client``)
and holds every Claude model the policy file names against it, and against the
price table:

- ``active`` and priced: ok;
- ``deprecated``: a warning, with its scheduled retirement and the newest
  active model of its line, so it is replaced before requests start failing;
- ``retired``, or not served to this key: a failure (the API answers a model
  that does not exist and one this key may not use the same way);
- not in the price table: a failure -- ``paid_call`` refuses an unpriced model.

The account itself is read from how the catalog answers: no key, a key
refused (401), not permitted (403), billing (402, or a 400 that says so),
on hold for trust and safety (``organization_on_hold``, with its
``appeal_url``), rate limited, the API's own trouble, or no network.

Stage B (``live_probe=True`` / ``--live-probe``) is one tiny request through
``voice_brain_lane.paid_call`` -- priced, held and settled in the spend
ledger like any other call, within its caps and pools -- on the cheapest
model that passed Stage A, and shows what the ledger recorded.

Nothing here prints, logs or returns the key: every report passes through
the one redactor (``voice_memory.scrub_struct``) with the key named as a
secret, and a report that still holds it is withheld.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

PROVIDER = "claude"
#: Anthropic's model ids are namespaced ``claude-``: what the walk of the policy looks for.
_ID_PREFIX = "claude-"
#: An environment variable that overrides a model is named for it (JARVIS_INTERACTIVE_CLAUDE_MODEL,
#: VISION_MODEL, JARVIS_ECONOMIC_FAILOVER_MODEL); others that merely start "claude-" are not models.
_OVERRIDE_MARK = "MODEL"
#: An override named for Claude (``*CLAUDE*MODEL`` / ``*ANTHROPIC*MODEL``) can name nothing but a
#: Claude model: any value it holds is checked, so a typo or another provider's model fails.
_PROVIDER_MARKS = ("CLAUDE", "ANTHROPIC")
#: The policy section that prices models; a price row is not a use of the model.
_PRICES_SECTION = "paid_model_prices"
#: The job a probe is held and settled under in the spend ledger.
PROBE_JOB = "byok_preflight:probe"
_PROBE_PROMPT = "Reply with the single word: ready"
WITHHELD = "[withheld: the report could not be shown without the key]"

OK, WARN, FAIL = "ok", "warn", "fail"

#: What the account's answer can be, for a machine to branch on (and render's words for each).
ACCOUNT_STATES: Dict[str, str] = {
    "no_key": "No Claude API key is set.",
    "invalid_key": "Anthropic refused the key (invalid or revoked).",
    "permission_denied": "The key is valid but not permitted to do this.",
    "billing_exhausted": "The account cannot be billed: add credits or fix the payment method.",
    "organization_on_hold": "Anthropic has put the organization on hold.",
    "rate_limited": "Rate limited: try again shortly.",
    "server_error": "Anthropic's API is having trouble: try again shortly.",
    "network": "Anthropic could not be reached.",
    "unknown": "The catalog could not be read.",
}
#: What can be wrong with one model, for a machine to branch on.
MODEL_CODES = ("not_served", "retired", "deprecated", "retirement_overdue", "lifecycle_unknown", "unpriced")


@dataclass
class Account:
    """What the catalog's answer says about the key and its organization."""
    state: str                      # ok, or one of ACCOUNT_STATES
    detail: str = ""
    status: int = 0
    appeal_url: str = ""
    request_id: str = ""

    @property
    def ok(self) -> bool:
        return self.state == OK


@dataclass
class ModelCheck:
    model: str
    uses: List[str]                 # where it is named: policy paths, environment variables
    verdict: str = OK
    reasons: List[str] = field(default_factory=list)
    lifecycle: str = ""             # as the catalog says; "" when the catalog does not serve it
    served_as: str = ""             # the catalog id an alias resolves to
    line: str = ""
    retires_at: str = ""
    replacement: str = ""
    priced: bool = False
    codes: List[str] = field(default_factory=list)   # of MODEL_CODES

    def fail(self, code: str, why: str) -> None:
        self.verdict = FAIL
        self.codes.append(code)
        self.reasons.append(why)

    def warn(self, code: str, why: str) -> None:
        if self.verdict == OK:
            self.verdict = WARN
        self.codes.append(code)
        self.reasons.append(why)


@dataclass
class Probe:
    model: str
    sent: bool = False
    stop_reason: str = ""
    usage: Dict[str, Any] = field(default_factory=dict)
    ledger_spent_usd: float = 0.0   # what today's Claude spend rose by
    ledger_held_usd: float = 0.0    # what is still held after the call (should be 0)
    seconds: float = 0.0
    fault: str = ""
    request_id: str = ""


@dataclass
class Report:
    account: Account
    models: List[ModelCheck] = field(default_factory=list)
    catalog: int = 0
    probe: Optional[Probe] = None

    @property
    def verdict(self) -> str:
        if not self.account.ok or any(m.verdict == FAIL for m in self.models):
            return FAIL
        if self.probe is not None and (self.probe.fault or not self.probe.sent):
            return FAIL
        return WARN if any(m.verdict == WARN for m in self.models) else OK

    def to_dict(self) -> Dict[str, Any]:
        return {"verdict": self.verdict, **asdict(self)}


# ---------------------------------------------------------------------------
# What the policy and the environment name
# ---------------------------------------------------------------------------

def _walk(node: Any, path: str, into: Dict[str, List[str]]) -> None:
    if isinstance(node, Mapping):
        for key, value in node.items():
            _walk(value, f"{path}.{key}" if path else str(key), into)
    elif isinstance(node, (list, tuple)):
        for i, value in enumerate(node):
            _walk(value, f"{path}[{i}]", into)
    elif isinstance(node, str) and node.strip().startswith(_ID_PREFIX):
        into.setdefault(node.strip(), []).append(path)


def _names_a_claude_model(name: str, value: str) -> bool:
    """Is environment variable *name* an override of a Claude model? One
    named for Claude and for a model (``ANTHROPIC_MODEL``,
    ``JARVIS_CLAUDE_MODEL``) is, whatever it holds; one named only for a
    model (``VISION_MODEL``) is when it holds a Claude id -- ``WHISPER_MODEL``
    or ``DOUBLEWORD_MODEL`` hold another provider's and are not checked."""
    value, upper = (value or "").strip(), name.upper()
    if not value or _OVERRIDE_MARK not in upper:
        return False
    if upper.endswith(_OVERRIDE_MARK) and any(mark in upper for mark in _PROVIDER_MARKS):
        return True
    return value.startswith(_ID_PREFIX)


def named_models(policy: Optional[Mapping[str, Any]] = None,
                 environ: Optional[Mapping[str, str]] = None) -> Dict[str, List[str]]:
    """Every Claude model the policy file names outside its price table, and
    every one an environment variable names (an override wins over the
    policy where it is read; its name says it names a model), each with
    where it is named."""
    import os

    from backend.core import policy_file

    whole = policy_file.sections() if policy is None else policy
    found: Dict[str, List[str]] = {}
    for name, section in whole.items():
        if name != _PRICES_SECTION:
            _walk(section, str(name), found)
    for name, value in (os.environ if environ is None else environ).items():
        if _names_a_claude_model(name, value):
            found.setdefault(value.strip(), []).append(f"env:{name}")
    return dict(sorted(found.items()))


# ---------------------------------------------------------------------------
# What Anthropic says
# ---------------------------------------------------------------------------

def _error_of(body: Any) -> Dict[str, Any]:
    error = body.get("error") if isinstance(body, Mapping) else None
    return error if isinstance(error, Mapping) else {}


def account_of(exc: BaseException) -> Account:
    """What an exception from the catalog says about the account."""
    import anthropic

    from backend.core.ouroboros.governance.economic_state import ECONOMIC, classify_refusal

    detail = f"{type(exc).__name__}: {exc}"[:300]
    request_id = str(getattr(exc, "request_id", "") or "")
    if isinstance(exc, (anthropic.APITimeoutError, anthropic.APIConnectionError)):
        return Account("network", detail, request_id=request_id)
    if not isinstance(exc, anthropic.APIStatusError):
        if isinstance(exc, TypeError) and "authentication" in str(exc).lower():
            return Account("no_key", "no Claude key is set where the lane reads it")
        return Account("unknown", detail, request_id=request_id)
    status = int(getattr(exc, "status_code", 0) or 0)
    body = getattr(exc, "body", None)
    error = _error_of(body)
    details = error.get("details") if isinstance(error.get("details"), Mapping) else {}
    code = str(details.get("error_code") or error.get("error_code") or "")
    message = str(error.get("message") or detail)[:300]
    appeal = str(details.get("appeal_url") or error.get("appeal_url") or "")
    kind = str(error.get("type") or "")
    if code == "organization_on_hold":
        return Account("organization_on_hold", message, status, appeal, request_id)
    if status == 401 or kind == "authentication_error":
        return Account("invalid_key", message, status, request_id=request_id)
    if status == 403 or kind == "permission_error":
        return Account("permission_denied", message, status, request_id=request_id)
    # The one reading of a money refusal: a 402, a billing_error, or a 400 that says so.
    if classify_refusal(status, body)[0] == ECONOMIC:
        return Account("billing_exhausted", message, status, request_id=request_id)
    if status == 429 or kind == "rate_limit_error":
        return Account("rate_limited", message, status, request_id=request_id)
    if status >= 500:
        return Account("server_error", message, status, request_id=request_id)
    return Account("unknown", message, status, request_id=request_id)


def _info(model: Any) -> Dict[str, Any]:
    raw = model.model_dump() if hasattr(model, "model_dump") else dict(model)
    return {key: ("" if raw.get(key) is None else str(raw.get(key)))
            for key in ("id", "lifecycle", "line", "created_at", "retires_at")}


class CatalogTooLarge(RuntimeError):
    """The catalog ran past its ceiling: refused, not judged on a partial list."""


async def catalog(client: Any, *, ceiling: int = 0) -> Dict[str, Dict[str, Any]]:
    """Every model the key's catalog lists, in every lifecycle stage. Two
    streams at once: the default list (``active`` and ``deprecated``) and
    ``retired``, which is listed only when asked for by name. The API takes
    ``lifecycle[]`` repeated, which the SDK's list encoding does not send, so
    stages are not combined in one query. Each stream follows the cursor
    (``has_more`` / ``after_id``, the SDK's auto-pagination) to its end, up
    to *ceiling* models (``JARVIS_BYOK_CATALOG_CEILING``); past it, the
    catalog is refused rather than read in part."""
    from backend.core.voice_brain_lane import setting_int

    ceiling = ceiling or setting_int("JARVIS_BYOK_CATALOG_CEILING", 5000)

    async def stream(query: Optional[Dict[str, str]]) -> List[Dict[str, Any]]:
        listed: List[Dict[str, Any]] = []
        async for model in client.models.list(limit=1000, **({"extra_query": query} if query else {})):
            listed.append(_info(model))
            if len(listed) > ceiling:
                raise CatalogTooLarge(f"more than {ceiling} models listed")
        return listed

    found: Dict[str, Dict[str, Any]] = {}
    for listed in await asyncio.gather(stream(None), stream({"lifecycle[]": "retired"})):
        for info in listed:
            found[info["id"]] = info
    return found


async def _resolve(client: Any, model: str) -> Optional[Dict[str, Any]]:
    """*model* as the catalog serves it when it is not listed under that id
    (an alias names a dated id); None when the key is not served it."""
    import anthropic

    try:
        return _info(await client.models.retrieve(model))
    except anthropic.NotFoundError:
        return None


def _moment(stamp: str) -> Optional[float]:
    """An RFC 3339 time as epoch seconds; None when there is none or it cannot be read."""
    from datetime import datetime

    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else None
    except ValueError:
        return None


def _replacement(line: str, listed: Mapping[str, Mapping[str, Any]], priced: Any) -> str:
    """The newest active model of *line*, preferring one the price table prices."""
    if not line:
        return ""
    active = sorted((i for i in listed.values() if i["line"] == line and i["lifecycle"] == "active"),
                    key=lambda i: i["created_at"], reverse=True)
    for info in active:
        if priced(info["id"]):
            return info["id"]
    return active[0]["id"] if active else ""


async def check_models(client: Any, uses: Mapping[str, List[str]]) -> Tuple[List[ModelCheck], int]:
    from backend.core import paid_prices

    def priced(model: str) -> bool:
        return paid_prices.price_of(PROVIDER, model) is not None

    listed = await catalog(client)
    unlisted = [m for m in uses if m not in listed]
    resolved = dict(zip(unlisted, await asyncio.gather(*(_resolve(client, m) for m in unlisted))))
    checks: List[ModelCheck] = []
    for model, where in uses.items():
        check = ModelCheck(model=model, uses=list(where), priced=priced(model))
        info = listed.get(model) or resolved.get(model)
        if info is None:
            check.fail("not_served", "Anthropic does not serve it to this key (retired, or not available to it)")
        else:
            check.lifecycle, check.line, check.retires_at = info["lifecycle"], info["line"], info["retires_at"]
            check.served_as = info["id"] if info["id"] != model else ""
            # The catalog's lifecycle is the retirement signal; a date is only a schedule.
            if info["lifecycle"] == "retired":
                check.fail("retired", "retired: requests naming it fail")
            elif info["lifecycle"] == "deprecated":
                when = _moment(info["retires_at"])
                if when is not None and when <= time.time():
                    check.warn("retirement_overdue", f"URGENT: deprecated and its retirement "
                                                     f"({info['retires_at'][:10]}) is overdue: it can stop any day")
                else:
                    check.warn("deprecated", "deprecated" + (f": retires {info['retires_at'][:10]}"
                                                             if info["retires_at"] else ": retirement not yet scheduled"))
            elif info["lifecycle"] != "active":
                check.warn("lifecycle_unknown", f"lifecycle {info['lifecycle'] or 'not reported'}")
        if not check.priced:
            check.fail("unpriced", "not in the price table: paid_call refuses it")
        if check.verdict != OK:
            check.replacement = _replacement(check.line, listed, priced)
        checks.append(check)
    return checks, len(listed)


# ---------------------------------------------------------------------------
# Stage B: one request through the seam
# ---------------------------------------------------------------------------

def _cheapest(checks: Sequence[ModelCheck], prompt_tokens: int, max_output_tokens: int) -> str:
    from backend.core import paid_prices

    bound: List[Tuple[float, str]] = []
    for check in checks:
        if check.verdict == OK:
            price = paid_prices.price_of(PROVIDER, check.model)
            ceiling = price.upper_bound(prompt_tokens, max_output_tokens) if price is not None else None
            if ceiling is not None:
                bound.append((ceiling, check.model))
    return min(bound)[1] if bound else ""


async def probe(checks: Sequence[ModelCheck]) -> Probe:
    """One tiny request through ``paid_call`` on the cheapest model that
    passed, and what the spend ledger recorded for it."""
    from backend.core import spend_ledger
    from backend.core.paid_prices import usage_from_anthropic
    from backend.core.voice_brain_lane import BrainFault, claude_client, paid_call, setting_int

    max_tokens = setting_int("JARVIS_BYOK_PROBE_MAX_TOKENS", 32)
    messages = [{"role": "user", "content": _PROBE_PROMPT}]
    model = _cheapest(checks, len(_PROBE_PROMPT), max_tokens)
    result = Probe(model=model)
    if not model:
        result.fault = "no model passed Stage A"
        return result
    before = await spend_ledger.standing(PROVIDER)
    started = time.monotonic()
    try:
        async with paid_call(PROVIDER, model, job=PROBE_JOB, payload={"messages": messages},
                             max_output_tokens=max_tokens) as paid:
            paid.sent()
            response = await claude_client().messages.create(model=model, max_tokens=max_tokens, **paid.payload)
            if getattr(response, "usage", None) is not None:
                paid.report(usage_from_anthropic(response.usage))
                result.usage = {k: v for k, v in usage_from_anthropic(response.usage).__dict__.items() if v}
        result.sent = True
        result.stop_reason = str(getattr(response, "stop_reason", "") or "")
        result.request_id = str(getattr(response, "_request_id", "") or "")
    except BrainFault as fault:
        result.fault = f"{fault.kind}: {fault.detail}"[:300]
    except Exception as exc:  # noqa: BLE001 -- reported as the account reads it
        account = account_of(exc)
        result.fault, result.request_id = f"{account.state}: {account.detail}"[:300], account.request_id
    result.seconds = round(time.monotonic() - started, 3)
    after = await spend_ledger.standing(PROVIDER)
    result.ledger_spent_usd = round(after.spent_usd - before.spent_usd, 8)
    result.ledger_held_usd = round(after.held_usd - before.held_usd, 8)
    return result


# ---------------------------------------------------------------------------
# The check, and what may be shown of it
# ---------------------------------------------------------------------------

async def verify(*, live_probe: bool = False, policy: Optional[Mapping[str, Any]] = None) -> Report:
    """Stage A (free), and Stage B when *live_probe*. NEVER raises for what
    the key, the account or the network does: that is the report."""
    from backend.core.ouroboros.governance.paid_lanes import lane_credential
    from backend.core.voice_brain_lane import claude_client, setting_float

    uses = named_models(policy)
    if not lane_credential(PROVIDER):
        return Report(Account("no_key", "no Claude key is set where the lane reads it"),
                      [ModelCheck(model=m, uses=list(w)) for m, w in uses.items()])
    timeout = setting_float("JARVIS_BYOK_PREFLIGHT_TIMEOUT_S", 20.0, least=1.0)
    client = claude_client().with_options(timeout=timeout, max_retries=1)
    try:
        checks, listed = await check_models(client, uses)
    except Exception as exc:  # noqa: BLE001 -- the account's answer is the finding
        return Report(account_of(exc), [ModelCheck(model=m, uses=list(w)) for m, w in uses.items()])
    report = Report(Account(OK), checks, listed)
    if live_probe:
        report.probe = await probe(checks)
    return report


def shown(report: Report) -> Dict[str, Any]:
    """*report* as it may leave this process: through the one redactor, the
    key named as a secret; withheld whole if the key is still in it."""
    from backend.core.ouroboros.governance.paid_lanes import lane_credential
    from backend.core.voice_memory import scrub_struct

    key = lane_credential(PROVIDER)
    clean, _ = scrub_struct(report.to_dict(), frozenset({key}) if key else frozenset())
    if key and key in json.dumps(clean, default=str):
        return {"verdict": report.verdict, "withheld": WITHHELD}
    return clean




def render(view: Mapping[str, Any]) -> str:
    """The human form of :func:`shown`'s view."""
    if "withheld" in view:
        return str(view["withheld"])
    lines: List[str] = []
    account = view["account"]
    if account["state"] != OK:
        lines.append(f"ACCOUNT  {ACCOUNT_STATES.get(account['state'], account['state'])}")
        for name in ("detail", "appeal_url", "request_id"):
            if account.get(name):
                lines.append(f"         {name}: {account[name]}")
    else:
        lines.append(f"ACCOUNT  ok ({view['catalog']} models in the catalog)")
    for check in view["models"]:
        mark = {OK: "ok  ", WARN: "WARN", FAIL: "FAIL"}[check["verdict"]]
        served = f" (served as {check['served_as']})" if check["served_as"] else ""
        lines.append(f"{mark}     {check['model']}{served}")
        for reason in check["reasons"]:
            lines.append(f"         - {reason}")
        if check["replacement"]:
            lines.append(f"         - newest active in its line: {check['replacement']}")
        lines.append(f"         named at: {', '.join(check['uses'])}")
    probe_view = view.get("probe")
    if probe_view:
        if probe_view["fault"]:
            lines.append(f"PROBE    FAIL {probe_view['model'] or '-'}: {probe_view['fault']}")
        else:
            lines.append(f"PROBE    ok {probe_view['model']} in {probe_view['seconds']} s, stop {probe_view['stop_reason']}; "
                         f"ledger +${probe_view['ledger_spent_usd']:.6f} spent, "
                         f"{probe_view['ledger_held_usd']:+.6f} still held")
    lines.append(f"VERDICT  {view['verdict']}")
    return "\n".join(lines)


#: Exit codes: all ok; a warning; a model fails; the key or account fails; the check itself failed.
EXIT_OK, EXIT_WARN, EXIT_MODEL, EXIT_ACCOUNT, EXIT_INTERNAL = 0, 1, 2, 3, 4


def exit_code(view: Mapping[str, Any]) -> int:
    if "withheld" in view:
        return EXIT_INTERNAL
    if view.get("account", {}).get("state") != OK:
        return EXIT_ACCOUNT
    return {OK: EXIT_OK, WARN: EXIT_WARN}.get(str(view.get("verdict")), EXIT_MODEL)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.core.byok_preflight",
                                     description="Check the Claude key against every model the policy names.")
    parser.add_argument("--live-probe", action="store_true",
                        help="also send one tiny priced request through paid_call (it is spent and recorded)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--env", type=Path, default=None, help="the .env to read the key from (default: JARVIS's own)")
    args = parser.parse_args(argv)

    # The SDK and its HTTP client log requests at debug; none of that leaves here.
    for name in ("anthropic", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        from backend.core.env_bootstrap import load_env_once

        load_env_once(args.env)
        view = shown(asyncio.run(_run(args.live_probe)))
    except Exception as exc:  # noqa: BLE001 -- one scrubbed line, never a traceback that may carry the key
        print(_scrubbed_line(f"byok_preflight could not run: {type(exc).__name__}: {exc}"), file=sys.stderr)
        return EXIT_INTERNAL
    print(json.dumps(view, indent=2, default=str) if args.json else render(view))
    return exit_code(view)


def _scrubbed_line(text: str) -> str:
    from backend.core.ouroboros.governance.paid_lanes import lane_credential
    from backend.core.voice_memory import scrub

    key = lane_credential(PROVIDER)
    clean, _ = scrub(text[:500], frozenset({key}) if key else frozenset())
    return WITHHELD if key and key in clean else clean


async def _run(live_probe: bool) -> Report:
    try:
        return await verify(live_probe=live_probe)
    finally:
        if live_probe:
            from backend.core import spend_ledger

            await spend_ledger.close_ledger()


if __name__ == "__main__":
    sys.exit(main())
