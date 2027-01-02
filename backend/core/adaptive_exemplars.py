"""
adaptive_exemplars - one index of labelled examples that learns what it may say.

WHY
---
Twice a question about the user's words was answered from sentences written
into the code: the spatial router's example lists (2026-11-12), and the
first ``turn_kind`` (2026-11-23), which decided whether to acknowledge a
request from 62 phrases its author made up. A list in the code does not
follow a capability that was added yesterday, nor how THIS user words
things, and nobody ever measured how often it was right.

WHAT
----
:class:`AdaptiveExemplarIndex` holds, for one question (its *name*) and its
answers (its *labels*), two kinds of evidence, all of it on this Mac:

* DEFINITIONS -- what the system declares about itself (a capability: its
  name, its summary, its arguments, its traits), given by the caller as
  :class:`Definition`. Their text is embedded once and kept in the cache
  folder under a hash of the text and the embedding model, so they are
  embedded again only when a capability changes.
* EXEMPLARS -- what a user really said, labelled by what really happened
  (:meth:`admit`). One per distinct wording (said again, it is refreshed);
  at most ``pool_per_label`` of each label, the oldest dropped first; kept
  as VECTORS in the data folder, never as words.

:meth:`decide` scores words against each kind of evidence apart:

    margin = likeness to the label asked about - likeness to every other label

and answers yes only when a kind's margin reaches the margin THAT KIND HAS
EARNED. Nothing here is a threshold somebody chose: each kind's margin is
found by testing it on the real exemplars (:meth:`_calibrate`) -- the
smallest margin at which the answer would have been right at least
``target_precision`` of the time. Each exemplar is tested AS IT ARRIVED:
against only what had been said before it. (Holding each out against all
the others was tried first and flattered the index: the same request said
three ways vouches for itself. Replayed over 64 recorded turns it claimed
85 in 100 and was right 3 times in 8, 2026-11-23.) The estimate counts what
it has not seen as doubt (one unseen hit and one unseen miss in each class,
weighed by how often each class occurs -- and a label is never taken to be
commoner than the others together, however lopsided the turns so far), so
with little evidence, or evidence of one class mostly, no margin is earned
and the index ABSTAINS.
Old evidence counts for less (``half_life_s``): what is no longer confirmed
stops being said.

Declared text and spoken words are different registers ("Bring an
application to the front, moving to the Space it is on" / "switch to
chrome"), and an embedding places a sentence partly by its register. Each
kind is therefore centred on its own mean before the two are compared, and
-- measured on 69 recorded turns, 2026-11-23 -- declared text alone still
told work from talk only 50 to 75 times in 100 at any margin. So it is one
kind of evidence among two, held to the same proof as the other, and until
real turns prove it, it decides nothing.

LIFECYCLE
---------
Everything that reads a file, embeds or calibrates is a blocking method
(``load``, ``define``, ``admit_many``, ``keep_only``, ``save``): the caller
runs them on a worker thread, at boot and after a turn has ended. Each one
ends by swapping in a new immutable snapshot. A live turn calls
:meth:`classify`: its words are embedded on a worker thread, and the lookup
is arithmetic on the snapshot in RAM. An index that has not been loaded
answers "not known" at once -- asking never loads anything.

NEVER raises out of ``decide``/``classify``.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

#: The two kinds of evidence.
DECLARED, SAID = "declared", "said"
#: The embedder's lanes (``embedder.lanes``): a live turn's, and everything else's.
INTERACTIVE, BACKGROUND = "interactive", "background"
_SCHEMA = "adaptive_exemplars.1"


@dataclass(frozen=True)
class Definition:
    """One thing the system declares about itself."""

    key: str
    label: str
    #: What describes it, each embedded on its own (a summary, its arguments).
    texts: Tuple[str, ...]
    traits: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Exemplar:
    """Words a user said, and what they turned out to be."""

    text: str
    label: str
    at: float
    #: What it was learned from (a command id): how the caller finds out
    #: later whether it may still be kept (:meth:`AdaptiveExemplarIndex.keep_only`).
    ref: str = ""
    traits: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Decision:
    """The answer to "are these words *label*?": ``yes`` only when a kind of
    evidence reached the margin it has earned; otherwise abstained, and why."""

    yes: bool
    label: str
    why: str
    #: kind -> (likeness to the label, likeness to the others, margin needed).
    by_kind: Mapping[str, Tuple[float, float, float]] = field(default_factory=dict)

    @property
    def margin(self) -> float:
        """The widest margin any kind of evidence found (-1.0: none could say)."""
        return max((a - b for a, b, _ in self.by_kind.values()), default=-1.0)


def _embedder() -> Any:
    try:
        from backend.core.embedder import shared
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core.embedder import shared  # type: ignore[no-redef]
    return shared


def _batch() -> int:
    """How many texts the embedder takes at once (``embedder.max_batch_size``)."""
    try:
        from backend.core import policy_file
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core import policy_file  # type: ignore[no-redef]
    return max(1, int(policy_file.section("embedder")["max_batch_size"]))


def wording(text: str) -> str:
    """The key of a wording: the same words, however spaced or cased."""
    return hashlib.sha256(" ".join(str(text or "").lower().split()).encode("utf-8")).hexdigest()[:24]


def _unit(rows: Any) -> np.ndarray:
    m = np.asarray(rows, dtype=np.float32)
    if m.ndim == 1:
        m = m[None, :]
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(norms > 0, norms, 1.0)


def _top(sims: np.ndarray, k: int) -> float:
    """The mean of the *k* closest (of all there are, when fewer); 0.0 for none."""
    if sims.size == 0:
        return 0.0
    if sims.size <= k:
        return float(sims.mean())
    return float(np.partition(sims, -k)[-k:].mean())


@dataclass(frozen=True)
class _Snapshot:
    """Everything a lookup reads. Never changed once built."""

    labels: Tuple[str, ...]
    neighbours: int
    #: Declared text: vectors centred on their own mean, and each one's label.
    declared: np.ndarray
    declared_labels: Tuple[str, ...]
    declared_centre: Optional[np.ndarray]
    #: What was said: vectors as embedded, their labels, and their mean.
    said: np.ndarray
    said_labels: Tuple[str, ...]
    said_centre: Optional[np.ndarray]
    #: (kind, label) -> the margin that kind has earned for that label (inf: none).
    needed: Mapping[Tuple[str, str], float]
    #: (kind, label) -> the precision shown at that margin, for the record.
    shown: Mapping[Tuple[str, str], float]

    def likeness(self, kind: str, vector: np.ndarray, label: str,
                 among: Optional[np.ndarray] = None) -> Optional[Tuple[float, float]]:
        """``(to label, to the others)`` by *kind* of evidence, or None when
        that kind has nothing of the label or nothing of any other. *among*:
        the only exemplars to compare with (a test of one exemplar against
        what was said before it)."""
        if kind == SAID:
            matrix, labels, query = self.said, self.said_labels, vector
        else:
            matrix, labels = self.declared, self.declared_labels
            if self.declared_centre is None or self.said_centre is None:
                return None                         # no spoken evidence to centre a spoken query on
            query = _unit(vector - self.said_centre)[0]
        if not len(labels):
            return None
        sims = matrix @ query
        mine = np.fromiter((l == label for l in labels), dtype=bool, count=len(labels))
        rest = ~mine
        if among is not None and kind == SAID:
            mine, rest = mine & among, rest & among
        if not mine.any() or not rest.any():
            return None
        return _top(sims[mine], self.neighbours), _top(sims[rest], self.neighbours)


class AdaptiveExemplarIndex:
    """See the module docstring."""

    def __init__(self, name: str, labels: Sequence[str], *,
                 embed: Optional[Callable[[List[str]], Any]] = None, model: str = "",
                 cache_dir: Optional[Path] = None, data_dir: Optional[Path] = None,
                 pool_per_label: int = 256, half_life_s: float = 30 * 86400.0, neighbours: int = 2,
                 target_precision: float = 0.95, clock: Callable[[], float] = time.time) -> None:
        if len(set(labels)) < 2:
            raise ValueError("an index tells at least two labels apart")
        self.name, self.labels = name, tuple(labels)
        self._embed_fn = embed
        #: The space everything here is in (the embedder's digest, or the given one's name); "" until it is named.
        self._space = (model or "given") if embed is not None else ""
        #: What was kept in another space: its source -> (label, traits). Learned again from the turns
        #: themselves (``turn_kind.relearn``); until then the file is left as it is.
        self.orphans: Dict[str, Tuple[str, Tuple[str, ...]]] = {}
        self._cache_dir, self._data_dir = cache_dir, data_dir
        self.pool_per_label = max(int(pool_per_label), 1)
        self.half_life_s = max(float(half_life_s), 1.0)
        self.neighbours = max(int(neighbours), 1)
        self.target_precision = min(max(float(target_precision), 0.5), 0.999)
        self._clock = clock
        self._guard = threading.Lock()                  # one writer at a time; readers take the snapshot
        self._definitions: List[Tuple[Definition, np.ndarray]] = []
        #: wording key -> [label, vector, at, ref, traits]
        self._pool: Dict[str, List[Any]] = {}
        self._snap: Optional[_Snapshot] = None
        self._loaded = False
        self._dirty = False

    # -- where it lives -----------------------------------------------------------------
    def _dir(self, role: str) -> Path:
        given = self._cache_dir if role == "cache" else self._data_dir
        if given is not None:
            given.mkdir(parents=True, exist_ok=True)
            return given
        try:
            from backend.core.state_dirs import get as state_dirs
        except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
            from core.state_dirs import get as state_dirs  # type: ignore[no-redef]
        return state_dirs().ensure(role, "adaptive_exemplars", self.name)

    def _embedded(self, texts: List[str], lane: str) -> Tuple[Any, str]:
        """The vectors of *texts* and the space they are in. Raises when there are none now."""
        if self._embed_fn is not None:
            return self._embed_fn(texts), self._space
        shared = _embedder()
        rows, space = shared.client().embed_named(texts, lane)
        return rows, space.digest

    def _named(self) -> str:
        """The space's name, looked up once. The embedder is not started for it:
        what is kept can be read at boot while nothing new needs a vector."""
        if not self._space:
            self._space = _embedder().space_digest()
        return self._space

    def _vectors(self, texts: Sequence[str], lane: str) -> np.ndarray:
        space, rows, most = self._named(), [], _batch()      # each request has the lane's whole time
        for at in range(0, len(texts), most):
            some = list(texts[at:at + most])
            found, made_in = self._embedded(some, lane)
            if found is None or len(found) != len(some):
                raise RuntimeError("the local embedder is not available")
            if made_in != space:
                raise RuntimeError("the embedder changed its model: what is kept here is in another space")
            rows.append(np.asarray(found, dtype=np.float32))
        return _unit(np.concatenate(rows))

    # -- blocking: definitions ----------------------------------------------------------
    def define(self, definitions: Sequence[Definition]) -> bool:
        """What the system declares now (replacing what it declared before).
        True when their text had to be embedded; False when the cache held
        it. BLOCKING. Labels and traits are not part of the cache's key: a
        definition may change its label without being embedded again."""
        kept = [d for d in definitions if d.label in self.labels and any(t.strip() for t in d.texts)]
        texts = [t for d in kept for t in d.texts if t.strip()]
        model = self._named()
        manifest = hashlib.sha256(json.dumps([model, _SCHEMA, texts], ensure_ascii=False).encode("utf-8")).hexdigest()
        folder = self._dir("cache")
        path = folder / f"declared-{manifest[:32]}.npy"
        embedded = False
        cached: Optional[np.ndarray] = None
        if path.exists():
            try:
                read = np.load(path, allow_pickle=False)
                cached = read if read.shape[0] == len(texts) else None
            except Exception:  # noqa: BLE001 -- an unreadable cache is embedded again
                cached = None
        if cached is None:
            vectors = self._vectors(texts, BACKGROUND) if texts else np.zeros((0, 1), dtype=np.float32)
            embedded = True
            self._write(path, lambda fh: np.save(fh, vectors, allow_pickle=False))
            for old in folder.glob("declared-*.npy"):       # what was declared before is not kept
                if old != path:
                    try:
                        old.unlink()
                    except OSError:
                        pass
        else:
            vectors = cached
        rows: List[Tuple[Definition, np.ndarray]] = []
        at = 0
        for d in kept:
            n = sum(1 for t in d.texts if t.strip())
            rows.append((d, vectors[at:at + n]))
            at += n
        with self._guard:
            self._definitions = rows
            self._rebuild()
        return embedded

    # -- blocking: exemplars ------------------------------------------------------------
    def load(self) -> int:
        """Read the exemplars kept from earlier sessions. How many. BLOCKING.
        Vectors of another space are not used: their sources are in
        :attr:`orphans`. A file that cannot be read is replaced at the next
        save."""
        model = self._named()               # not known now: nothing is loaded, and nothing kept is taken for unreadable
        path = self._dir("data") / "said.npz"
        found: Dict[str, List[Any]] = {}
        if path.exists():
            try:
                with np.load(path, allow_pickle=False) as kept:
                    meta = json.loads(bytes(np.asarray(kept["meta"], dtype=np.uint8)).decode("utf-8"))
                    if meta.get("schema") == _SCHEMA and meta.get("model") != model:
                        self.orphans = {str(row["ref"]): (str(row["label"]), tuple(row.get("traits") or ()))
                                        for row in meta.get("rows") or () if row.get("ref")}
                    elif meta.get("schema") == _SCHEMA:
                        vectors = np.asarray(kept["vectors"], dtype=np.float32)
                        for i, row in enumerate(meta.get("rows") or ()):
                            if row["label"] in self.labels:
                                found[row["key"]] = [row["label"], vectors[i], float(row["at"]),
                                                     str(row.get("ref") or ""), tuple(row.get("traits") or ())]
            except Exception:  # noqa: BLE001 -- learned again from the turns that are still kept
                logger.warning("[Exemplars:%s] what was kept could not be read; starting empty", self.name,
                               exc_info=True)
                found = {}
        with self._guard:
            self._pool = found
            self._loaded = True
            self._bound()
            self._rebuild()
        return len(found)

    def admit_many(self, exemplars: Iterable[Exemplar]) -> int:
        """Keep these (embedded in one batch). How many were new wordings.
        BLOCKING. A wording already kept is refreshed: its label, time and
        source become the newer ones -- what the same words led to most
        recently is what they mean now."""
        wanted = [e for e in exemplars if e.label in self.labels and e.text.strip()]
        if not wanted:
            return 0
        vectors = self._vectors([e.text for e in wanted], BACKGROUND)
        new = 0
        with self._guard:
            for e, vector in zip(wanted, vectors):
                key = wording(e.text)
                held = self._pool.get(key)
                if held is None:
                    new += 1
                elif held[2] > e.at:
                    continue                            # what is kept is newer than this
                self._pool[key] = [e.label, vector, float(e.at), e.ref, tuple(e.traits)]
            self._bound()
            self._dirty = True
            self._rebuild()
        return new

    def admit(self, exemplar: Exemplar) -> bool:
        return bool(self.admit_many([exemplar]))

    def keep_only(self, still_good: Callable[[str], bool]) -> int:
        """Drop every exemplar whose source *still_good* no longer vouches
        for (a turn found later to hold a secret, or cut short). How many
        went. BLOCKING."""
        with self._guard:
            gone = [key for key, held in self._pool.items() if not still_good(held[3])]
            for key in gone:
                del self._pool[key]
            if gone:
                self._dirty = True
                self._rebuild()
        return len(gone)

    def refs(self) -> frozenset:
        """The sources of everything kept."""
        with self._guard:
            return frozenset(held[3] for held in self._pool.values() if held[3])

    def newest(self) -> float:
        with self._guard:
            return max((held[2] for held in self._pool.values()), default=0.0)

    def save(self) -> bool:
        """Write the exemplars if they changed. BLOCKING. Vectors, labels,
        times and sources: never the words. Nothing is written over sources
        that are still to be learned again."""
        with self._guard:
            if not self._dirty or self.orphans:
                return False
            rows = [{"key": key, "label": held[0], "at": held[2], "ref": held[3], "traits": list(held[4])}
                    for key, held in self._pool.items()]
            vectors = (np.stack([held[1] for held in self._pool.values()]) if self._pool
                       else np.zeros((0, 1), dtype=np.float32))
            self._dirty = False
        meta = json.dumps({"schema": _SCHEMA, "model": self._space, "rows": rows})
        self._write(self._dir("data") / "said.npz",
                    lambda fh: np.savez(fh, vectors=vectors,
                                        meta=np.frombuffer(meta.encode("utf-8"), dtype=np.uint8)))
        return True

    @staticmethod
    def _write(path: Path, writer: Callable[[Any], None]) -> None:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(tmp, "wb") as fh:
                writer(fh)
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    # -- the snapshot (called with the guard held) ---------------------------------------
    def _bound(self) -> None:
        for label in self.labels:
            mine = sorted((held[2], key) for key, held in self._pool.items() if held[0] == label)
            for _, key in mine[:max(len(mine) - self.pool_per_label, 0)]:
                del self._pool[key]
                self._dirty = True

    def _rebuild(self) -> None:
        d_rows = [(d.label, v) for d, vectors in self._definitions for v in vectors]
        if d_rows:
            raw = np.stack([v for _, v in d_rows])
            centre: Optional[np.ndarray] = raw.mean(axis=0)
            declared = _unit(raw - centre)
        else:
            centre, declared = None, np.zeros((0, 1), dtype=np.float32)
        held = list(self._pool.values())
        said = np.stack([h[1] for h in held]) if held else np.zeros((0, 1), dtype=np.float32)
        bare = _Snapshot(self.labels, self.neighbours, declared, tuple(l for l, _ in d_rows), centre,
                         said, tuple(h[0] for h in held), said.mean(axis=0) if len(held) > 1 else None, {}, {})
        needed, shown = self._calibrate(bare, [h[2] for h in held])
        self._snap = _Snapshot(bare.labels, bare.neighbours, bare.declared, bare.declared_labels,
                               bare.declared_centre, bare.said, bare.said_labels, bare.said_centre, needed, shown)

    def _calibrate(self, snap: _Snapshot, ats: Sequence[float]
                   ) -> Tuple[Dict[Tuple[str, str], float], Dict[Tuple[str, str], float]]:
        """For each kind of evidence and each label: the smallest positive
        margin at which, tested on every real exemplar as it arrived (each
        against only the exemplars older than it), "it is *label*" would
        have been right at least ``target_precision`` of the time -- by an
        estimate that counts one unseen hit and one unseen miss in each
        class, so that few exemplars, or exemplars of one class only, earn
        nothing. Each exemplar counts by its age."""
        now = self._clock()
        weights = np.asarray([0.5 ** (max(now - at, 0.0) / self.half_life_s) for at in ats], dtype=np.float64)
        needed: Dict[Tuple[str, str], float] = {}
        shown: Dict[Tuple[str, str], float] = {}
        n = len(snap.said_labels)
        when = np.asarray(ats, dtype=np.float64)
        for kind in (SAID, DECLARED):
            for label in self.labels:
                needed[(kind, label)] = math.inf
                tested: List[Tuple[float, bool, float]] = []        # (margin, is the label, weight)
                for i in range(n):
                    found = snap.likeness(kind, snap.said[i], label, among=when < when[i])
                    if found is not None:
                        tested.append((found[0] - found[1], snap.said_labels[i] == label, float(weights[i])))
                pos = sum(w for _, is_it, w in tested if is_it)
                neg = sum(w for _, is_it, w in tested if not is_it)
                if not tested:
                    continue
                # How common the label is counts AGAINST it only: where nearly
                # every turn so far was the label, "always say it" would look
                # precise on a sample that never showed what the others look
                # like. It is taken as no commoner than all the others together.
                share = min((pos + 1.0) / (pos + neg + 2.0), 0.5)
                hit = miss = 0.0
                best = 0.0
                ordered = sorted(tested, key=lambda t: -t[0])
                for at, (margin, is_it, w) in enumerate(ordered):
                    if margin <= 0.0:
                        break
                    if is_it:
                        hit += w
                    else:
                        miss += w
                    if at + 1 < len(ordered) and ordered[at + 1][0] == margin:
                        continue                                # judged once every exemplar AT this margin is in
                    recall, false = (hit + 1.0) / (pos + 2.0), (miss + 1.0) / (neg + 2.0)
                    precision = recall * share / (recall * share + false * (1.0 - share))
                    best = max(best, precision)
                    if precision >= self.target_precision:
                        needed[(kind, label)] = margin          # lower still passes: keep going down
                shown[(kind, label)] = best
        return needed, shown

    # -- a live turn ------------------------------------------------------------------------
    @property
    def ready(self) -> bool:
        return self._loaded and self._snap is not None

    def can_say(self, label: str) -> bool:
        """Has any kind of evidence earned a margin for *label*?"""
        snap = self._snap
        return snap is not None and any(not math.isinf(snap.needed.get((kind, label), math.inf))
                                        for kind in (SAID, DECLARED))

    def declared_vectors(self) -> List[Tuple[Definition, np.ndarray]]:
        """What is declared now, each definition with its texts' vectors as
        embedded (unit length, one row a text) -- for a caller that must
        compare some words with the declarations THEMSELVES before any turn
        has been said (:meth:`decide` centres a query on what was said, and
        has nothing to centre on until then)."""
        with self._guard:
            return [(definition, np.array(vectors, copy=True)) for definition, vectors in self._definitions]

    def vector(self, text: str) -> np.ndarray:
        """*text* embedded. BLOCKING (a few ms): a worker thread's job."""
        return self._vectors([text], INTERACTIVE)[0]

    def decide(self, vector: Any, label: str) -> Decision:
        """Is *vector* (some words, embedded) *label*? Arithmetic on what is
        in RAM; NEVER raises, never loads."""
        snap = self._snap
        if not self._loaded or snap is None:
            return Decision(False, label, "not loaded yet")
        try:
            v = _unit(vector)[0]
            by_kind: Dict[str, Tuple[float, float, float]] = {}
            for kind in (SAID, DECLARED):
                found = snap.likeness(kind, v, label)
                if found is not None:
                    by_kind[kind] = (found[0], found[1], snap.needed.get((kind, label), math.inf))
            for kind, (mine, rest, need) in by_kind.items():
                if mine - rest >= need:
                    return Decision(True, label, f"{kind}: margin {mine - rest:+.3f} of {need:.3f} needed", by_kind)
            if not by_kind:
                return Decision(False, label, "no evidence of both kinds of turn yet", by_kind)
            if all(math.isinf(need) for _, _, need in by_kind.values()):
                return Decision(False, label, "no margin earned yet: too little evidence to be "
                                              f"{self.target_precision:.0%} sure", by_kind)
            return Decision(False, label, "not clearly " + label, by_kind)
        except Exception as exc:  # noqa: BLE001 -- not known is an answer
            logger.debug("[Exemplars:%s] not decided", self.name, exc_info=True)
            return Decision(False, label, f"could not be scored ({type(exc).__name__})")

    async def classify(self, text: str, label: str) -> Decision:
        """Is *text* *label*? Its words are embedded on a worker thread; an
        index not yet loaded answers at once, without embedding."""
        if not self.ready or not str(text or "").strip():
            return Decision(False, label, "not loaded yet" if not self.ready else "no words")
        if not self.can_say(label):
            # Nothing has been earned: the answer is known without the words.
            return Decision(False, label, "no margin earned yet: too little evidence to be "
                                          f"{self.target_precision:.0%} sure")
        try:
            vector = await asyncio.to_thread(self.vector, text)
        except Exception as exc:  # noqa: BLE001
            return Decision(False, label, f"its words could not be embedded ({type(exc).__name__})")
        return self.decide(vector, label)

    # -- what it knows, for a log line or a report ---------------------------------------------
    def standing(self) -> Dict[str, Any]:
        snap = self._snap
        with self._guard:
            counts = {label: sum(1 for held in self._pool.values() if held[0] == label) for label in self.labels}
            declared = {label: sum(len(v) for d, v in self._definitions if d.label == label)
                        for label in self.labels}
        needed = {f"{kind}:{label}": (None if math.isinf(m) else round(m, 4))
                  for (kind, label), m in (snap.needed.items() if snap else ())}
        shown = {f"{kind}:{label}": round(p, 4) for (kind, label), p in (snap.shown.items() if snap else ())}
        return {"name": self.name, "loaded": self._loaded, "said": counts, "declared": declared,
                "margin_needed": needed, "best_precision_shown": shown, "target_precision": self.target_precision}


__all__ = ["AdaptiveExemplarIndex", "DECLARED", "Decision", "Definition", "Exemplar", "SAID", "wording"]
