"""dw_catalog_file - DoubleWord's cached model catalogue: where it is and how it is read.

O+V's ``dw_catalog_client`` fetches DW's ``/models`` and keeps a snapshot on
disk; the desktop engine needs only the prices in it (what a look cost,
``ghost_watch``), and a consumer build carries no O+V
(docs/architecture/desktop_distribution.md D2;
reports/ferrari-pr2-audit-2026-11-25.md §4). So the FILE -- its location,
its schema version, its JSON -- is named here, and O+V's snapshot type reads
it through this module: one format, one reader.

Stdlib only; nothing here imports O+V. NEVER raises.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import json
import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

#: The cached snapshot's schema; a file of any other version is a cache miss.
SCHEMA_VERSION = "dw_catalog.1"
#: Where the cache is, when declared (tests and hosts that keep it elsewhere).
PATH_ENV = "JARVIS_DW_CATALOG_PATH"
#: Its name in the developer workspace otherwise.
FILENAME = "dw_catalog.json"
#: A model record's price fields (USD per million tokens).
PRICE_IN, PRICE_OUT = "pricing_in_per_m_usd", "pricing_out_per_m_usd"


def cache_path() -> Path:
    """``JARVIS_DW_CATALOG_PATH``, else ``dw_catalog.json`` in the developer
    workspace (``state_dirs.workspace_dir``)."""
    raw = (os.environ.get(PATH_ENV) or "").strip()
    if raw:
        return Path(raw)

    return state_dirs.workspace_dir() / FILENAME


def payload(text: Any) -> Optional[Dict[str, Any]]:
    """The snapshot's JSON as a mapping, or None when *text* is not JSON, not
    a mapping, or of another schema version."""
    try:
        found = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(found, Mapping) or found.get("schema_version") != SCHEMA_VERSION:
        return None
    return dict(found)


def read(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """The cached snapshot's payload, or None when it is missing or unreadable."""
    where = path or cache_path()
    try:
        return payload(where.read_text(encoding="utf-8"))
    except OSError:
        return None


def _price(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def model_prices(model_id: str, path: Optional[Path] = None) -> Tuple[Optional[float], Optional[float]]:
    """*model_id*'s input and output prices (USD per million tokens) from the
    cached snapshot; ``(None, None)`` when there is no snapshot or no such
    model, and None for a price the catalogue does not give."""
    found = read(path)
    models = found.get("models") if found else None
    for record in models if isinstance(models, list) else ():
        if isinstance(record, Mapping) and record.get("model_id") == model_id:
            return _price(record.get(PRICE_IN)), _price(record.get(PRICE_OUT))
    return None, None


__all__ = ["FILENAME", "PATH_ENV", "PRICE_IN", "PRICE_OUT", "SCHEMA_VERSION", "cache_path", "model_prices",
           "payload", "read"]
