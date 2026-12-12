"""Exercise 2.2 — J-Prime's adapter registry as a state machine with save points (§5.5, Key code 3).

J-Prime keeps, per served model, a *record* (``versions.json``: ``active``, ``previous``, ``trial``
and an append-only list of versions) and a *serving file* (``models.yaml``: which adapters each
name loads). The real code is ``jarvis-prime/jarvis_prime/engine/adapter_registry.py``
(``AdapterRegistry`` :136, ``publish`` :328, ``activate`` :376, ``rollback`` :406, ``reject`` :413,
``reconcile`` :209, ``_abandon`` :191). Implement the in-memory model below so that it agrees with
the real registry on every sequence of operations, failures included. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-ii -k ex_2_2
Use only the standard library.

What is left out: GGUF validation, sha256 checks and the base-name check (publish here never
fails), timestamps, reasons, the ``defaults`` and ``base_model`` fields, and every model but one.
A version's adapter file is modelled by its version id; the model's original adapter (the
Ollama-store blob, owned by another store and never deleted) is ``ORIGIN_ADAPTERS``.

THE PERSISTENCE RULE. The real registry re-reads ``versions.json`` at the start of every call and
writes it only at its save points (``_save_versions``). Model that: every operation works on a
COPY of ``self.record`` and assigns it back only at the save points listed in its docstring. An
exception discards the uncommitted copy. Writes to ``self.declared`` (the serving file) and
deletions from ``self.files`` happen immediately where they are listed and are never undone.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Set, Tuple

DEFAULT_TAG = "latest"                     # model_store._DEFAULT_TAG
TRIAL_SUFFIX = "-trial"                    # adapter_registry.py:78
TRIAL, VERIFIED, REJECTED, ABANDONED = "trial", "verified", "rejected", "abandoned"   # :96
ORIGIN = "origin"                          # the version recorded at the first publish (:351-358)
ORIGIN_ADAPTERS: Tuple[str, ...] = ("origin-blob",)


class AdapterRejected(ValueError):
    """The registry refused an operation (the HTTP layer maps it to 422)."""


def canonical_name(name: str) -> str:
    """``model_store.canonical_name``: strip; add ``:latest`` when the last path segment has no tag.

    ``"qwen3-coder"`` -> ``"qwen3-coder:latest"``; ``"ns/m:30b"`` unchanged; ``""`` stays ``""``.
    """
    raise NotImplementedError


def trial_name(name: str) -> str:
    """``qwen3-coder-ov:30b`` -> ``qwen3-coder-ov:30b-trial`` (the tag gains the suffix)."""
    raise NotImplementedError


def model_of(name: str) -> str:
    """The model a possibly-trial name belongs to: the canonical name minus a trailing ``-trial``."""
    raise NotImplementedError


class Registry:
    """One model's registry.

    State:
      * ``self.record`` -- None before the first publish, else a dict
        ``{"active": str|None, "previous": str|None, "trial": str|None, "versions": [entry, ...]}``,
        each entry ``{"version": str, "status": str|None, "adapters": tuple}``.
        The origin entry has status None and adapters ``ORIGIN_ADAPTERS``.
      * ``self.declared`` -- the serving file: name -> adapters tuple. Absent name: the model's own
        name falls back to the store (``ORIGIN_ADAPTERS``); the trial name is not served at all.
      * ``self.files`` -- the adapter files the registry owns that still exist (version ids).
    """

    def __init__(self, model: str = "qwen3-coder-ov:30b") -> None:
        self.model = canonical_name(model)
        self.trial_name = trial_name(self.model)
        self.record: Optional[Dict[str, Any]] = None
        self.declared: Dict[str, Tuple[str, ...]] = {}
        self.files: Set[str] = set()

    # -- queries (given) ---------------------------------------------------
    def served(self, name: str) -> Optional[Tuple[str, ...]]:
        """What a request for ``name`` would load, or None (HTTP 404)."""
        name = canonical_name(name)
        if name in self.declared:
            return self.declared[name]
        return ORIGIN_ADAPTERS if name == self.model else None

    def entry(self, version: str) -> Optional[Dict[str, Any]]:
        if self.record is None:
            return None
        return next((v for v in self.record["versions"] if v["version"] == version), None)

    # -- operations (to write) ---------------------------------------------
    def publish(self, version: str) -> Dict[str, Any]:
        """Record ``version`` (a fresh id) as the model's one TRIAL. Never raises here.

        On a copy S of the record (a fresh ``{active: None, previous: None, trial: None,
        versions: []}`` when there is none):
          1. If S has no versions: append the origin entry and set ``S.active = ORIGIN``.
          2. If S has an open trial, abandon it (see ``_abandon``).
          3. Add the file ``version``; append ``{version, TRIAL, (version,)}``; ``S.trial = version``.
          4. SAVE S. Then ``declared[trial_name] = (version,)``.
        Returns ``{"version", "active", "status": TRIAL}``. The model's own name is never touched.
        """
        raise NotImplementedError

    def _abandon(self, s: Dict[str, Any]) -> Optional[str]:
        """End ``s``'s open trial (``adapter_registry.py:191-207``), in place on ``s``.

        No trial: return None. Else: delete its files from ``self.files``; set its entry's status to
        ABANDONED and adapters to ``()``; ``s.trial = None``; remove ``trial_name`` from
        ``self.declared`` (if present). Return the abandoned version.
        """
        raise NotImplementedError

    def activate(self, version: str, verification: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Serve ``version`` under the model's own name.

        On a copy S: raise if there is no such entry, or its status is REJECTED or ABANDONED.
        If its status is TRIAL it needs ``verification``: a non-empty dict, else raise; then status
        VERIFIED and ``S.trial = None``. Then: if ``S.active != version``, ``S.previous = S.active``;
        ``S.active = version``. SAVE S. Then ``declared[model] = entry adapters`` and remove
        ``trial_name`` from ``declared`` (whatever was activated). Returns
        ``{"active", "previous"}``. A version with status None or VERIFIED needs no evidence.
        """
        raise NotImplementedError

    def rollback(self) -> Dict[str, Any]:
        """Reactivate ``previous`` (raise when there is none): ``activate(previous)``. One step of undo."""
        raise NotImplementedError

    def reject(self, version: str) -> Dict[str, Any]:
        """Refuse ``version`` for good, in this order (``adapter_registry.py:418-447``):

          1. On a copy S: raise if there is no such entry.
          2. If ``S.trial == version``: ``S.trial = None`` and remove ``trial_name`` from ``declared``.
          3. If ``version == ORIGIN``: raise (origin is never deleted).
          4. Delete the entry's files; status REJECTED; adapters ``()``.
          5. If ``S.active == version``: ``good`` = entries whose status is not REJECTED (in list
             order); target = ``S.previous`` if some good entry has that version, else the last good
             entry's version, else None. None: raise. Otherwise SAVE S, then ``activate(target)``
             (which may itself raise, leaving the save in place), then S = a fresh copy of the record.
          6. If ``S.previous == version``: ``S.previous = None``. SAVE S.
        Returns ``{"rejected", "active", "restored"}`` where ``restored`` is activate's return value
        or None.
        """
        raise NotImplementedError

    def reconcile(self) -> List[Dict[str, Any]]:
        """Boot (``adapter_registry.py:209-250``). No record: return [].

        Snapshot ``have = declared.get(model, ())`` and whether the model is declared, BEFORE
        anything changes. Then, on a copy S: if a trial is open, abandon it, SAVE S, and report
        ``{"abandoned": version}``. If the active version has an entry, ``want`` = its adapters; if
        ``have != want`` and (the model was declared or ``S.active != ORIGIN``), set
        ``declared[model] = want`` and report ``{"restored": S.active}``. Returns the reports in that order.
        """
        raise NotImplementedError
