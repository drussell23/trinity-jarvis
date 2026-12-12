"""Where the assistant's code reaches a paid model provider -- read from the source.

Every paid call the assistant makes is meant to leave through ONE seam
(``backend.core.voice_brain_lane.paid_call``): the operator's switches, the
one price table, the shared spend ledger and the redactor, in that order.
And every model it names is meant to be named in ONE place
(``brain_selection_policy.yaml``). This module finds what still does
otherwise, in four kinds:

* ``model_id`` -- a Claude or DoubleWord model id written into code;
* ``client`` -- a provider client built directly (``Anthropic(...)``,
  ``AsyncAnthropic(...)``, ``DoublewordProvider(...)``);
* ``key_read`` -- a provider's API-key variable named in code;
* ``endpoint`` -- a provider's API host written into code.

The scope is the assistant: ``backend/`` and ``unified_supervisor.py``,
without the seam and the price reader themselves, and without the Ouroboros
engine (``backend/core/ouroboros/``), which names its models and endpoints
in its own provider code. The engine's Claude calls are on the seam all the
same, by another guard: its ONE client factory returns a metered client
(``governance/metered_claude.py``), and
``tests/governance/test_metered_claude.py`` reads the engine's source for any
other Anthropic client.
Docstrings are not code and are not counted.

The baseline (``paid_egress_baseline.json``) is what was there when the
guard began. ``tests/core/test_single_model_routing_seam.py`` fails on
anything new and on any count that went UP; when a count goes down the
baseline is lowered with ``python -m tests.paid_egress --tighten``.
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, Tuple

ROOT = Path(__file__).resolve().parents[1]
BASELINE = Path(__file__).with_name("paid_egress_baseline.json")
KINDS = ("model_id", "client", "key_read", "endpoint")

SEAM = frozenset({"backend/core/voice_brain_lane.py", "backend/core/paid_prices.py"})
#: The paid-lane authority names which variable holds each lane's key (its
#: ``PaidLane`` declarations; ``lane_credential`` is the one place they are
#: read) -- its ``key_read`` count is its job, held by the routing-seam test
#: to exactly one per paid lane. Every other kind still counts there. It moved
#: here from O+V (out of scope) in Ferrari PR2-2b.
KEY_AUTHORITY = "backend/core/paid_lanes.py"
_OUT_OF_SCOPE = ("backend/core/ouroboros/",)

_CLAUDE_ID = re.compile(r"(?i)^claude-(?:instant|haiku|sonnet|opus|fable|mythos|\d)[\w.-]*$")
_DW_ID = re.compile(r"(?i)^(?:deepseek-ai|zai-org|qwen|moonshotai|nvidia|meta-llama|mistralai|openai|google)"
                    r"/[\w.-]+$")
_CLIENTS = frozenset({"Anthropic", "AsyncAnthropic", "DoublewordProvider"})
_KEYS = frozenset({"ANTHROPIC_API_KEY", "DOUBLEWORD_API_KEY"})
_HOSTS = ("api.anthropic.com", "api.doubleword.ai")


def in_scope(rel: str) -> bool:
    if not rel.endswith(".py") or rel in SEAM:
        return False
    if rel == "unified_supervisor.py":
        return True
    return rel.startswith("backend/") and not rel.startswith(_OUT_OF_SCOPE)


def tracked() -> Iterable[str]:
    out = subprocess.run(["git", "ls-files", "--", "backend", "unified_supervisor.py"], cwd=ROOT,
                         capture_output=True, text=True, timeout=120).stdout.split()
    return [rel for rel in out if in_scope(rel)]


def _docstrings(tree: ast.AST) -> set:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def count_source(text: str) -> Counter:
    counts: Counter = Counter()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return counts
    docs = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            value = node.value.strip()
            if _CLAUDE_ID.match(value) or _DW_ID.match(value):
                counts["model_id"] += 1
            elif value in _KEYS:
                counts["key_read"] += 1
            elif any(host in value for host in _HOSTS):
                counts["endpoint"] += 1
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in _CLIENTS:
                counts["client"] += 1
    return counts


# ---------------------------------------------------------------- unpriced models (Claude and DoubleWord)
#: Where an unpriced model id is counted: everywhere code runs, the engine included
#: (a model Anthropic retired fails wherever it is sent from).
UNPRICED_BASELINE = Path(__file__).with_name("unpriced_models_baseline.json")


def unpriced_model_ids(text: str, priced: Iterable[str]) -> Counter:
    """The paid model ids (Claude, and the ``org/model`` form DoubleWord
    serves) written in *text*'s code (not its docstrings) that the price
    table does not price -- retired, or never real. Each is a request that
    fails the day it is sent (claude-sonnet-4-20250514, sent until 2026-11-23
    after its 2026-06-15 retirement; Qwen3.5-35B, asked for at every boot
    until 2026-12-03). The ban list is the price table itself: nothing here
    names a retired model."""
    known = set(priced)
    found: Counter = Counter()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return found
    docs = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            value = node.value.strip()
            if (_CLAUDE_ID.match(value) or _DW_ID.match(value)) and value not in known:
                found[value] += 1
    return found


def priced_everywhere() -> Tuple[str, ...]:
    """Every model the price table prices, on either paid lane."""
    from backend.core import paid_prices

    return tuple(paid_prices.priced_models("claude")) + tuple(paid_prices.priced_models("doubleword"))


def scan_unpriced(priced: Iterable[str]) -> Dict[str, int]:
    """Per file of ``backend/`` and ``unified_supervisor.py``: how many
    unpriced model ids its code names."""
    priced = tuple(priced)
    out = subprocess.run(["git", "ls-files", "--", "backend", "unified_supervisor.py"], cwd=ROOT,
                         capture_output=True, text=True, timeout=120).stdout.split()
    found: Dict[str, int] = {}
    for rel in out:
        if not rel.endswith(".py"):
            continue
        try:
            text = (ROOT / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        n = sum(unpriced_model_ids(text, priced).values())
        if n:
            found[rel] = n
    return found


def scan() -> Dict[str, Dict[str, int]]:
    found: Dict[str, Dict[str, int]] = {}
    for rel in tracked():
        try:
            text = (ROOT / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        counts = count_source(text)
        if rel == KEY_AUTHORITY:
            counts.pop("key_read", None)
        if counts:
            found[rel] = {k: counts[k] for k in KINDS if counts[k]}
    return found


def load_baseline(path: Path = BASELINE) -> Dict[str, Dict[str, int]]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write_baseline(found: Dict[str, Dict[str, int]], path: Path = BASELINE) -> None:
    path.write_text(json.dumps(dict(sorted(found.items())), indent=1, sort_keys=True) + "\n", encoding="utf-8")


def main(argv) -> int:
    found = scan()
    if "--tighten" in argv:
        base = load_baseline()
        lowered = {rel: {k: min(n, base.get(rel, {}).get(k, 0)) for k, n in kinds.items()}
                   for rel, kinds in found.items()}
        lowered = {rel: {k: n for k, n in kinds.items() if n} for rel, kinds in lowered.items()}
        write_baseline({rel: kinds for rel, kinds in lowered.items() if kinds})
        return 0
    if "--write" in argv:              # only when the guard is first set up
        write_baseline(found)
        return 0
    if "--unpriced" in argv:           # the unpriced-model baseline, lowered or first written
        from backend.core import paid_prices
        now = scan_unpriced(priced_everywhere())
        base = json.loads(UNPRICED_BASELINE.read_text(encoding="utf-8")) if UNPRICED_BASELINE.exists() else now
        kept = {rel: min(n, base.get(rel, 0)) for rel, n in now.items() if min(n, base.get(rel, 0))}
        UNPRICED_BASELINE.write_text(json.dumps(dict(sorted(kept.items())), indent=1) + "\n", encoding="utf-8")
        return 0
    totals = Counter()
    for kinds in found.values():
        totals.update(kinds)
    print(f"{len(found)} file(s): " + ", ".join(f"{k} {totals[k]}" for k in KINDS))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
