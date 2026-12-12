"""
identity_evaluator - the identity half of the AdversarialEvaluator: is this the owner's voice?

Two questions answered from the labelled evidence (``adversarial_capture``),
neither with a number set by hand:

DEVICE MAPPING
--------------
A voiceprint is enrolled through one microphone (its ROOT device: the
anchor's). Another microphone moves every voice in ECAPA space by its own
channel response -- the operator's 2026-11-09 capture through the built-in
microphone scored 0.38 on average against the AirPods-enrolled print, against
0.70 for the enrollment itself. The SAME speaker through both devices
isolates that move: the device's translation is the mean of the owner's live
captures through it minus the root template (unit vectors), and an embedding
from that device is scored after the translation is removed. Each owner
sample is scored with a translation estimated WITHOUT it (leave-one-out), so
the genuine scores are not flattered by their own audio. A device with no
owner capture is unmapped and says so: it needs transfer audio
(``adversarial capture --kind genuine`` through it), not a new enrollment.
Impostors coming through a device are mapped by the same translation.

A THRESHOLD THAT FOLLOWS THE SNR
--------------------------------
Noise moves scores: genuine ones down, and impostor ones toward each other.
So the threshold is a continuous function of the utterance's measured SNR,
per assurance level:

    tau(snr) = max( mu_I(snr) + m_I(snr) * z,  tau_synthetic )

``mu_I`` and ``m_I`` are lines in SNR fitted to the HUMAN impostor scores
(location, and mean absolute residual as scale); ``z`` is the (1 - FAR)
quantile of every impostor residual standardised by its own model -- the
synthetic voices (thousands of them, clean) give the tail its shape, the
people give it its place. ``tau_synthetic`` is the synthetic-only threshold
(``voiceprint_calibration.threshold_for_far``): the human model can only
make it stricter. Outside the SNR range the people were measured in the
threshold is the stricter edge's: it never extrapolates leniency. Without
human impostors it is the synthetic threshold alone, marked as such.

The false-reject curve is the owner's side of the same model: genuine
scores (mapped, leave-one-out) as a line in SNR with their own residuals,
read against ``tau(snr)``.

THE READ CASCADE
----------------
For a command that only reads, a first utterance short of the threshold
but close to it need not fail: the owner may be asked to say something
again, and the two together decide. The budget is the level's false-accept
target, split -- an impostor accepted outright, plus one accepted after the
challenge, must stay within it:

    FAR = P(m1 >= strict) + P(grey <= m1 < strict  and  (m1 + m2) / 2 >= pair)

where m is a score's MARGIN over the read threshold at its own SNR (so the
cascade inherits the threshold's SNR function and the device mapping), and
(m1, m2) are two utterances of the SAME impostor -- a close impostor's
second try is close too, so the pairs are measured, never assumed
independent. Rates are averaged per impostor identity (a voice, a person):
one attacker is one identity trying again. The three margins are the ones
that, within that budget, refuse the owner least (then challenge the owner
least), searched over the observed margins themselves. People are the hard
check: each person's same-person pairs are run through the cascade fitted
on thresholds WITHOUT them. Commands that act have no cascade. Context
signals (screen presence, a trusted Bluetooth device) are not evidence that
a measured rate covers, and are not consulted.

What is NOT claimed: that synthetic voices' tail has the shape a person's
does (stated in every record); and an evaluation is only as wide as the SNR
range captured.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from backend.voice_unlock.voiceprint_ledger import ADV_GENUINE_LIVE, ADV_HUMAN, cosine

logger = logging.getLogger("JARVIS.IdentityEvaluator")

SCHEMA = "identity_evaluation.1"


def _unit(v: Any) -> np.ndarray:
    a = np.asarray(v, dtype=np.float64).ravel()
    n = float(np.linalg.norm(a))
    return a / n if n > 0 else a


def line(x: Sequence[float], y: Sequence[float]) -> Tuple[float, float]:
    """Least-squares y = a + b x; (mean, 0) when x does not vary."""
    xa, ya = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    if xa.size == 0:
        return 0.0, 0.0
    if xa.size < 2 or float(np.ptp(xa)) == 0.0:
        return float(np.mean(ya)), 0.0
    b, a = np.polyfit(xa, ya, 1)
    return float(a), float(b)


#: The confidence the evaluation's small-sample bounds are taken at: the same
#: 95 % as the Wilson bound on every FAR (``voiceprint_calibration``).
CONFIDENCE = 0.95


@dataclass(frozen=True)
class LocationScale:
    """Scores as a line in SNR (location), with a variance that is a line in
    SNR for the clip-to-clip noise plus -- when the clips come from people --
    a between-person variance: people differ from one another by more than
    one person's clips differ among themselves, and a model of a few people
    must not read their sameness as the population's. With k people that
    variance is taken at its upper ``CONFIDENCE`` bound (chi-square, k - 1
    degrees of freedom), so a model of few people is wide and each person
    added narrows it. One person cannot show between-person spread at all:
    no model (:meth:`fit` returns None)."""

    a: float
    b: float
    va: float
    vb: float
    between: float
    residuals: Tuple[float, ...]
    snr_range: Tuple[float, float]
    people: int = 0

    def mu(self, snr: float) -> float:
        return self.a + self.b * snr

    def within(self, snr: float) -> float:
        """The clip-to-clip variance at *snr*, never below the smallest
        positive the line takes inside the data's range."""
        lo, hi = self.snr_range
        v = self.va + self.vb * snr
        edges = [x for x in (self.va + self.vb * lo, self.va + self.vb * hi) if x > 0]
        return v if v > 0 else (min(edges) if edges else 0.0)

    def scale(self, snr: float) -> float:
        return math.sqrt(max(0.0, self.within(snr) + self.between))

    @classmethod
    def fit(cls, snr: Sequence[float], scores: Sequence[float],
            persons: Optional[Sequence[str]] = None) -> Optional["LocationScale"]:
        x, y = np.asarray(snr, dtype=np.float64), np.asarray(scores, dtype=np.float64)
        if x.size < 2:
            return None
        a, b = line(x, y)
        r = y - (a + b * x)
        between, k = 0.0, 0
        w = r
        if persons is not None:
            ps = np.asarray([str(p) for p in persons])
            names = sorted(set(ps.tolist()))
            k = len(names)
            if k < 2:
                return None
            means = {p: float(np.mean(r[ps == p])) for p in names}
            w = r - np.array([means[p] for p in ps])
            from scipy.stats import chi2

            s2 = float(np.var(list(means.values()), ddof=1))
            between = (k - 1) * s2 / float(chi2.ppf(1.0 - CONFIDENCE, k - 1)) if s2 > 0 else 0.0
        va, vb = line(x, w ** 2)
        model = cls(a, b, va, vb, between, (), (float(x.min()), float(x.max())), k)
        sc = np.array([model.scale(v) for v in x])
        if not np.all(np.isfinite(sc)) or np.any(sc <= 0):
            return None
        return cls(a, b, va, vb, between, tuple(float(v) for v in r / sc), model.snr_range, k)


