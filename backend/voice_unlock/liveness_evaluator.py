"""
liveness_evaluator - the liveness half of the AdversarialEvaluator: is this voice live, or played back?

A recording of the owner IS the owner's voice: the identity threshold
(``identity_evaluator``) cannot reject it, and for a replay the identity
check's false-accept rate is the liveness check's. This module decides
liveness from the labelled evidence alone (``adversarial_capture``: the
owner's ``genuine_live`` captures and the ``replay`` captures of the owner
played into the same microphone), with no number set by hand.

THE SCORE: A LOG-LIKELIHOOD RATIO
---------------------------------
Each clip's channel measures (``pad_features.CHANNEL_MEASURES``: Cepstral
Peak Prominence and its spread -- the double reverberation of a recording
room and a playback room -- the effective band, the long-term spectrum's
shape, crest factor, flat-topped clipping) are a vector ``x``. Noise moves
every one of them, so each mean is a LINE IN THE CLIP'S MEASURED SNR,
fitted per measure: the live voice's, and each replay SOURCE's (what
played it: a phone, a laptop) -- one slope in SNR shared by the sources,
fitted within them, and a location per source:

    mu_live(snr),  mu_s(snr) for each source s

The residuals about those lines share one covariance (pooled, with
Ledoit-Wolf shrinkage: its intensity is estimated from the residuals
themselves, which is what keeps a few dozen clips in several dimensions
from reading their own sampling noise as structure). The measures are
standardised by their pooled location and scale first, so Hz and dB weigh
alike. The score is a generalised log-likelihood ratio: live against the
replay source that best explains the clip,

    LLR_s(x, snr) = (mu_live - mu_s)' S^-1 (x - (mu_live + mu_s) / 2)
    LLR(x, snr)   = min_s LLR_s(x, snr)

positive for "live", in nats. Each source is its own hypothesis because
pooling them would let an easy source (a phone's narrow band) pull the
replay class away from a hard one, and adding evidence would weaken the
test against the attack that matters. Measures that never vary in the
evidence carry no information and are left out; which ones were used is
recorded.

WHICH MEASURES: REPLAY, NOT ONE DEVICE'S SIGNATURE
--------------------------------------------------
The band and the spectrum's shape carry a playback device's own frequency
response as much as they carry "replay": a model that leans on them can
learn one phone's EQ curve and miss a different loudspeaker. So the model
is fitted over each of ``pad_features.MEASURE_SETS`` -- ``universal``
(CPP and its spread: the double reverberation; crest; flat tops) and
``channel`` (all) -- and the evidence picks: the set whose leave-one-source-
out check lets the fewest held-out replays through, then the one that
refuses the owner least, then the more universal. With a single replay
source nothing can show that a device's response generalises, and only
the universal set is read. The record carries each candidate's result.

THE THRESHOLD FOLLOWS THE SNR
-----------------------------
The replays' LLRs -- each scored by a model fitted WITHOUT that clip
(leave-one-out), so no clip is judged by a model it shaped -- are modelled
per replay SOURCE (what played them: a phone, a laptop): one slope in SNR
shared by every source (fitted within sources), each source its own
location, and the within-source spread as a variance that is a line in
SNR. The threshold is set by the HARDEST source -- the one whose replays
score most like a live voice -- at the upper ``CONFIDENCE`` bound of its
location (Student t over its clips):

    t(snr) = a_hard^95 + b * snr + s_within(snr) * z,
    z = max(Phi^-1(1 - FAR), q_(1-FAR))

where ``q`` is the empirical quantile of the standardised replay
residuals when there are enough of them to resolve the target (1/FAR
clips), and the Gaussian quantile otherwise: the tail is never taken to
be lighter than either says. A clip is live when ``LLR >= t(snr)``.

Why the hardest source and not a spread across sources: an obviously
band-limited phone replay is easy, and a symmetric between-source spread
would let it WIDEN the threshold -- adding an easy source would make the
owner's refusals worse while saying nothing about the hard ones. The
sources measured bound what is claimed; whether a loudspeaker NOT yet
heard gets in is a separate, empirical question (below), never folded
into the threshold as an assumed distribution of loudspeakers.

Nothing is extrapolated: the model covers the SNR range BOTH classes were
measured in, per device and measurement basis. A clip outside it, through
a device with no replay evidence, or measured on another basis, is "could
not be confirmed" -- never "live" -- and the reason says what to capture.

THE HARD CHECKS
---------------
* The owner's false-reject rate: each live capture's leave-one-out LLR
  against ``t`` at its own SNR.
* Leave-one-source-out: each replay source is scored by a model and a
  threshold fitted WITHOUT any of its clips; none of its clips may pass.
  That is the question the threshold does not answer -- whether a
  loudspeaker not yet heard gets in -- and it needs two sources to ask.

THE LEARNING BOOTSTRAP
----------------------
``bootstrap`` models are fitted the same way with SYNTHETIC replays
(``replay_synthesis``: the owner's own live captures through a simulated
loudspeaker, codec and playback room) in place of physical ones. They are
consulted for one question only -- may ACE learn from this sample? -- and
only where there is no physical model for the clip's microphone. A command
is never judged with one: a model that has seen only simulations would call
a real full-band replay live.

What is NOT claimed: that the replay LLRs' tail is Gaussian beyond what the
clips resolve (the act target, 0.2 %, needs 500 replays to see), and that
a source unlike every one measured is covered; the hold-out check is the
evidence on that, and the record says how many sources it rests on.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from backend.voice_unlock.identity_evaluator import CONFIDENCE, line, upper_quantile
from backend.voice_unlock.voiceprint_ledger import ADV_GENUINE_LIVE, ADV_REPLAY

logger = logging.getLogger("JARVIS.LivenessEvaluator")

SCHEMA = "liveness_evaluation.1"


def model_key(device_key: str, basis: str) -> str:
    """A model is per microphone AND per measurement basis: the raw tap and
    the gate's normalised WAV are not the same signal."""
    return f"{device_key}|{basis}"


