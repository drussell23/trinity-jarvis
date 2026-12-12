"""Reference solution for Exercise 2.2."""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Set, Tuple

DEFAULT_TAG = "latest"
TRIAL_SUFFIX = "-trial"
TRIAL, VERIFIED, REJECTED, ABANDONED = "trial", "verified", "rejected", "abandoned"
ORIGIN = "origin"
ORIGIN_ADAPTERS: Tuple[str, ...] = ("origin-blob",)


class AdapterRejected(ValueError):
    """The registry refused an operation (the HTTP layer maps it to 422)."""


def canonical_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        return name
    last = name.rsplit("/", 1)[-1]
    return name if ":" in last else f"{name}:{DEFAULT_TAG}"


def trial_name(name: str) -> str:
    repo, tag = canonical_name(name).rsplit(":", 1)
    return f"{repo}:{tag}{TRIAL_SUFFIX}"


def model_of(name: str) -> str:
    canon = canonical_name(name)
    return canon[: -len(TRIAL_SUFFIX)] if canon.endswith(TRIAL_SUFFIX) else canon


class Registry:
    def __init__(self, model: str = "qwen3-coder-ov:30b") -> None:
        self.model = canonical_name(model)
        self.trial_name = trial_name(self.model)
        self.record: Optional[Dict[str, Any]] = None
        self.declared: Dict[str, Tuple[str, ...]] = {}
        self.files: Set[str] = set()

    def served(self, name: str) -> Optional[Tuple[str, ...]]:
        name = canonical_name(name)
        if name in self.declared:
            return self.declared[name]
        return ORIGIN_ADAPTERS if name == self.model else None

    def entry(self, version: str) -> Optional[Dict[str, Any]]:
        if self.record is None:
            return None
        return next((v for v in self.record["versions"] if v["version"] == version), None)

    # A fresh working copy each call, as the real registry re-reads versions.json each call.
    def _load(self) -> Dict[str, Any]:
        if self.record is None:
            return {"active": None, "previous": None, "trial": None, "versions": []}
        return copy.deepcopy(self.record)

    def _save(self, s: Dict[str, Any]) -> None:
        self.record = copy.deepcopy(s)

    @staticmethod
    def _find(s: Dict[str, Any], version: str) -> Optional[Dict[str, Any]]:
        return next((v for v in s["versions"] if v["version"] == version), None)

    def publish(self, version: str) -> Dict[str, Any]:
        s = self._load()
        if not s["versions"]:
            s["versions"].append({"version": ORIGIN, "status": None, "adapters": ORIGIN_ADAPTERS})
            s["active"] = ORIGIN
        if s.get("trial"):
            self._abandon(s)                      # one trial at a time: a new one supersedes it
        self.files.add(version)
        s["versions"].append({"version": version, "status": TRIAL, "adapters": (version,)})
        s["trial"] = version
        self._save(s)                             # the record first ...
        self.declared[self.trial_name] = (version,)   # ... then the serving entry
        return {"version": version, "active": s["active"], "status": TRIAL}

    def _abandon(self, s: Dict[str, Any]) -> Optional[str]:
        version = s.get("trial")
        if not version:
            return None
        for v in s["versions"]:
            if v["version"] == version:
                for f in v["adapters"]:
                    self.files.discard(f)
                v["status"], v["adapters"] = ABANDONED, ()
        s["trial"] = None
        self.declared.pop(self.trial_name, None)
        return version

    def activate(self, version: str, verification: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        s = self._load()
        e = self._find(s, version)
        if e is None:
            raise AdapterRejected(f"no version {version!r}")
        if e["status"] in (REJECTED, ABANDONED):
            raise AdapterRejected(f"version {version} was {e['status']}")
        if e["status"] == TRIAL:
            if not isinstance(verification, dict) or not verification:
                raise AdapterRejected(f"{version} is an unverified trial")
            e["status"] = VERIFIED
            s["trial"] = None
        prev = s.get("active")
        if prev != version:
            s["previous"] = prev
        s["active"] = version
        self._save(s)
        self.declared[self.model] = tuple(e["adapters"])
        self.declared.pop(self.trial_name, None)   # dropped whatever was activated
        return {"active": version, "previous": s.get("previous")}

    def rollback(self) -> Dict[str, Any]:
        prev = self._load().get("previous")
        if not prev:
            raise AdapterRejected("nothing to roll back to")
        return self.activate(prev)

    def reject(self, version: str) -> Dict[str, Any]:
        s = self._load()
        e = self._find(s, version)
        if e is None:
            raise AdapterRejected(f"no version {version!r}")
        if s.get("trial") == version:
            s["trial"] = None
            self.declared.pop(self.trial_name, None)   # immediate: not undone by a later raise
        if version == ORIGIN:
            raise AdapterRejected("origin is never deleted")
        for f in e["adapters"]:
            self.files.discard(f)                      # immediate as well
        e["status"], e["adapters"] = REJECTED, ()
        restored = None
        if s.get("active") == version:
            good = [v for v in s["versions"] if v["status"] != REJECTED]
            prev = s.get("previous")
            target = prev if any(v["version"] == prev for v in good) else (good[-1]["version"] if good else None)
            if target is None:
                raise AdapterRejected("no good version left to serve")
            self._save(s)                  # the rejection is saved BEFORE the fallback is tried
            restored = self.activate(target)
            s = self._load()
        if s.get("previous") == version:
            s["previous"] = None
        self._save(s)
        return {"rejected": version, "active": s.get("active"), "restored": restored}

    def reconcile(self) -> List[Dict[str, Any]]:
        if self.record is None:
            return []
        changed: List[Dict[str, Any]] = []
        was_declared = self.model in self.declared
        have = tuple(self.declared.get(self.model, ()))
        s = self._load()
        if s.get("trial"):
            changed.append({"abandoned": self._abandon(s)})
            self._save(s)
        e = self._find(s, s.get("active"))
        if e is None:
            return changed
        want = tuple(e["adapters"])
        if have != want and (was_declared or s.get("active") != ORIGIN):
            self.declared[self.model] = want
            changed.append({"restored": s.get("active")})
        return changed