def standardised(scores: Sequence[float]) -> Tuple[float, float, np.ndarray]:
    """(location, scale, residuals/scale) of an SNR-free sample: mean and
    standard deviation, the statistics the line model uses."""
    y = np.asarray(scores, dtype=np.float64)
    mu = float(np.mean(y)) if y.size else 0.0
    s = float(np.std(y)) if y.size else 0.0
    return mu, s, ((y - mu) / s if s > 0 else np.zeros_like(y))


def upper_quantile(values: Sequence[float], far: float) -> Optional[float]:
    """The value at most a fraction *far* of *values* reach or exceed (the
    same order statistic as ``threshold_for_far``)."""
    v = sorted((float(x) for x in values), reverse=True)
    n = len(v)
    if n == 0 or n < math.ceil(1.0 / far):
        return None
    k = int(math.floor(far * n))
    return v[k] if k < n else v[-1]


@dataclass
class DeviceMap:
    """One device's translation onto the root template."""

    key: str
    name: str
    shift: Optional[np.ndarray]          # None: the root device (or unmapped)
    n_owner: int
    root: bool = False

    def apply(self, emb: Any) -> np.ndarray:
        u = _unit(emb)
        return _unit(u - self.shift) if self.shift is not None else u

    def as_dict(self) -> Dict[str, Any]:
        return {"key": self.key, "name": self.name, "root": self.root, "owner_samples": self.n_owner,
                "mapped": self.root or self.shift is not None,
                "shift_norm": round(float(np.linalg.norm(self.shift)), 6) if self.shift is not None else 0.0}