def _r(v: Optional[float]) -> Optional[float]:
    return None if v is None or not math.isfinite(v) else round(float(v), 6)


@dataclass(frozen=True)
class Sample:
    snr: float
    x: Tuple[Optional[float], ...]       # CHANNEL_MEASURES order
    live: bool
    source: str = ""


def samples_of(rows: Sequence[Dict[str, Any]]) -> List[Sample]:
    from backend.voice_unlock.pad_features import CHANNEL_MEASURES

    out = []
    for r in rows:
        f = r.get("features") or {}
        snr = r.get("snr_db")
        if not isinstance(snr, (int, float)):
            continue
        out.append(Sample(float(snr), tuple(f.get(k) if isinstance(f.get(k), (int, float)) else None
                                            for k in CHANNEL_MEASURES),
                          r.get("kind") == ADV_GENUINE_LIVE, str(r.get("source") or "")))
    return out


@dataclass(frozen=True)
class Discriminant:
    """The fitted LLR: which measures, their standardisation, the live mean
    lines and each replay source's (shared slope, own location), the pooled
    precision, and the SNR range covered."""

    features: Tuple[str, ...]
    center: np.ndarray
    scale: np.ndarray
    live_a: np.ndarray
    live_b: np.ndarray
    sources: Tuple[str, ...]
    replay_a: np.ndarray            # one row per source
    replay_b: np.ndarray
    precision: np.ndarray
    snr_range: Tuple[float, float]
    shrinkage: float

    def covers(self, snr: float) -> bool:
        return self.snr_range[0] <= snr <= self.snr_range[1]

    def llrs(self, measures: Dict[str, Any], snr: float) -> Optional[Dict[str, float]]:
        """The clip's LLR against each source (None: a measure the model
        uses is missing from it)."""
        vals = [measures.get(k) for k in self.features]
        if any(not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in vals):
            return None
        z = (np.asarray(vals, dtype=np.float64) - self.center) / self.scale
        ml = self.live_a + self.live_b * snr
        out = {}
        for src, a in zip(self.sources, self.replay_a):
            mr = a + self.replay_b * snr
            out[src] = float((ml - mr) @ self.precision @ (z - (ml + mr) / 2.0))
        return out

    def llr(self, measures: Dict[str, Any], snr: float) -> Optional[float]:
        """The clip's LLR (nats, positive = live): against the source that
        best explains it."""
        each = self.llrs(measures, snr)
        return min(each.values()) if each else None

    def as_dict(self) -> Dict[str, Any]:
        f = lambda a: [round(float(v), 9) for v in np.ravel(a)]  # noqa: E731
        return {"features": list(self.features), "center": f(self.center), "scale": f(self.scale),
                "live_mu": [f(self.live_a), f(self.live_b)],
                "replay_mu": {"sources": list(self.sources), "a": [f(row) for row in self.replay_a],
                              "b": f(self.replay_b)},
                "precision": [f(row) for row in self.precision], "snr_range_db": list(self.snr_range),
                "shrinkage": round(self.shrinkage, 6)}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Discriminant":
        a = lambda v: np.asarray(v, dtype=np.float64)  # noqa: E731
        r = d["replay_mu"]
        return cls(tuple(d["features"]), a(d["center"]), a(d["scale"]), a(d["live_mu"][0]), a(d["live_mu"][1]),
                   tuple(r["sources"]), a(r["a"]).reshape(len(r["sources"]), -1), a(r["b"]), a(d["precision"]),
                   (float(d["snr_range_db"][0]), float(d["snr_range_db"][1])), float(d.get("shrinkage", 0.0)))


