"""
library_logging - how third-party libraries are quieted: each in the way it supports.

WHY
---
Three places quieted "noisy" libraries by setting a level on a list of logger
names, ``transformers`` and ``transformers.modeling_utils`` among them. For
``transformers`` that did the opposite of what was meant, twice over:

* ``transformers`` configures its own root logger when it is imported
  (handler, level from ``TRANSFORMERS_VERBOSITY``, propagation off). A level
  set on ``logging.getLogger("transformers")`` BEFORE the import is
  overwritten by it: the library was never at ERROR.
* ``from_pretrained`` (4.57) reads the level of its OWN module logger,
  ``transformers.modeling_utils`` -- which has none unless somebody sets one
  -- and when it is WARNING or above it verifies a tensor-parallel plan no
  model here has, and reports every layer as "not sharded". Setting that
  logger to ERROR is what switched the report on: "The following layers were
  not sharded: encoder.layer.*..." printed at every model load, raw (through
  the library's own handler), in every boot.

Measured (transformers 4.57.6, all-MiniLM-L6-v2): untouched -> no report;
levels set on its loggers -> the report, with the library still at WARNING;
``TRANSFORMERS_VERBOSITY=error`` -> no report, the library at ERROR.

WHAT
----
:func:`quiet_libraries` takes ``{logger name: level}``. A library that uses
plain ``logging`` gets the level. A library with a verbosity switch of its
own (``transformers``) is quieted THROUGH it and no level is put on any of
its loggers: the environment variable it reads at import (kept if the
operator already set one), and its ``set_verbosity`` when it is already
imported. A leaf module (stdlib only); never imports the libraries it
quiets. NEVER raises.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import Callable, Dict, Mapping

#: Libraries quieted through a switch of their own: package name -> how.
#: ``set`` is given the quietest level asked for any of the package's loggers.
_OWN_VERBOSITY: Dict[str, Callable[[int], None]] = {}


def _own(package: str) -> Callable[[Callable[[int], None]], Callable[[int], None]]:
    def register(how: Callable[[int], None]) -> Callable[[int], None]:
        _OWN_VERBOSITY[package] = how
        return how
    return register


@_own("transformers")
def _quiet_transformers(level: int) -> None:
    """``TRANSFORMERS_VERBOSITY`` for an import still to come (the operator's
    own value stands), ``set_verbosity`` for a library already imported."""
    name = logging.getLevelName(level)
    if isinstance(name, str) and not name.startswith("Level "):
        os.environ.setdefault("TRANSFORMERS_VERBOSITY", name.lower())
    module = sys.modules.get("transformers")
    if module is not None:
        from transformers.utils import logging as transformers_logging
        transformers_logging.set_verbosity(level)


def _owner(logger_name: str) -> str:
    """The package with its own verbosity that *logger_name* belongs to, or ''."""
    package = (logger_name or "").split(".", 1)[0]
    return package if package in _OWN_VERBOSITY else ""


def quiet_libraries(levels: Mapping[str, int]) -> None:
    """Quiet each library in *levels* (``{logger name: level}``) the way it
    supports (module docstring). The root logger is the program's own, not a
    library's: its level is never set here."""
    own: Dict[str, int] = {}
    for logger_name, level in levels.items():
        try:
            if logging.getLogger(logger_name) is logging.getLogger():
                continue
            package = _owner(logger_name)
            if package:
                own[package] = max(own.get(package, level), level)      # the quietest asked for
            else:
                logging.getLogger(logger_name).setLevel(level)
        except Exception:  # noqa: BLE001 -- quieting a library never stops what asked for it
            continue
    for package, level in own.items():
        try:
            _OWN_VERBOSITY[package](level)
        except Exception:  # noqa: BLE001
            continue


__all__ = ["quiet_libraries"]