def root_device_key(state: Any) -> str:
    """The device the anchor was enrolled through (its provenance), keyed as
    a ``CaptureDevice`` is; an enrollment that predates device UIDs is keyed
    by its device name."""
    prov = getattr(getattr(state, "anchor", None), "provenance", {}) or {}
    if prov.get("device_key"):
        return str(prov["device_key"])
    return f"name:{prov['device']}" if prov.get("device") else ""


def device_maps(state: Any, sets: Sequence[Any]) -> Dict[str, DeviceMap]:
    """A translation per device the owner was captured live through."""
    root_key = root_device_key(state)
    template = _unit(state.active.embedding)
    by_dev: Dict[str, List[np.ndarray]] = {}
    names: Dict[str, str] = {}
    for s in sets:
        embs, rows = s.of_kind(ADV_GENUINE_LIVE)
        for e, r in zip(embs, rows):
            k = str(r.get("device_key") or "")
            if not k:
                continue
            by_dev.setdefault(k, []).append(_unit(e))
            names[k] = str(r.get("device") or k)
    out: Dict[str, DeviceMap] = {}
    if root_key:
        out[root_key] = DeviceMap(root_key, names.get(root_key, root_key), None, len(by_dev.get(root_key, [])),
                                  root=True)
    for k, embs in by_dev.items():
        if k == root_key:
            continue
        out[k] = DeviceMap(k, names.get(k, k), np.mean(embs, axis=0) - template, len(embs))
    return out


def genuine_scores_on(dev: DeviceMap, embs: Sequence[np.ndarray], template: np.ndarray) -> List[float]:
    """The owner's scores through *dev*, each with the translation estimated
    WITHOUT that sample (leave-one-out); the root device needs none."""
    if dev.root or dev.shift is None:
        return [cosine(_unit(e), template) for e in embs]
    us = [_unit(e) for e in embs]
    n = len(us)
    if n < 2:
        return []
    total = np.sum(us, axis=0)
    out = []
    for u in us:
        shift = (total - u) / (n - 1) - template
        out.append(cosine(_unit(u - shift), template))
    return out


@dataclass
class LevelModel:
    level: str
    target_far: float
    z: Optional[float]
    synthetic_threshold: Optional[float]
    human: Optional[LocationScale]

    def threshold(self, snr: Optional[float]) -> Optional[float]:
        """tau(snr): the human model clamped to its SNR range at the stricter
        edge, never below the synthetic threshold. None: not resolvable."""
        candidates: List[float] = []
        if self.synthetic_threshold is not None:
            candidates.append(self.synthetic_threshold)
        h, z = self.human, self.z
        if h is not None and z is not None:
            lo, hi = h.snr_range
            edge = max(h.mu(lo) + h.scale(lo) * z, h.mu(hi) + h.scale(hi) * z)
            if snr is None or snr < lo or snr > hi:
                candidates.append(edge)
            else:
                candidates.append(h.mu(snr) + h.scale(snr) * z)
        return max(candidates) if candidates else None