def _range(snrs: Sequence[float]) -> Tuple[float, float]:
    return (float(min(snrs)), float(max(snrs)))


def _within_slope(groups: Sequence[Tuple[np.ndarray, np.ndarray]]) -> np.ndarray:
    """Per measure, the slope in SNR of every group's values about its own
    means (groups: (snr, Z) per source): what SNR does inside a source."""
    dx = np.concatenate([x - x.mean() for x, _ in groups])
    dy = np.concatenate([z - z.mean(axis=0) for _, z in groups])
    den = float(dx @ dx)
    return (dx @ dy) / den if den > 0 else np.zeros(dy.shape[1])


def fit_discriminant(samples: Sequence[Sample], measures: Optional[Sequence[str]] = None) -> Optional[Discriminant]:
    """The LLR from *samples* over *measures* (default: every channel
    measure; two live and two replays at least); None when no measure
    varies or the classes' SNR ranges do not overlap."""
    from sklearn.covariance import ledoit_wolf

    from backend.voice_unlock.pad_features import CHANNEL_MEASURES

    live = [s for s in samples if s.live]
    rep = [s for s in samples if not s.live]
    if len(live) < 2 or len(rep) < 2:
        return None
    lo = max(min(s.snr for s in live), min(s.snr for s in rep))
    hi = min(max(s.snr for s in live), max(s.snr for s in rep))
    if lo > hi:
        return None
    # Measures every clip has, that vary across the evidence.
    allowed = set(measures if measures is not None else CHANNEL_MEASURES)
    keep = [j for j in range(len(CHANNEL_MEASURES))
            if CHANNEL_MEASURES[j] in allowed
            and all(s.x[j] is not None for s in samples)
            and float(np.ptp([float(s.x[j]) for s in samples])) > 0.0]
    if not keep:
        return None
    X = np.array([[float(s.x[j]) for j in keep] for s in samples])
    center, scale = X.mean(axis=0), X.std(axis=0)
    Z = (X - center) / scale
    snr = np.array([s.snr for s in samples])
    is_live = np.array([s.live for s in samples])
    src = np.array([s.source for s in samples])
    resid = np.empty_like(Z)
    ab = [line(snr[is_live], Z[is_live, j]) for j in range(Z.shape[1])]
    live_a, live_b = np.array([p[0] for p in ab]), np.array([p[1] for p in ab])
    resid[is_live] = Z[is_live] - (live_a + live_b * snr[is_live, None])
    sources = tuple(sorted(set(src[~is_live].tolist())))
    masks = [(~is_live) & (src == k) for k in sources]
    replay_b = _within_slope([(snr[m], Z[m]) for m in masks])
    replay_a = np.array([(Z[m] - replay_b * snr[m, None]).mean(axis=0) for m in masks])
    for m, a in zip(masks, replay_a):
        resid[m] = Z[m] - (a + replay_b * snr[m, None])
    cov, shrink = ledoit_wolf(resid, assume_centered=True)
    try:
        precision = np.linalg.inv(cov)
    except np.linalg.LinAlgError:
        return None
    if not np.all(np.isfinite(precision)):
        return None
    return Discriminant(tuple(CHANNEL_MEASURES[j] for j in keep), center, scale, live_a, live_b, sources,
                        replay_a, replay_b, precision, (lo, hi), float(shrink))


def _measures(s: Sample) -> Dict[str, Any]:
    from backend.voice_unlock.pad_features import CHANNEL_MEASURES

    return dict(zip(CHANNEL_MEASURES, s.x))


def loo_llrs(samples: Sequence[Sample], measures: Optional[Sequence[str]] = None) -> List[Optional[float]]:
    """Each clip's LLR under a model fitted WITHOUT it (None: that model
    could not be fitted, or does not cover the clip's SNR)."""
    out: List[Optional[float]] = []
    for i, s in enumerate(samples):
        d = fit_discriminant([t for j, t in enumerate(samples) if j != i], measures)
        out.append(d.llr(_measures(s), s.snr) if d is not None and d.covers(s.snr) else None)
    return out