@dataclass
class DeviceEvaluation:
    device: DeviceMap
    genuine: List[Tuple[Optional[float], float]] = field(default_factory=list)   # (snr, score)
    human: List[Tuple[float, float, str]] = field(default_factory=list)          # (snr, score, person)
    synthetic: List[float] = field(default_factory=list)
    synthetic_ids: List[str] = field(default_factory=list)
    levels: Dict[str, LevelModel] = field(default_factory=dict)

    def frr(self, level: str, snr: Optional[float]) -> Optional[float]:
        """The share of the owner's mapped, leave-one-out scores the level's
        threshold at *snr* would refuse (scores taken at their own SNR when
        the genuine model has no SNR spread)."""
        lm = self.levels.get(level)
        if lm is None or not self.genuine:
            return None
        with_snr = [(s, v) for s, v in self.genuine if s is not None]
        if len(with_snr) >= 2:
            gm = LocationScale.fit([s for s, _ in with_snr], [v for _, v in with_snr])
            if gm is not None and snr is not None:
                t = lm.threshold(snr)
                if t is None:
                    return None
                pred = [gm.mu(snr) + gm.scale(snr) * u for u in gm.residuals]
                return float(np.mean(np.array(pred) < t))
        thr = [lm.threshold(s) for s, _ in self.genuine]
        known = [t for t in thr if t is not None]
        if len(known) != len(thr):
            return None
        return float(np.mean([v < t for (_, v), t in zip(self.genuine, known)]))

    def level_model(self, level: str, far: float, *, without: Optional[str] = None) -> LevelModel:
        """The level's model from this device's evidence -- optionally
        WITHOUT one person's clips (see :meth:`human_breaches`)."""
        from backend.voice_unlock.voiceprint_calibration import threshold_for_far

        rows = [(s, v, p) for s, v, p in self.human if without is None or p != without]
        syn_t = threshold_for_far(self.synthetic, far) if self.synthetic else None
        human = LocationScale.fit([s for s, _, _ in rows], [v for _, v, _ in rows],
                                  persons=[p for _, _, p in rows]) if len(rows) >= 2 else None
        pooled: List[float] = list(human.residuals) if human is not None else []
        if self.synthetic:
            pooled += list(standardised(self.synthetic)[2])
        z = upper_quantile(pooled, far) if human is not None else None
        return LevelModel(level, far, z, syn_t, human)

    def human_breaches(self, level: str) -> List[Dict[str, Any]]:
        """The hard bound: human impostor clips at or above the threshold at
        their own SNR -- there must be none. Each person is held against the
        threshold fitted WITHOUT them (leave-one-person-out): fitted with
        their own clips, a person widens the model they are checked against
        and could never breach it, whereas the question is whether someone
        not yet heard would get in."""
        lm = self.levels.get(level)
        if lm is None:
            return []
        out = []
        for person in sorted({p for _, _, p in self.human}):
            held = self.level_model(level, lm.target_far, without=person)
            for snr, v, p in self.human:
                if p != person:
                    continue
                t = held.threshold(snr)
                if t is not None and v >= t:
                    out.append({"person": person, "snr_db": round(snr, 2), "score": round(v, 4),
                                "threshold": round(t, 4)})
        return out


def evaluate(state: Any, sets: Sequence[Any], synthetic: Sequence[np.ndarray],
             targets: Dict[str, float], enrollment_genuine: Sequence[float] = (),
             synthetic_ids: Optional[Sequence[str]] = None) -> Dict[str, DeviceEvaluation]:
    """The identity evaluation of *state*'s template per device. Pure: the
    caller supplies the ledger's evidence (``adversarial_set``s), the
    synthetic impostor embeddings (and which voice each is: the cascade's
    same-identity pairs), and the per-level FAR targets."""
    template = _unit(state.active.embedding)
    maps = device_maps(state, sets)
    out: Dict[str, DeviceEvaluation] = {}
    human_rows: List[Tuple[np.ndarray, Dict[str, Any]]] = []
    genuine_by_dev: Dict[str, List[Tuple[np.ndarray, Optional[float]]]] = {}
    for s in sets:
        he, hr = s.of_kind(ADV_HUMAN)
        human_rows.extend(zip(he, hr))
        ge, gr = s.of_kind(ADV_GENUINE_LIVE)
        for e, r in zip(ge, gr):
            genuine_by_dev.setdefault(str(r.get("device_key") or ""), []).append(
                (e, float(r["snr_db"]) if isinstance(r.get("snr_db"), (int, float)) else None))
    for key, dev in maps.items():
        ev = DeviceEvaluation(dev)
        g = genuine_by_dev.get(key, [])
        scores = genuine_scores_on(dev, [e for e, _ in g], template)
        ev.genuine = [(snr, sc) for (_, snr), sc in zip(g, scores)]
        if dev.root:
            ev.genuine += [(None, float(x)) for x in enrollment_genuine]
        # Impostors through this device: those captured on it, and the ones
        # that crossed no microphone of this Mac (files, synthetic).
        for e, r in human_rows:
            if r.get("device_key") in (key, "file") and isinstance(r.get("snr_db"), (int, float)):
                ev.human.append((float(r["snr_db"]), cosine(dev.apply(e), template), str(r.get("person") or "?")))
        ev.synthetic = [cosine(dev.apply(e), template) for e in synthetic]
        ev.synthetic_ids = [str(i) for i in synthetic_ids] if synthetic_ids is not None else []
        for level, far in targets.items():
            ev.levels[level] = ev.level_model(level, far)
        out[key] = ev
    return out