@dataclass(frozen=True)
class Threshold:
    """t(snr) for one level: the hardest replay source's location bound,
    the shared SNR slope, the within-source variance line, the quantile."""

    target_far: float
    z: float
    a_hard: float
    b: float
    va: float
    vb: float
    snr_range: Tuple[float, float]
    hardest: str
    sources: int
    gaussian_tail: bool

    def within(self, snr: float) -> float:
        """The within-source variance at *snr*, never below the smallest
        positive the line takes inside the data's range (as
        ``LocationScale.within``)."""
        lo, hi = self.snr_range
        v = self.va + self.vb * snr
        edges = [x for x in (self.va + self.vb * lo, self.va + self.vb * hi) if x > 0]
        return v if v > 0 else (min(edges) if edges else 0.0)

    def at(self, snr: float) -> float:
        return self.a_hard + self.b * snr + math.sqrt(max(0.0, self.within(snr))) * self.z

    def as_dict(self) -> Dict[str, Any]:
        return {"target_far": self.target_far, "z": _r(self.z), "tail": "gaussian" if self.gaussian_tail else "empirical",
                "hardest_source": self.hardest, "sources": self.sources, "location_upper": _r(self.a_hard),
                "confidence": CONFIDENCE, "slope": _r(self.b), "within_var": [_r(self.va), _r(self.vb)],
                "snr_range_db": [_r(self.snr_range[0]), _r(self.snr_range[1])]}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Threshold":
        rng = d["snr_range_db"]
        return cls(float(d["target_far"]), float(d["z"]), float(d["location_upper"]), float(d["slope"]),
                   float(d["within_var"][0]), float(d["within_var"][1]), (float(rng[0]), float(rng[1])),
                   str(d.get("hardest_source") or ""), int(d.get("sources") or 0), d.get("tail") == "gaussian")


@dataclass(frozen=True)
class ReplayModel:
    """The replays' LLRs: shared slope, per-source location, within-source
    variance line, standardised residuals."""

    b: float
    locations: Dict[str, Tuple[float, float]]      # source -> (location, its upper bound)
    va: float
    vb: float
    residuals: Tuple[float, ...]
    snr_range: Tuple[float, float]

    @classmethod
    def fit(cls, replay: Sequence[Tuple[float, float, str]]) -> Tuple[Optional["ReplayModel"], str]:
        """(model, "") or (None, why). Each source needs two clips: one
        cannot bound its own location."""
        from scipy.stats import t as student_t

        by: Dict[str, List[Tuple[float, float]]] = {}
        for snr, v, src in replay:
            by.setdefault(src, []).append((snr, v))
        thin = sorted(src for src, xs in by.items() if len(xs) < 2)
        if not by or thin:
            return None, (f"source(s) {', '.join(thin)} have fewer than two covered replays: each needs two"
                          if thin else "no covered replay")
        # The slope within sources: every source's clips about its own means.
        b = float(_within_slope([(np.array([x for x, _ in xs]), np.array([[y] for _, y in xs]))
                                 for xs in by.values()])[0])
        loc = {src: float(np.mean([y - b * x for x, y in xs])) for src, xs in by.items()}
        snr = np.array([x for xs in by.values() for x, _ in xs])
        r = np.array([y - loc[src] - b * x for src, xs in by.items() for x, y in xs])
        va, vb = line(snr, r ** 2)
        rng = (float(snr.min()), float(snr.max()))
        probe = Threshold(0.0, 0.0, 0.0, b, va, vb, rng, "", 0, True)
        scale = np.sqrt([probe.within(x) for x in snr])
        if not np.all(np.isfinite(scale)) or np.any(scale <= 0):
            return None, "the replays' scores do not vary: no spread to set a tail from"
        upper = {}
        for src, xs in by.items():
            s_src = float(np.sqrt(np.mean([probe.within(x) for x, _ in xs])))
            upper[src] = (loc[src], loc[src] + float(student_t.ppf(CONFIDENCE, len(xs) - 1)) * s_src
                          / math.sqrt(len(xs)))
        return cls(b, upper, va, vb, tuple(float(v) for v in r / scale), rng), ""

    def threshold(self, far: float) -> Threshold:
        from scipy.stats import norm

        hardest = max(self.locations, key=lambda k: self.locations[k][1])
        zg = float(norm.ppf(1.0 - far))
        ze = upper_quantile(self.residuals, far)
        z = zg if ze is None else max(zg, ze)
        return Threshold(far, z, self.locations[hardest][1], self.b, self.va, self.vb, self.snr_range, hardest,
                         len(self.locations), ze is None or zg >= ze)