@dataclass(frozen=True)
class Cascade:
    """The read cascade's margins (over the read threshold at each
    utterance's SNR) and what they cost and allow."""

    strict: float
    grey: float
    pair: float
    far_strict: float
    far: float
    pairs: int
    identities: int
    frr: float
    frr_single: float
    challenge_rate: float
    #: The false-reject rate with each owner margin judged by a cascade
    #: solved WITHOUT it: the margins are chosen on the owner's samples, so
    #: ``frr`` on those same samples flatters it.
    frr_loo: Optional[float] = None

    @property
    def active(self) -> bool:
        return self.grey < self.strict

    def decide(self, m1: float, m2: Optional[float] = None) -> str:
        """accept / challenge / reject for a first margin (and, after a
        challenge, the second)."""
        if m1 >= self.strict:
            return "accept"
        if m1 < self.grey:
            return "reject"
        if m2 is None:
            return "challenge"
        return "accept" if (m1 + m2) / 2.0 >= self.pair else "reject"

    def as_dict(self) -> Dict[str, Any]:
        return {"active": self.active, "strict_margin": _r(self.strict), "grey_margin": _r(self.grey),
                "pair_margin": _r(self.pair), "far_strict": _r(self.far_strict), "far": _r(self.far),
                "impostor_pairs": self.pairs, "impostor_identities": self.identities, "frr": _r(self.frr),
                "frr_single_cut": _r(self.frr_single), "challenge_rate": _r(self.challenge_rate),
                "frr_leave_one_out": _r(self.frr_loo)}


def _identity_pairs(margins: Sequence[float], ids: Sequence[str]) -> Tuple[np.ndarray, np.ndarray, np.ndarray,
                                                                         np.ndarray, np.ndarray, int]:
    """Per-clip (margin, weight) and per ordered same-identity pair (first,
    mean, weight); weights make every identity count once."""
    by: Dict[str, List[float]] = {}
    for m, i in zip(margins, ids):
        by.setdefault(str(i), []).append(float(m))
    k = len(by)
    clip_m, clip_w, first, mean, pw = [], [], [], [], []
    for ms in by.values():
        n = len(ms)
        clip_m += ms
        clip_w += [1.0 / (k * n)] * n
        if n < 2:
            continue
        a = np.asarray(ms)
        i, j = np.where(~np.eye(n, dtype=bool))
        first.append(a[i])
        mean.append((a[i] + a[j]) / 2.0)
        pw.append(np.full(i.size, 1.0 / (k * i.size)))
    cat = (lambda xs: np.concatenate(xs) if xs else np.zeros(0))
    return np.asarray(clip_m), np.asarray(clip_w), cat(first), cat(mean), cat(pw), k


def _lowest_passing(values: np.ndarray, weights: np.ndarray, budget: float) -> float:
    """The lowest bar at which the weighted share of *values* reaching it is
    at most *budget* (the weighted ``threshold_for_far``)."""
    if values.size == 0:
        return float("-inf")
    order = np.argsort(-values, kind="stable")
    v, w = values[order], np.cumsum(weights[order])
    over = np.flatnonzero(w > budget + 1e-15)
    if over.size == 0:
        return float("-inf")
    return float(np.nextafter(v[over[0]], np.inf))


def solve_cascade(impostor_margins: Sequence[float], impostor_ids: Sequence[str],
                  genuine_margins: Sequence[float], target: float) -> Optional[Cascade]:
    """The margins (strict, grey, pair) that refuse the owner least within
    the *target* false-accept budget; candidates are the observed margins.
    None when the evidence cannot support a cascade (no same-identity pairs,
    fewer than two genuine margins, or too few impostors to resolve the
    target)."""
    g = np.asarray([float(x) for x in genuine_margins])
    if g.size < 2 or len(impostor_margins) < math.ceil(1.0 / target):
        return None
    cm, cw, pf, pm, pw, k = _identity_pairs(impostor_margins, impostor_ids)
    if pf.size == 0:
        return None
    n = g.size
    gi, gj = np.where(~np.eye(n, dtype=bool))
    g_first, g_mean = g[gi], (g[gi] + g[gj]) / 2.0

    def frr_of(strict: float, grey: float, pair: float) -> Tuple[float, float]:
        rej = float(np.mean(g < grey))
        in_grey = (g >= grey) & (g < strict)
        if in_grey.any():
            sel = (g_first >= grey) & (g_first < strict)
            # each owner first utterance in the grey zone, paired with every other
            per = np.bincount(gi[sel], weights=(g_mean[sel] < pair).astype(float), minlength=n) / (n - 1)
            rej += float(per[in_grey].sum()) / n
        return rej, float(np.mean(in_grey))

    strict_cands = sorted({0.0} | {float(np.nextafter(m, np.inf)) for m in cm if m >= 0.0})
    grey_cands = sorted({float(x) for x in g})
    single = float(np.mean(g < 0.0))
    best: Optional[Cascade] = None
    for strict in strict_cands:
        far_strict = float(cw[cm >= strict].sum())
        if far_strict > target + 1e-15:
            continue
        budget = target - far_strict
        for grey in [strict] + [x for x in grey_cands if x < strict]:
            if grey < strict:
                sel = (pf >= grey) & (pf < strict)
                pair = _lowest_passing(pm[sel], pw[sel], budget)
                passed = float(pw[sel][pm[sel] >= pair].sum())
            else:
                pair, passed = float("inf"), 0.0
            frr, challenged = frr_of(strict, grey, pair)
            cand = Cascade(strict, grey, pair, far_strict, far_strict + passed, int(pf.size), k, frr, single,
                           challenged)
            # Ties keep the cut nearest the derived threshold (strict = 0, no
            # grey zone): a stricter cut that costs nothing ON THIS SAMPLE is
            # fitted to the sample, not to the owner.
            if best is None or (frr, challenged, strict) < (best.frr, best.challenge_rate, best.strict):
                best = cand
    return best


def read_cascade(ev: "DeviceEvaluation", level: str = "read") -> Optional[Cascade]:
    """The cascade for *ev*'s device at *level*: impostor margins are the
    synthetic voices' (by voice), genuine margins the owner's mapped
    leave-one-out scores, each over the level's threshold at its own SNR."""
    lm = ev.levels.get(level)
    if lm is None or not ev.synthetic_ids or len(ev.synthetic_ids) != len(ev.synthetic):
        return None
    t_none = lm.threshold(None)
    if t_none is None:
        return None
    imp = [v - t_none for v in ev.synthetic]                 # synthetic clips carry no SNR: the strict edge
    gen = []
    for snr, v in ev.genuine:
        t = lm.threshold(snr)
        if t is not None:
            gen.append(v - t)
    c = solve_cascade(imp, ev.synthetic_ids, gen, lm.target_far)
    if c is None:
        return None
    from dataclasses import replace

    return replace(c, frr_loo=cascade_frr_loo(imp, ev.synthetic_ids, gen, lm.target_far))


def cascade_frr_loo(impostor_margins: Sequence[float], impostor_ids: Sequence[str],
                    genuine_margins: Sequence[float], target: float) -> Optional[float]:
    """Each owner margin judged by the cascade solved without it -- outright,
    or (in the grey zone) paired with each other owner margin."""
    g = [float(x) for x in genuine_margins]
    if len(g) < 3:
        return None
    rejected = 0.0
    for i, m in enumerate(g):
        rest = g[:i] + g[i + 1:]
        c = solve_cascade(impostor_margins, impostor_ids, rest, target)
        if c is None:
            return None
        verdict = c.decide(m)
        if verdict == "reject":
            rejected += 1.0
        elif verdict == "challenge":
            rejected += sum(1 for o in rest if c.decide(m, o) == "reject") / len(rest)
    return rejected / len(g)


def cascade_unavailable(ev: "DeviceEvaluation", level: str = "read") -> str:
    """Why no cascade could be derived, in the words the operator acts on."""
    lm = ev.levels.get(level)
    if lm is None or lm.threshold(None) is None:
        return "the level itself is not calibrated"
    ids = ev.synthetic_ids
    if not ids or len(ids) != len(ev.synthetic) or len(set(ids)) == len(ids):
        return "no same-voice impostor pairs (an impostor set whose clips name their voice: enroll_voiceprint impostors)"
    if sum(1 for _ in ev.genuine) < 2:
        return "fewer than two owner samples through this device (adversarial capture --kind genuine)"
    return f"too few impostor clips to resolve a false-accept rate of {lm.target_far:g}"