@dataclass
class DeviceLiveness:
    """One (device, basis)'s evidence, model, thresholds, and hard checks."""

    key: str
    device: str
    basis: str
    samples: List[Sample]
    discriminant: Optional[Discriminant] = None
    loo: Optional[List[Optional[float]]] = None
    thresholds: Optional[Dict[str, Threshold]] = None
    replay_model: Optional[ReplayModel] = None
    why: str = ""
    #: Which measure set the model reads (``MEASURE_SETS``), and how each
    #: candidate set fared (the selection's evidence).
    measure_set: str = ""
    measures: Optional[Tuple[str, ...]] = None
    selection: Dict[str, Any] = field(default_factory=dict)
    #: The leave-one-source-out result, once computed (the selection runs it).
    holdout: Optional[Dict[str, Any]] = None

    @property
    def live(self) -> List[Sample]:
        return [s for s in self.samples if s.live]

    @property
    def replay(self) -> List[Sample]:
        return [s for s in self.samples if not s.live]

    def frr(self, level: str) -> Optional[float]:
        """The owner's live captures refused: leave-one-out LLR below t at
        their own SNR (a capture its left-out model does not cover counts as
        refused -- that is what the gate would do with it)."""
        t = (self.thresholds or {}).get(level)
        if t is None or self.loo is None:
            return None
        live = [(s, v) for s, v in zip(self.samples, self.loo) if s.live]
        if not live:
            return None
        return float(np.mean([v is None or v < t.at(s.snr) for s, v in live]))

    def apcer(self, level: str) -> Optional[float]:
        """The replays accepted, each by a model without it, in sample."""
        t = (self.thresholds or {}).get(level)
        if t is None or self.loo is None:
            return None
        rep = [(s, v) for s, v in zip(self.samples, self.loo) if not s.live]
        return float(np.mean([v is not None and v >= t.at(s.snr) for s, v in rep])) if rep else None

    def source_breaches(self, targets: Dict[str, float]) -> Dict[str, Any]:
        """Leave-one-source-out: every replay of a source against the model
        and thresholds fitted without any of that source's clips."""
        sources = sorted({s.source for s in self.replay})
        if len(sources) < 2:
            return {"checked": False, "why": f"replays from {len(sources)} source(s): holding one out needs "
                                             f"another to fit without it (--source)"}
        out: List[Dict[str, Any]] = []
        uncovered = 0
        for src in sources:
            rest = [s for s in self.samples if s.live or s.source != src]
            held = derive_one(self.key, self.device, self.basis, rest, targets, self.measures)
            for s in self.samples:
                if s.live or s.source != src:
                    continue
                d = held.discriminant
                if d is None or held.thresholds is None or not d.covers(s.snr):
                    uncovered += 1
                    continue
                v = d.llr(_measures(s), s.snr)
                for level, t in held.thresholds.items():
                    if v is not None and v >= t.at(s.snr):
                        out.append({"source": src, "level": level, "snr_db": round(s.snr, 2),
                                    "llr": round(v, 4), "threshold": round(t.at(s.snr), 4)})
        return {"checked": True, "breaches": out, "uncovered": uncovered}


def derive_one(key: str, device: str, basis: str, samples: Sequence[Sample],
               targets: Dict[str, float], measures: Optional[Sequence[str]] = None) -> DeviceLiveness:
    from backend.voice_unlock.voiceprint_calibration import min_genuine

    dl = DeviceLiveness(key, device, basis, list(samples),
                        measures=tuple(measures) if measures is not None else None)
    need = min_genuine()
    if len(dl.live) < need or len(dl.replay) < need:
        dl.why = (f"{len(dl.live)} live and {len(dl.replay)} replay capture(s) through {device} ({basis}); "
                  f"each class needs {need}: adversarial capture --kind "
                  + ("replay --source ..." if len(dl.replay) < need else "genuine"))
        return dl
    dl.discriminant = fit_discriminant(dl.samples, measures)
    if dl.discriminant is None:
        live_r, rep_r = _range([s.snr for s in dl.live]), _range([s.snr for s in dl.replay])
        dl.why = (f"no model: the live captures (SNR {live_r[0]:.1f}..{live_r[1]:.1f} dB) and the replays "
                  f"({rep_r[0]:.1f}..{rep_r[1]:.1f} dB) share no SNR, or no measure varies")
        return dl
    dl.loo = loo_llrs(dl.samples, measures)
    rep = [(s.snr, v, s.source) for s, v in zip(dl.samples, dl.loo) if not s.live and v is not None]
    model, why = ReplayModel.fit(rep)
    if model is None:
        dl.why = f"the replays' leave-one-out scores could not be modelled: {why}"
        return dl
    dl.replay_model = model
    dl.thresholds = {level: model.threshold(far) for level, far in targets.items()}
    return dl


def derive(key: str, device: str, basis: str, samples: Sequence[Sample],
           targets: Dict[str, float]) -> DeviceLiveness:
    """The model over the measure set the evidence supports (``MEASURE_SETS``,
    most universal first). With two or more replay sources each set is
    fitted and held out source by source: the set with the fewest hold-out
    breaches wins, then the lowest owner false-reject rate at the strictest
    level, then the more universal. With one source nothing shows that a
    device's response generalises, and only the universal artifacts of
    replay are read."""
    from backend.voice_unlock.pad_features import MEASURE_SETS

    order = list(MEASURE_SETS)
    if len({s.source for s in samples if not s.live}) < 2:
        name = order[0]
        dl = derive_one(key, device, basis, samples, targets, MEASURE_SETS[name])
        dl.measure_set = name
        dl.selection = {"chosen": name, "why": "one replay source: only the universal measures"}
        return dl
    strictest = min(targets, key=lambda lv: targets[lv])
    tried: List[Tuple[Tuple[float, float, int], str, DeviceLiveness, Dict[str, Any]]] = []
    for rank, name in enumerate(order):
        dl = derive_one(key, device, basis, samples, targets, MEASURE_SETS[name])
        dl.measure_set = name
        h = dl.source_breaches(targets) if dl.thresholds is not None else {"checked": False}
        frr = dl.frr(strictest)
        breaches = len(h.get("breaches") or []) if h.get("checked") else math.inf
        tried.append(((breaches, frr if frr is not None else math.inf, rank), name, dl, h))
    tried.sort(key=lambda t: t[0])
    _, name, best, holdout = tried[0]
    best.selection = {"chosen": name, "by": f"fewest hold-out breaches, then {strictest} FRR, then most universal",
                      "candidates": {n: {"breaches": (None if math.isinf(k[0]) else int(k[0])),
                                         "frr": (None if math.isinf(k[1]) else _r(k[1])), "derivable":
                                         d.thresholds is not None} for k, n, d, _ in tried}}
    best.holdout = holdout
    return best


def evaluate(sets: Sequence[Any], targets: Dict[str, float], *,
             replay_origins: Sequence[str] = ("live",)) -> Dict[str, DeviceLiveness]:
    """The liveness evaluation per (device, basis) the owner's live captures
    or replays came through. Pure: the caller supplies the ledger's
    ``adversarial_set``s and the per-level FAR targets. The owner's live
    captures are always the live class; *replay_origins* says which replays
    are the other: physical (``live``: played into the microphone) for the
    model commands are judged with, ``synthetic`` for the learning
    bootstrap (``replay_synthesis``)."""
    by: Dict[str, List[Dict[str, Any]]] = {}
    names: Dict[str, Tuple[str, str]] = {}
    for s in sets:
        for kind in (ADV_GENUINE_LIVE, ADV_REPLAY):
            _, rows = s.of_kind(kind)
            for r in rows:
                want = ("live",) if kind == ADV_GENUINE_LIVE else tuple(replay_origins)
                if r.get("origin") not in want:
                    continue
                basis = str((r.get("features") or {}).get("basis") or "")
                k = model_key(str(r.get("device_key") or ""), basis)
                by.setdefault(k, []).append(r)
                names[k] = (str(r.get("device") or r.get("device_key") or ""), basis)
    return {k: derive(k, names[k][0], names[k][1], samples_of(rows), targets) for k, rows in by.items()}