def cascade_breaches(ev: "DeviceEvaluation", cascade: Cascade, level: str = "read") -> List[Dict[str, Any]]:
    """The hard check: each person's same-person ordered pairs through the
    cascade, margins over the threshold fitted WITHOUT that person. Every
    accepted pair is a breach."""
    lm = ev.levels.get(level)
    if lm is None:
        return []
    out = []
    for person in sorted({p for _, _, p in ev.human}):
        held = ev.level_model(level, lm.target_far, without=person)
        ms = []
        for snr, v, p in ev.human:
            if p == person:
                t = held.threshold(snr)
                if t is not None:
                    ms.append(v - t)
        accepted = sum(1 for m in ms if cascade.decide(m) == "accept")
        accepted += sum(1 for i, a in enumerate(ms) for j, b in enumerate(ms)
                        if i != j and cascade.decide(a) == "challenge" and cascade.decide(a, b) == "accept")
        if accepted:
            out.append({"person": person, "accepted": accepted, "clips": len(ms)})
    return out


def report(evals: Dict[str, DeviceEvaluation]) -> Dict[str, Any]:
    """The evaluation as a record (``calibration`` stats, ``status``): per
    device and level, the threshold and FRR at each SNR the owner was
    captured at, the human hard bound, and what is assumed."""
    out: Dict[str, Any] = {"schema": SCHEMA, "devices": {}}
    for key, ev in evals.items():
        snrs = sorted({round(s, 1) for s, _ in ev.genuine if s is not None} | {round(s, 1) for s, _, _ in ev.human})
        d: Dict[str, Any] = {"device": ev.device.as_dict(), "genuine": len(ev.genuine), "human_impostors": len(ev.human),
                             "people": sorted({p for _, _, p in ev.human}), "synthetic": len(ev.synthetic),
                             "levels": {}}
        for level, lm in ev.levels.items():
            curve = [{"snr_db": s, "threshold": _r(lm.threshold(s)), "frr": _r(ev.frr(level, s))} for s in snrs]
            d["levels"][level] = {
                "target_far": lm.target_far, "basis": "human+synthetic" if lm.human is not None else "synthetic",
                "synthetic_threshold": _r(lm.synthetic_threshold), "z": _r(lm.z),
                "human_model": None if lm.human is None else {
                    "mu": [_r(lm.human.a), _r(lm.human.b)], "within_var": [_r(lm.human.va), _r(lm.human.vb)],
                    "between_var_upper": _r(lm.human.between), "people": lm.human.people,
                    "confidence": CONFIDENCE,
                    "snr_range_db": [_r(lm.human.snr_range[0]), _r(lm.human.snr_range[1])]},
                "curve": curve, "frr_unconditional": _r(ev.frr(level, None)),
                "human_breaches": ev.human_breaches(level)}
            if level == "read":
                c = read_cascade(ev, level)
                d["levels"][level]["cascade"] = {"derivable": False, "why": cascade_unavailable(ev, level)} \
                    if c is None else {**c.as_dict(), "derivable": True,
                                       "human_breaches": cascade_breaches(ev, c, level)}
        if not ev.device.root and ev.device.shift is None:
            d["needs"] = "owner captures through this device (adversarial capture --kind genuine)"
        out["devices"][key] = d
    out["assumes"] = ("device channels act as translations in ECAPA space, estimated from the owner's own speech "
                      "through each device; synthetic voices' standardised tail has a person's shape; the people "
                      "measured are a sample of those who could speak to it (between-person spread at its "
                      f"{CONFIDENCE:.0%} upper bound)")
    return out


def _r(v: Optional[float]) -> Optional[float]:
    return None if v is None or not math.isfinite(v) else round(float(v), 6)


__all__ = ["DeviceEvaluation", "DeviceMap", "LevelModel", "LocationScale", "SCHEMA", "device_maps", "evaluate",
           "genuine_scores_on", "line", "report", "root_device_key", "standardised", "upper_quantile",
           "CONFIDENCE", "Cascade", "cascade_breaches", "cascade_unavailable", "read_cascade", "solve_cascade"]