def _models(evals: Dict[str, DeviceLiveness], targets: Dict[str, float]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, dl in sorted(evals.items()):
        sources = sorted({s.source for s in dl.replay})
        d: Dict[str, Any] = {"device": dl.device, "basis": dl.basis, "live": len(dl.live), "replay": len(dl.replay),
                             "sources": sources, "derivable": dl.thresholds is not None}
        if dl.thresholds is None:
            d["why"] = dl.why
            if dl.discriminant is not None:
                d["discriminant"] = dl.discriminant.as_dict()
        else:
            assert dl.discriminant is not None
            d["discriminant"] = dl.discriminant.as_dict()
            d["levels"] = {lv: {**t.as_dict(), "frr": _r(dl.frr(lv)), "apcer_in_sample": _r(dl.apcer(lv)),
                                "curve": [{"snr_db": s, "threshold": _r(t.at(s))} for s in
                                          sorted({round(x.snr, 1) for x in dl.samples
                                                  if dl.discriminant.covers(x.snr)})]}
                           for lv, t in dl.thresholds.items()}
            assert dl.replay_model is not None
            d["replay_sources"] = {src: {"location": _r(a), "location_upper": _r(u)}
                                   for src, (a, u) in sorted(dl.replay_model.locations.items())}
            d["source_holdout"] = dl.holdout if dl.holdout is not None else dl.source_breaches(targets)
        if dl.measure_set:
            d["measure_set"] = dl.measure_set
            d["selection"] = dl.selection
        out[key] = d
    return out


def report(evals: Dict[str, DeviceLiveness], targets: Dict[str, float],
           bootstrap: Optional[Dict[str, DeviceLiveness]] = None) -> Dict[str, Any]:
    """The evaluation as a record (``calibration`` stats ``liveness``):
    ``models`` -- fitted to PHYSICAL replays, what commands are judged with
    -- and ``bootstrap`` -- fitted to synthetic replays, consulted only for
    what ACE may learn from, where ``models`` has no model; with what the
    hard checks found for each."""
    out: Dict[str, Any] = {"schema": SCHEMA, "models": _models(evals, targets)}
    if bootstrap:
        out["bootstrap"] = {"models": _models(bootstrap, targets),
                            "scope": "synthetic replays (replay_synthesis): confirms liveness for ACE learning "
                                     "only, never for a command or the gate's readiness"}
    out["assumes"] = ("each class's channel measures are Gaussian about lines in SNR with one shared covariance; "
                      "the replay scores' tail is Gaussian beyond what the replays resolve; the threshold covers "
                      f"the hardest replay source measured (its location at the {CONFIDENCE:.0%} upper bound) -- "
                      "a loudspeaker unlike every one measured is covered only as far as the hold-out check shows")
    return out


# ---------------------------------------------------------------------------
# The gate's question
# ---------------------------------------------------------------------------

LIVE = "live"
NOT_LIVE = "not_live"
UNCONFIRMED = "unconfirmed"


#: What a verdict is FOR: a command (physical replays only), or what ACE
#: may learn from (physical where there is a model, else the bootstrap).
FOR_COMMAND = "command"
FOR_LEARNING = "learning"
#: The model a verdict came from.
BASIS_PHYSICAL = "physical"
BASIS_BOOTSTRAP = "bootstrap"


def capture_hint() -> str:
    """The commands that record liveness evidence, as the operator types
    them: named from the enrollment CLI module itself, so the hint follows
    it. A genuine session alone already lets ACE learn (each live capture
    brings its synthetic replays); physical replays make a command's liveness
    confirmable too."""
    try:
        from backend.voice_unlock import enroll_voiceprint as cli
        name = getattr(getattr(cli, "__spec__", None), "name", None) or cli.__name__
        command = f"python -m {name} adversarial capture --kind genuine, then --kind replay"
    except Exception:  # noqa: BLE001 -- a hint never fails a verdict
        command = "enroll_voiceprint adversarial capture --kind genuine, then --kind replay"
    try:
        # Where this process's terminal answers the calibration key, that is
        # the one step for the genuine session (console_capture).
        from backend.voice_unlock.console_capture import hint as key_hint
        key = key_hint()
    except Exception:  # noqa: BLE001
        key = ""
    return f"{key} to record a genuine session; or {command}" if key else command


def _no_evidence(basis: str) -> str:
    return (f"no liveness evidence through this microphone ({basis}): capture live samples and replays "
            f"through it ({capture_hint()})")


def learning_readiness(record: Optional[Dict[str, Any]], device_key: str, label: str = "") -> Tuple[bool, str]:
    """Can ACE learn through microphone *device_key*, judged before any clip?
    (True, which model) when a physical or bootstrap model is derivable for
    it on some basis; else (False, why -- the reason a clip would be given).
    For a boot to say so before the first command. NEVER raises."""
    try:
        prefix = f"{device_key}|"
        physical = ((record or {}).get("models") or {})
        boot = (((record or {}).get("bootstrap") or {}).get("models") or {})
        for kind, models in (("physical replays", physical), ("synthetic-replay bootstrap", boot)):
            for key, m in models.items():
                if key.startswith(prefix) and (m or {}).get("derivable"):
                    return True, f"liveness model for {key} ({kind})"
        mine = [m for key, m in {**physical, **boot}.items() if key.startswith(prefix)]
        if mine:
            return False, f"no liveness model yet: {(mine[0] or {}).get('why') or '-'}"
        return False, _no_evidence(label or device_key or "-")
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def judge(record: Optional[Dict[str, Any]], *, device_key: str, measures: Dict[str, Any],
          level: str, purpose: str = FOR_COMMAND) -> Tuple[str, str, Dict[str, Any]]:
    """(LIVE | NOT_LIVE | UNCONFIRMED, reason, details) for one clip's
    *measures* through *device_key*, against the calibration record's
    ``liveness`` evaluation. ``details["basis"]`` says which model judged
    (``BASIS_PHYSICAL`` / ``BASIS_BOOTSTRAP``): for a command only the
    physical one ever does; for learning, the bootstrap stands in where
    there is no physical model. NEVER raises; anything it cannot judge is
    UNCONFIRMED, with what would let it judge."""
    try:
        key = model_key(device_key, str(measures.get("basis") or ""))
        physical = ((record or {}).get("models") or {}).get(key)
        if purpose == FOR_LEARNING and not (physical or {}).get("derivable"):
            boot = (((record or {}).get("bootstrap") or {}).get("models") or {}).get(key)
            if (boot or {}).get("derivable"):
                return _judge_with(boot, key, measures, level, BASIS_BOOTSTRAP)
        return _judge_with(physical, key, measures, level, BASIS_PHYSICAL)
    except Exception as exc:  # noqa: BLE001 -- a fault is never liveness
        return UNCONFIRMED, f"{type(exc).__name__}: {exc}", {}


def _judge_with(m: Optional[Dict[str, Any]], key: str, measures: Dict[str, Any], level: str,
                basis_of: str) -> Tuple[str, str, Dict[str, Any]]:
    try:
        basis = str(measures.get("basis") or "")
        details: Dict[str, Any] = {"model": key, "basis": basis_of}
        if m is None:
            return UNCONFIRMED, _no_evidence(basis), details
        if not m.get("derivable"):
            return UNCONFIRMED, f"no liveness model yet: {m.get('why') or '-'}", details
        disc = Discriminant.from_dict(m["discriminant"])
        lv = (m.get("levels") or {}).get(level)
        if lv is None:
            return UNCONFIRMED, f"no liveness threshold for {level}", details
        snr = measures.get("snr_db")
        if not isinstance(snr, (int, float)):
            return UNCONFIRMED, "the clip's SNR could not be measured", details
        details["snr_db"] = round(float(snr), 2)
        if not disc.covers(float(snr)):
            lo, hi = disc.snr_range
            return UNCONFIRMED, (f"SNR {snr:.1f} dB is outside the {lo:.1f}..{hi:.1f} dB the live and replay "
                                 f"captures were measured in: capture both in this noise"), details
        v = disc.llr(measures, float(snr))
        if v is None:
            return UNCONFIRMED, "a measure the model uses could not be taken on this clip", details
        t = Threshold.from_dict(lv).at(float(snr))
        details.update(llr=round(v, 4), threshold=round(t, 4))
        if v >= t:
            return LIVE, f"LLR {v:+.2f} >= {t:+.2f} at SNR {snr:.1f} dB", details
        return NOT_LIVE, f"LLR {v:+.2f} < {t:+.2f} at SNR {snr:.1f} dB", details
    except Exception as exc:  # noqa: BLE001 -- a fault is never liveness
        return UNCONFIRMED, f"{type(exc).__name__}: {exc}", {}


__all__ = ["BASIS_BOOTSTRAP", "BASIS_PHYSICAL", "Discriminant", "capture_hint", "learning_readiness", "DeviceLiveness", "FOR_COMMAND", "FOR_LEARNING",
           "LIVE", "NOT_LIVE", "ReplayModel", "SCHEMA", "Sample", "Threshold", "UNCONFIRMED",
           "derive", "derive_one", "evaluate", "fit_discriminant", "judge", "loo_llrs", "model_key",
           "report", "samples_of"]
