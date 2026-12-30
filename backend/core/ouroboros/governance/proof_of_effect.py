"""proof_of_effect - Exposure-gated Wald SPRT & Beta-Binomial graduation for landed changes.

WHY THIS EXISTS
---------------
Wall-clock post-landing windows suffer from two fatal failure modes in autonomous
self-modification:

1. **The Idle-Night Mirage**: A change lands at 01:00; eight hours pass with zero
   failures simply because nobody opened the target app or spoke into the target
   microphone. A time-based monitor falsely graduates an unexercised change.
2. **Single-Sample Whiplash**: A raw failure counter reverts a genuine fix on one
   stochastic cough, or graduates a broken fix on three lucky turns.

WHAT THIS MODULE DOES
---------------------
* **Exposure-Scoped Cohorting**: Each landed fix opens a ``PENDING_EXPOSURE``
  cohort keyed by ``sha`` and scoped to structural ``subject`` predicates
  (e.g. ``{"app": "Terminal"}``, ``{"mic_profile": "airpods"}``,
  ``{"stage": "brain.fast"}`` -- structure only, never raw user words).
  ONLY post-landing runtime records matching the cohort's ``subject`` (and
  deduplicated across sensor passes) increment exposure count ``N``.
* **Sequential Statistical Proof (Wald SPRT + Conjugate Beta-Binomial)**:
  Given pre-landing baseline defect rate ``p0`` and policy hypothesis targets
  ``theta0 = p0`` (null: ineffective) vs ``theta1 = p0 * target_reduction_factor``
  (alternative: effective), computes exact log-likelihood ratio ``llr`` against
  Wald boundaries ``A = ln((1 - beta) / alpha)`` and ``B = ln(beta / (1 - alpha))``,
  alongside the exact Beta(1 + k, 1 + N - k) posterior mean and tail probability
  ``P(p <= theta1 | k, N)``.
* **Deterministic Lifecycle**:
  ``PENDING_EXPOSURE`` -> ``GRADUATED_EFFECTIVE`` | ``REGRESSION_DETECTED`` |
  ``INCONCLUSIVE_EXHAUSTED`` (plus read-time ``stale_unexposed`` surfacing when
  ``N == 0`` past ``stale_unexposed_s`` -- never false graduation).
* **Conflict-Safe Non-Destructive Remediation**:
  When ``REGRESSION_DETECTED`` fires, :func:`prepare_revert` tries the revert
  in a throwaway checkout of the target's tip (``git revert --no-commit``)
  and runs the tests that cover it. Clean and green: the revert is kept on a
  session branch and held as a landing like any other (applied at the next
  restart, through every promotion gate). Newer commits on the landing's
  files, a conflict, or a revert no test proves: a structured P0
  forward-remediation ``Proposal`` through ``proposal_inbox.route_proposal``.
  Nothing is ever reverted onto the target directly.

Private ``0700``/``0600`` append-only ledger under ``StateDirs.ouroboros_dir``.
Blocking I/O functions run off the event loop via ``asyncio.to_thread``; NEVER
raises into sensor or promoter loops.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import hashlib
import json
import logging
import math
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

logger = logging.getLogger("Ouroboros.ProofOfEffect")

SCHEMA = "proof_of_effect.1"
LEDGER_FILENAME = "proof_of_effect.jsonl"

PENDING_EXPOSURE = "pending_exposure"
GRADUATED_EFFECTIVE = "graduated_effective"
REGRESSION_DETECTED = "regression_detected"
INCONCLUSIVE_EXHAUSTED = "inconclusive_exhausted"

TERMINAL_STATES: Tuple[str, ...] = (
    GRADUATED_EFFECTIVE,
    REGRESSION_DETECTED,
    INCONCLUSIVE_EXHAUSTED,
)
VALID_STATES: Tuple[str, ...] = (PENDING_EXPOSURE, *TERMINAL_STATES)

REMEDIATION_SOURCE = "proof_of_effect_regression"

_SAID: Set[str] = set()


def _say_once(key: str, text: str) -> None:
    if key not in _SAID:
        _SAID.add(key)
        logger.warning("[ProofOfEffect] %s", text)


@dataclass(frozen=True)
class ProofPolicy:
    """Validated policy configuration from ``brain_selection_policy.yaml``."""

    enabled: bool = True
    min_exposures: int = 12
    min_regression_exposures: int = 5
    min_distinct_sessions: int = 2
    max_exposures: int = 200
    stale_unexposed_s: float = 604800.0
    alpha: float = 0.05
    beta: float = 0.10
    default_baseline_rate: float = 0.20
    min_baseline_rate: float = 0.02
    max_baseline_rate: float = 0.90
    target_reduction_factor: float = 0.25
    regression_multiplier: float = 1.50
    revert_test_timeout_s: float = 300.0

    @property
    def upper_wald_bound(self) -> float:
        """Wald SPRT acceptance boundary ``A = ln((1 - beta) / alpha)`` for H1 (effective)."""
        return math.log((1.0 - self.beta) / self.alpha)

    @property
    def lower_wald_bound(self) -> float:
        """Wald SPRT rejection boundary ``B = ln(beta / (1 - alpha))`` for H0 (ineffective)."""
        return math.log(self.beta / (1.0 - self.alpha))


def policy() -> ProofPolicy:
    """Read and validate ``proof_of_effect`` from ``brain_selection_policy.yaml``.

    Falls back to conservative validated defaults if unreadable or absent (said once).
    NEVER raises.
    """
    try:
        from backend.core import policy_file
        raw = policy_file.section("proof_of_effect")
        if not raw:
            return ProofPolicy()
        cfg = ProofPolicy(
            enabled=bool(raw.get("enabled", True)),
            min_exposures=int(raw["min_exposures"]),
            min_regression_exposures=int(raw["min_regression_exposures"]),
            min_distinct_sessions=int(raw["min_distinct_sessions"]),
            max_exposures=int(raw["max_exposures"]),
            stale_unexposed_s=float(raw["stale_unexposed_s"]),
            alpha=float(raw["alpha"]),
            beta=float(raw["beta"]),
            default_baseline_rate=float(raw["default_baseline_rate"]),
            min_baseline_rate=float(raw["min_baseline_rate"]),
            max_baseline_rate=float(raw["max_baseline_rate"]),
            target_reduction_factor=float(raw["target_reduction_factor"]),
            regression_multiplier=float(raw["regression_multiplier"]),
            revert_test_timeout_s=float(raw["revert_test_timeout_s"]),
        )
        if (
            cfg.min_exposures < 1
            or cfg.min_regression_exposures < 1
            or cfg.min_distinct_sessions < 1
            or cfg.max_exposures < cfg.min_exposures
            or cfg.stale_unexposed_s <= 0.0
            or not (0.0 < cfg.alpha < 0.5)
            or not (0.0 < cfg.beta < 0.5)
            or not (0.0 < cfg.min_baseline_rate < cfg.max_baseline_rate < 1.0)
            or not (0.0 < cfg.target_reduction_factor < 1.0)
            or cfg.regression_multiplier <= 1.0
            or cfg.revert_test_timeout_s <= 0.0
        ):
            raise ValueError("proof_of_effect bounds out of valid statistical range")
        _SAID.discard("policy")
        return cfg
    except Exception as exc:  # noqa: BLE001
        _say_once("policy", f"proof_of_effect policy invalid ({exc}): using conservative defaults")
        return ProofPolicy()


def ledger_path(override_dir: Optional[Path] = None, *, name: str = LEDGER_FILENAME) -> Path:
    """Private ``0700``/``0600`` ledger path under ``StateDirs.data_dir / 'ouroboros'``
    (*name*: another private ledger of the same folder, e.g. ``sense_provenance``)."""
    if override_dir is not None:
        base = Path(override_dir)
    else:
        base = _sd.get().data_dir / "ouroboros"
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    return base / name


def _append_event(row: Dict[str, Any], *, override_dir: Optional[Path] = None,
                  name: str = LEDGER_FILENAME) -> bool:
    try:
        from backend.core.ouroboros.governance.cross_process_jsonl import flock_append_line
        path = ledger_path(override_dir, name=name)
        ok = bool(flock_append_line(path, json.dumps(row, sort_keys=True)))
        if path.exists():
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        return ok
    except Exception:  # noqa: BLE001
        logger.warning("[ProofOfEffect] ledger append failed", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# Sequential statistical engine (Wald SPRT + exact Beta-Binomial posterior)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SequentialEvidence:
    """Exact statistical state of a cohort after ``exposures`` matching observations."""

    exposures: int
    failures: int
    sessions: int
    theta0: float
    theta1: float
    theta_regression: float
    llr: float
    upper_bound: float
    lower_bound: float
    posterior_mean: float
    posterior_prob_effective: float
    verdict: str
    reason: str


def _log_sum_exp(log_terms: Sequence[float]) -> float:
    if not log_terms:
        return -math.inf
    peak = max(log_terms)
    if not math.isfinite(peak):
        return peak
    return peak + math.log(sum(math.exp(t - peak) for t in log_terms))


def beta_posterior_prob_below(k: int, n: int, threshold: float) -> float:
    """Exact ``P(p <= threshold | k, n)`` under uniform Beta(1, 1) prior.

    Uses the exact Beta-Binomial identity:
    ``I_x(k + 1, n - k + 1) = sum_{j = k + 1}^{n + 1} C(n + 1, j) x^j (1 - x)^(n + 1 - j)``
    evaluated in log-gamma space to eliminate underflow/overflow at all ``n``.
    """
    x = min(max(float(threshold), 0.0), 1.0)
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    total = n + 1
    lx = math.log(x)
    l1x = math.log(1.0 - x)
    lg_total = math.lgamma(total + 1)
    terms: List[float] = []
    for j in range(k + 1, total + 1):
        log_comb = lg_total - math.lgamma(j + 1) - math.lgamma(total - j + 1)
        terms.append(log_comb + j * lx + (total - j) * l1x)
    prob = math.exp(_log_sum_exp(terms)) if terms else 0.0
    return min(max(prob, 0.0), 1.0)


def evaluate_sequential_evidence(
    *,
    exposures: int,
    failures: int,
    distinct_sessions: int,
    baseline_rate: float,
    cfg: Optional[ProofPolicy] = None,
) -> SequentialEvidence:
    """Compute exact Wald SPRT + Beta posterior verdict for ``(exposures, failures)``."""
    pol = cfg or policy()
    n = max(0, int(exposures))
    k = min(max(0, int(failures)), n)
    s = max(0, int(distinct_sessions))

    theta0 = min(max(float(baseline_rate), pol.min_baseline_rate), pol.max_baseline_rate)
    theta1 = min(max(theta0 * pol.target_reduction_factor, 1e-6), theta0 - 1e-6)
    theta_reg = min(0.99, max(theta0 + 1e-4, theta0 * pol.regression_multiplier))

    # Log-likelihood ratio ln(P(data | H1: p=theta1) / P(data | H0: p=theta0))
    # Since theta1 < theta0:
    #   each failure (k) contributes negative log-odds,
    #   each clean exposure (n - k) contributes positive log-odds!
    llr = (
        k * math.log(theta1 / theta0)
        + (n - k) * math.log((1.0 - theta1) / (1.0 - theta0))
    )
    upper = pol.upper_wald_bound
    lower = pol.lower_wald_bound
    post_mean = (1.0 + k) / (2.0 + n)
    post_prob = beta_posterior_prob_below(k, n, theta1)

    emp_rate = (k / n) if n > 0 else 0.0

    # 1. Early / sustained regression check (requires min_regression_exposures)
    if n >= pol.min_regression_exposures:
        if llr <= lower:
            return SequentialEvidence(
                exposures=n,
                failures=k,
                sessions=s,
                theta0=theta0,
                theta1=theta1,
                theta_regression=theta_reg,
                llr=llr,
                upper_bound=upper,
                lower_bound=lower,
                posterior_mean=post_mean,
                posterior_prob_effective=post_prob,
                verdict=REGRESSION_DETECTED,
                reason=f"wald_sprt_rejected_h1 (llr={llr:.2f} <= {lower:.2f}, {k}/{n} failures)",
            )
        if k >= 2 and emp_rate >= theta_reg:
            return SequentialEvidence(
                exposures=n,
                failures=k,
                sessions=s,
                theta0=theta0,
                theta1=theta1,
                theta_regression=theta_reg,
                llr=llr,
                upper_bound=upper,
                lower_bound=lower,
                posterior_mean=post_mean,
                posterior_prob_effective=post_prob,
                verdict=REGRESSION_DETECTED,
                reason=f"empirical_rate_spiked ({emp_rate:.2%} >= {theta_reg:.2%}, {k}/{n} failures)",
            )

    # 2. Graduation check (requires BOTH min_exposures AND min_distinct_sessions AND llr >= A)
    if n >= pol.min_exposures and s >= pol.min_distinct_sessions and llr >= upper:
        return SequentialEvidence(
            exposures=n,
            failures=k,
            sessions=s,
            theta0=theta0,
            theta1=theta1,
            theta_regression=theta_reg,
            llr=llr,
            upper_bound=upper,
            lower_bound=lower,
            posterior_mean=post_mean,
            posterior_prob_effective=post_prob,
            verdict=GRADUATED_EFFECTIVE,
            reason=f"wald_sprt_accepted_h1 (llr={llr:.2f} >= {upper:.2f}, {k}/{n} across {s} sessions)",
        )

    # 3. Horizon exhaustion without crossing either boundary
    if n >= pol.max_exposures:
        return SequentialEvidence(
            exposures=n,
            failures=k,
            sessions=s,
            theta0=theta0,
            theta1=theta1,
            theta_regression=theta_reg,
            llr=llr,
            upper_bound=upper,
            lower_bound=lower,
            posterior_mean=post_mean,
            posterior_prob_effective=post_prob,
            verdict=INCONCLUSIVE_EXHAUSTED,
            reason=f"max_exposures_reached ({n}/{pol.max_exposures}, llr={llr:.2f} in ({lower:.2f}, {upper:.2f}))",
        )

    # 4. Still gathering post-SHA exposure
    missing: List[str] = []
    if n < pol.min_exposures:
        missing.append(f"exposures {n}/{pol.min_exposures}")
    if s < pol.min_distinct_sessions:
        missing.append(f"sessions {s}/{pol.min_distinct_sessions}")
    if llr < upper:
        missing.append(f"llr {llr:.2f}/{upper:.2f}")
    return SequentialEvidence(
        exposures=n,
        failures=k,
        sessions=s,
        theta0=theta0,
        theta1=theta1,
        theta_regression=theta_reg,
        llr=llr,
        upper_bound=upper,
        lower_bound=lower,
        posterior_mean=post_mean,
        posterior_prob_effective=post_prob,
        verdict=PENDING_EXPOSURE,
        reason="; ".join(missing) or "awaiting exposure",
    )


# ---------------------------------------------------------------------------
# Cohort model, subject matching, & ledger projection
# ---------------------------------------------------------------------------


@dataclass
class EffectCohort:
    """Materialized state of one landed commit's proof-of-effect cohort."""

    sha: str
    sense: str
    fingerprint: str = ""
    op_id: str = ""
    target_branch: str = "main"
    subject: Dict[str, str] = field(default_factory=dict)
    target_files: Tuple[str, ...] = ()
    baseline_rate: float = 0.20
    promoted_at: float = 0.0
    state: str = PENDING_EXPOSURE
    exposures: int = 0
    failures: int = 0
    sessions: Set[str] = field(default_factory=set)
    seen_digests: Set[str] = field(default_factory=set)
    llr: float = 0.0
    posterior_mean: float = 0.5
    posterior_prob_effective: float = 0.0
    reason: str = "awaiting exposure"
    updated_at: float = 0.0
    remediation_routed: str = ""

    def is_stale_unexposed(self, *, now: Optional[float] = None, cfg: Optional[ProofPolicy] = None) -> bool:
        pol = cfg or policy()
        ts = time.time() if now is None else float(now)
        return (
            self.state == PENDING_EXPOSURE
            and self.exposures == 0
            and self.promoted_at > 0.0
            and (ts - self.promoted_at) >= pol.stale_unexposed_s
        )


def _clean_subject(subject: Optional[Mapping[str, Any]]) -> Dict[str, str]:
    if not isinstance(subject, Mapping):
        return {}
    out: Dict[str, str] = {}
    for k, v in subject.items():
        ks = str(k or "").strip()
        vs = str(v or "").strip()
        if ks and vs and vs != "-":
            out[ks] = vs[:120]
    return out


def register_landing(
    *,
    sha: str,
    sense: str,
    fingerprint: str = "",
    op_id: str = "",
    target_branch: str = "main",
    subject: Optional[Mapping[str, Any]] = None,
    target_files: Sequence[str] = (),
    baseline_rate: Optional[float] = None,
    clock: Callable[[], float] = time.time,
    override_dir: Optional[Path] = None,
) -> bool:
    """Open a ``PENDING_EXPOSURE`` cohort for a newly promoted landing. Idempotent per SHA."""
    pol = policy()
    if not pol.enabled:
        return False
    clean_sha = str(sha or "").strip()
    from backend.core.ouroboros.governance import sense_registry
    declared = sense_registry.entry(sense)
    if not clean_sha or declared is None:
        if clean_sha and str(sense or "").strip():
            logger.warning("[ProofOfEffect] %s names the sense %r, which is not declared (senses.declared): "
                           "no cohort", clean_sha[:12], str(sense))
        return False
    clean_sense = declared.id
    existing = cohorts(override_dir=override_dir)
    if clean_sha in existing:
        return True
    p0 = (
        min(max(float(baseline_rate), pol.min_baseline_rate), pol.max_baseline_rate)
        if baseline_rate is not None
        else pol.default_baseline_rate
    )
    now = round(clock(), 3)
    row = {
        "schema": SCHEMA,
        "event": "cohort_opened",
        "sha": clean_sha,
        "sense": clean_sense,
        "fingerprint": str(fingerprint or "").strip()[:64],
        "op_id": str(op_id or "").strip()[:120],
        "target_branch": str(target_branch or "main").strip(),
        "subject": _clean_subject(subject),
        "target_files": [str(f).strip() for f in target_files if str(f).strip()][:32],
        "baseline_rate": round(p0, 6),
        "promoted_at": now,
        "at": now,
    }
    return _append_event(row, override_dir=override_dir)


def register_landing_from_git(
    repo_root: Any,
    sha: str,
    *,
    op_id: str = "",
    target_branch: str = "main",
    clock: Callable[[], float] = time.time,
    override_dir: Optional[Path] = None,
    provenance_dir: Optional[Path] = None,
) -> bool:
    """Open a cohort for the commit *sha* from the provenance it names
    (``sense_provenance.from_commit``: its ``Sense-*`` trailers and the record
    their digest names). A commit that names none, or one that does not hold,
    opens nothing. Blocking (git subprocess): call off the event loop. NEVER raises.
    """
    try:
        from backend.core.ouroboros.governance import sense_provenance
        found = sense_provenance.from_commit(repo_root, sha, override_dir=provenance_dir)
        if found is None:
            return False
        return register_landing(
            sha=sha,
            sense=found.sense_id,
            fingerprint=found.cluster_fingerprint,
            op_id=op_id or found.goal_id,
            target_branch=target_branch,
            target_files=found.target_files,
            baseline_rate=found.baseline_defect_rate if found.baseline_exposure_count > 0 else None,
            clock=clock,
            override_dir=override_dir,
        )
    except Exception:  # noqa: BLE001
        logger.debug("[ProofOfEffect] git landing registration skipped", exc_info=True)
        return False


def running_code(repo_root: Any) -> Optional[Tuple[str, float]]:
    """``(commit, since)``: the commit the JARVIS kernel running from
    *repo_root* booted on, and when that kernel started -- the code every
    record from then on was made by. None when no kernel runs from it, its
    record names no commit, or that cannot be told (nothing is then judged
    on a guess). NEVER raises."""
    try:
        from backend.core import kernel_runtime_identity
        live = kernel_runtime_identity.read_live()
        if live is None or not live.boot_sha:
            return None
        if os.path.realpath(str(repo_root)) != live.checkout_root:
            return None
        return str(live.boot_sha), float(live.started)
    except Exception:  # noqa: BLE001 -- IdentityUnknown included: unknown is not running
        logger.debug("[ProofOfEffect] the running code could not be told", exc_info=True)
        return None


#: The boot commits whose landed senses' cohorts this process has opened.
_OPENED_FOR: Set[str] = set()


def open_running_cohorts(
    repo_root: Any,
    *,
    running: Callable[[Any], Optional[Tuple[str, float]]] = running_code,
    override_dir: Optional[Path] = None,
    provenance_dir: Optional[Path] = None,
) -> List[str]:
    """Open a cohort for every sense-born commit the RUNNING kernel's code
    contains, as of that kernel's start (``running_code``): a landing is
    judged only once it runs, whichever way it reached the checkout -- a held
    landing applied at a restart (``restart_landings``), one applied by hand,
    one promoted while no kernel ran. Commits older than the policy's
    ``stale_unexposed_s`` before that start are not looked at (a cohort for
    them would only be stale). Once per boot commit per process; idempotent
    per commit. Returns the commits opened. Blocking (git). NEVER raises."""
    found = running(repo_root)
    if found is None:
        return []
    boot_sha, since = found
    if boot_sha in _OPENED_FOR:
        return []
    pol = policy()
    if not pol.enabled:
        return []
    try:
        from backend.core.ouroboros.governance import sense_provenance
        done = subprocess.run(
            ["git", "log", "--format=%H", f"--grep=^{sense_provenance.DIGEST_TRAILER}: ",
             f"--since=@{int(since - pol.stale_unexposed_s)}", boot_sha],
            cwd=str(repo_root), capture_output=True, text=True,
        )
        if done.returncode != 0:
            logger.warning("[ProofOfEffect] the running code's sense landings could not be read: %s",
                           done.stderr.strip()[:200])
            return []
        known = cohorts(override_dir=override_dir)
        opened: List[str] = []
        for sha in (line.strip() for line in done.stdout.splitlines()):
            if sha and sha not in known and register_landing_from_git(
                    repo_root, sha, clock=lambda: since, override_dir=override_dir,
                    provenance_dir=provenance_dir):
                opened.append(sha)
                logger.info("[ProofOfEffect] %s is running (boot %s): its cohort is open", sha[:12], boot_sha[:12])
        _OPENED_FOR.add(boot_sha)
        return opened
    except Exception:  # noqa: BLE001
        logger.debug("[ProofOfEffect] running cohorts not opened", exc_info=True)
        return []


def cohorts(*, override_dir: Optional[Path] = None) -> Dict[str, EffectCohort]:
    """Replay the append-only ledger into ``{sha: EffectCohort}`` in chronological order."""
    out: Dict[str, EffectCohort] = {}
    path = ledger_path(override_dir)
    if not path.exists():
        return out
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("schema") != SCHEMA:
                    continue
                sha = str(row.get("sha") or "").strip()
                if not sha:
                    continue
                ev = row.get("event")
                if ev == "cohort_opened" and sha not in out:
                    out[sha] = EffectCohort(
                        sha=sha,
                        sense=str(row.get("sense") or ""),
                        fingerprint=str(row.get("fingerprint") or ""),
                        op_id=str(row.get("op_id") or ""),
                        target_branch=str(row.get("target_branch") or "main"),
                        subject=_clean_subject(row.get("subject")),
                        target_files=tuple(str(f) for f in (row.get("target_files") or ()) if str(f)),
                        baseline_rate=float(row.get("baseline_rate") or 0.20),
                        promoted_at=float(row.get("promoted_at") or 0.0),
                        updated_at=float(row.get("at") or 0.0),
                    )
                elif ev == "exposure_batch" and sha in out:
                    cohort = out[sha]
                    for d in row.get("digests") or ():
                        cohort.seen_digests.add(str(d))
                    for sess in row.get("sessions") or ():
                        if sess:
                            cohort.sessions.add(str(sess))
                    cohort.exposures = int(row.get("exposures", cohort.exposures))
                    cohort.failures = int(row.get("failures", cohort.failures))
                    cohort.llr = float(row.get("llr", cohort.llr))
                    cohort.posterior_mean = float(row.get("posterior_mean", cohort.posterior_mean))
                    cohort.posterior_prob_effective = float(
                        row.get("posterior_prob_effective", cohort.posterior_prob_effective)
                    )
                    new_state = str(row.get("state") or cohort.state)
                    if new_state in VALID_STATES:
                        cohort.state = new_state
                    cohort.reason = str(row.get("reason") or cohort.reason)
                    cohort.updated_at = float(row.get("at") or cohort.updated_at)
                elif ev == "remediation_routed" and sha in out:
                    out[sha].remediation_routed = str(row.get("disposition") or "routed")
                    out[sha].updated_at = float(row.get("at") or out[sha].updated_at)
    except OSError:
        return {}
    return out


def failed_fixes(sense: str, fingerprint: str, *, override_dir: Optional[Path] = None) -> Tuple[str, ...]:
    """The landed fixes for one finding judged NOT to have worked, by commit.
    One still being judged, or that held, is not among them."""
    return tuple(sorted(
        c.sha for c in cohorts(override_dir=override_dir).values()
        if c.sense == sense and c.fingerprint == fingerprint
        and c.state in (REGRESSION_DETECTED, INCONCLUSIVE_EXHAUSTED)))


def active_cohorts(*, override_dir: Optional[Path] = None) -> List[EffectCohort]:
    """Cohorts still in ``PENDING_EXPOSURE``, oldest first."""
    return [
        c for c in cohorts(override_dir=override_dir).values()
        if c.state == PENDING_EXPOSURE
    ]


def _record_timestamp(record: Mapping[str, Any]) -> Optional[float]:
    """Extract Unix epoch timestamp from a sense ledger record if present."""
    for key in ("timestamp", "ts", "recorded_at", "created_at"):
        val = record.get(key)
        if isinstance(val, (int, float)) and val > 0:
            return float(val)
    at = record.get("at")
    if isinstance(at, (int, float)) and at > 0:
        return float(at)
    if isinstance(at, str) and at.strip():
        try:
            from datetime import datetime
            return datetime.fromisoformat(at.strip()).timestamp()
        except ValueError:
            return None
    return None


def _record_digest(sense: str, record: Mapping[str, Any]) -> str:
    """Deterministic privacy-safe identity hash of a sense record."""
    for id_key in ("turn_id", "observation_id", "outcome_id", "op_id", "id"):
        val = record.get(id_key)
        if val:
            return hashlib.sha256(f"{sense}:{id_key}:{val}".encode("utf-8")).hexdigest()[:16]
    # Structural hash excluding text fields
    structural = {
        k: v for k, v in record.items()
        if k not in ("text", "heard", "meant", "transcript", "words")
    }
    blob = json.dumps(structural, sort_keys=True, default=str)
    return hashlib.sha256(f"{sense}:{blob}".encode("utf-8")).hexdigest()[:16]


def matches_exposure_scope(cohort: EffectCohort, record: Mapping[str, Any]) -> bool:
    """True iff *record* exercises the exact structural subject of *cohort*."""
    if not isinstance(record, Mapping):
        return False
    session = str(record.get("session") or record.get("run_id") or "").strip()
    if not session:
        return False
    ts = _record_timestamp(record)
    if ts is not None and cohort.promoted_at > 0.0 and ts < cohort.promoted_at:
        return False

    for key, expected in cohort.subject.items():
        if key == "stage":
            spans = record.get("spans") or ()
            names = {str(s.get("name") or "") for s in spans if isinstance(s, Mapping)}
            if expected not in names and str(record.get("stage") or "") != expected:
                return False
        elif key == "app":
            app_val = str(record.get("app") or record.get("app_name") or "")
            if app_val != expected:
                looks = record.get("looks") or ()
                roles = {str(lk.get("role") or "") for lk in looks if isinstance(lk, Mapping)}
                if expected not in roles:
                    return False
        else:
            if str(record.get(key) or "") != expected:
                return False
    return True


def _commit_ancestor(repo_root: Optional[Path], sha: str, runtime_sha: str) -> bool:
    if repo_root is None or not sha or not runtime_sha:
        return True
    done = subprocess.run(
        ["git", "merge-base", "--is-ancestor", sha, runtime_sha],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    return done.returncode == 0


def observe_sense_pass(
    sense_name: str,
    records: Sequence[Any],
    clusters: Sequence[Any],
    *,
    repo_root: Optional[Path] = None,
    runtime_commit: str = "",
    clock: Callable[[], float] = time.time,
    override_dir: Optional[Path] = None,
) -> List[EffectCohort]:
    """Evaluate new matching sense records against active ``PENDING_EXPOSURE`` cohorts.

    Returns any cohorts whose state transitioned on this pass (e.g. to
    ``GRADUATED_EFFECTIVE`` or ``REGRESSION_DETECTED``). Blocking; NEVER raises.
    """
    pol = policy()
    if not pol.enabled:
        return []

    transitioned: List[EffectCohort] = []
    try:
        pending_for_sense = [
            c for c in active_cohorts(override_dir=override_dir)
            if c.sense == sense_name.lower()
        ]
        if not pending_for_sense:
            return []

        # Map each cluster fingerprint -> id(record) set of defective records
        defect_ids_by_fp: Dict[str, Set[int]] = {}
        all_defect_ids: Set[int] = set()
        for cl in clusters or ():
            fp = str(getattr(cl, "fingerprint", "") or "")
            rec_set = {id(r) for r in (getattr(cl, "records", None) or ())}
            if fp:
                defect_ids_by_fp[fp] = rec_set
            all_defect_ids |= rec_set

        for cohort in pending_for_sense:
            if runtime_commit and not _commit_ancestor(repo_root, cohort.sha, runtime_commit):
                continue

            new_digests: List[str] = []
            new_sessions: Set[str] = set()
            add_exposures = 0
            add_failures = 0

            for rec in records or ():
                if not isinstance(rec, Mapping):
                    continue
                rec_commit = str(rec.get("commit") or rec.get("git_sha") or "")
                if rec_commit and not _commit_ancestor(repo_root, cohort.sha, rec_commit):
                    continue
                if not matches_exposure_scope(cohort, rec):
                    continue
                digest = _record_digest(sense_name, rec)
                if digest in cohort.seen_digests:
                    continue
                cohort.seen_digests.add(digest)
                new_digests.append(digest)
                sess = str(rec.get("session") or rec.get("run_id") or "")
                if sess:
                    cohort.sessions.add(sess)
                    new_sessions.add(sess)
                add_exposures += 1

                # Did this specific exposure exhibit the targeted defect?
                is_defect = False
                if cohort.fingerprint:
                    if id(rec) in defect_ids_by_fp.get(cohort.fingerprint, set()):
                        is_defect = True
                elif id(rec) in all_defect_ids:
                    is_defect = True
                elif bool(rec.get("defect")) is True:
                    is_defect = True

                if is_defect:
                    add_failures += 1

            if add_exposures == 0:
                continue

            total_n = cohort.exposures + add_exposures
            total_k = cohort.failures + add_failures
            ev = evaluate_sequential_evidence(
                exposures=total_n,
                failures=total_k,
                distinct_sessions=len(cohort.sessions),
                baseline_rate=cohort.baseline_rate,
                cfg=pol,
            )
            prev_state = cohort.state
            cohort.exposures = ev.exposures
            cohort.failures = ev.failures
            cohort.llr = ev.llr
            cohort.posterior_mean = ev.posterior_mean
            cohort.posterior_prob_effective = ev.posterior_prob_effective
            cohort.state = ev.verdict
            cohort.reason = ev.reason
            now = round(clock(), 3)
            cohort.updated_at = now

            _append_event(
                {
                    "schema": SCHEMA,
                    "event": "exposure_batch",
                    "sha": cohort.sha,
                    "digests": new_digests,
                    "sessions": sorted(new_sessions),
                    "exposures": ev.exposures,
                    "failures": ev.failures,
                    "llr": round(ev.llr, 4),
                    "posterior_mean": round(ev.posterior_mean, 6),
                    "posterior_prob_effective": round(ev.posterior_prob_effective, 6),
                    "state": ev.verdict,
                    "reason": ev.reason,
                    "at": now,
                },
                override_dir=override_dir,
            )

            if ev.verdict != prev_state:
                log_fn = logger.warning if ev.verdict == REGRESSION_DETECTED else logger.info
                log_fn(
                    "[ProofOfEffect] %s (%s) -> %s: %s",
                    cohort.sha[:12], cohort.sense, ev.verdict, ev.reason,
                )
                transitioned.append(cohort)
    except Exception:  # noqa: BLE001
        logger.debug("[ProofOfEffect] sense pass observation failed", exc_info=True)
    return transitioned


# ---------------------------------------------------------------------------
# Conflict-safe rollback & P0 forward-remediation routing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RemediationPlan:
    """What was done about a ``REGRESSION_DETECTED`` cohort."""

    sha: str
    strategy: str                    # REVERT_HELD | P0_FORWARD
    summary: str
    conflicting_commits: Tuple[str, ...] = ()
    conflicted_files: Tuple[str, ...] = ()
    revert_sha: str = ""
    landing_state: str = ""          # ready_landings' state for the held revert


REVERT_HELD = "revert_held"
P0_FORWARD = "p0_forward_remediation"


def _git_in(root: Path, *args: str) -> Tuple[int, str]:
    done = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)
    return done.returncode, (done.stdout if done.returncode == 0 else done.stderr).strip()


def revert_message(cohort: EffectCohort, session_id: str) -> str:
    """The revert's commit message: what it undoes and why, and the session
    whose branch holds it (the promoter finds a landing's branch by it)."""
    from backend.core.ouroboros.governance.autocommit_evidence_attribution import session_trailer_line
    lines = [f"revert: {cohort.sha[:12]} did not help ({cohort.sense}, proof of effect)", "",
             f"This reverts commit {cohort.sha}.", "",
             f"Why: after it ran, {cohort.failures} of {cohort.exposures} exposures across "
             f"{len(cohort.sessions)} runs still showed the defect it was for ({cohort.reason}; "
             f"baseline {cohort.baseline_rate:.2%}).", "",
             f"Signal: {REMEDIATION_SOURCE} | Urgency: critical",
             f"Reverts: {cohort.sha}"]
    trailer = session_trailer_line(session_id)
    if trailer:
        lines.append(trailer)
    return "\n".join(lines)


async def prepare_revert(
    repo_root: Any,
    cohort: EffectCohort,
    *,
    session_id: str,
    manager: Any = None,
    python_bin: Optional[str] = None,
    hold: Optional[Callable[..., Any]] = None,
) -> RemediationPlan:
    """Undo a regressed landing the way any landing arrives, or say why it cannot be.

    Nothing is reverted onto the target here. In a throwaway checkout of the
    target's tip (``WorktreeManager.detached_checkout``):

    1. any newer commit on the target that touched the landing's files makes
       a revert a guess about someone's work: a P0 forward fix instead;
    2. ``git revert --no-commit`` -- a conflict is a P0 forward fix, naming
       the conflicted files;
    3. the revert is committed and the tests that cover what it touches are
       run against it (the promotion gate's own coverage check): red or none,
       a P0 forward fix;
    4. green: the revert is kept on a branch of this session and written down
       as a landing (``main_promoter.record_commit_landing`` -- the protected
       zones, the person-review rule and the kernel's hold all decide it, as
       for any landing). It is applied at the next restart.

    NEVER raises."""
    import asyncio
    import sys

    root = Path(os.path.realpath(str(repo_root)))
    target = cohort.target_branch or "main"

    def p0(why: str, **extra: Any) -> RemediationPlan:
        return RemediationPlan(sha=cohort.sha, strategy=P0_FORWARD,
                               summary=f"landing {cohort.sha[:12]} regressed ({cohort.reason}); {why}", **extra)
    try:
        if not str(session_id or "").strip():
            return p0("no O+V session to hold a revert under")
        if cohort.target_files:
            code, out = await asyncio.to_thread(_git_in, root, "log", "--format=%H", f"{cohort.sha}..{target}",
                                                "--", *cohort.target_files)
            if code != 0:
                return p0(f"the target's later history could not be read ({out[:120]})")
            newer = tuple(c for c in out.splitlines() if c.strip())
            if newer:
                return p0(f"{len(newer)} newer commit(s) touched its files ({', '.join(c[:10] for c in newer[:3])})",
                          conflicting_commits=newer)
        code, tip = await asyncio.to_thread(_git_in, root, "rev-parse", "--verify", f"refs/heads/{target}")
        if code != 0:
            return p0(f"the target {target!r} cannot be read ({tip[:120]})")
        if manager is None:
            from backend.core.ouroboros.governance.main_promoter import _manager
            manager = _manager(root)
        from backend.core.ouroboros.governance.accumulation_promotion_gate import _check_coverage
        async with manager.detached_checkout(tip) as checkout:
            where = Path(checkout)
            code, out = await asyncio.to_thread(_git_in, where, "revert", "--no-commit", cohort.sha)
            if code != 0:
                _c, listed = await asyncio.to_thread(_git_in, where, "diff", "--name-only", "--diff-filter=U")
                conflicted = tuple(f for f in listed.splitlines() if f.strip()) if _c == 0 else ()
                return p0("its revert conflicts with the target"
                          + (f" in {', '.join(conflicted[:4])}" if conflicted else f" ({out[:120]})"),
                          conflicted_files=conflicted)
            code, out = await asyncio.to_thread(_git_in, where, "commit", "-q", "-m",
                                                revert_message(cohort, session_id))
            if code != 0:
                return p0(f"its revert could not be committed ({out[:120]})")
            _c, revert_sha = await asyncio.to_thread(_git_in, where, "rev-parse", "HEAD")
            covered = await _check_coverage(revert_sha, where, python_bin=python_bin or sys.executable,
                                            timeout_s=policy().revert_test_timeout_s)
            if not covered.passed:
                return p0(f"its revert is not proven by tests ({covered.detail[:160]})", revert_sha=revert_sha)
        from backend.core.ouroboros.governance.autonomous_workspace import workspace_branch_prefix
        branch = f"{workspace_branch_prefix(session_id.strip())}revert-{cohort.sha[:12]}"
        code, out = await asyncio.to_thread(_git_in, root, "branch", branch, revert_sha)
        if code != 0:
            return p0(f"its revert could not be kept on {branch} ({out[:120]})", revert_sha=revert_sha)
        if hold is None:
            from backend.core.ouroboros.governance.main_promoter import record_commit_landing as hold
        state = str(await hold(revert_sha, manager=manager))
        return RemediationPlan(
            sha=cohort.sha, strategy=REVERT_HELD, revert_sha=revert_sha, landing_state=state,
            summary=(f"landing {cohort.sha[:12]} regressed ({cohort.reason}); its revert {revert_sha[:12]} applies "
                     f"cleanly to {target}, its tests pass ({covered.detail[:120]}), and it is held on {branch} "
                     f"as {state}"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ProofOfEffect] the revert of %s could not be prepared", cohort.sha[:12], exc_info=True)
        return p0(f"its revert could not be prepared ({type(exc).__name__}: {exc})")


async def route_regression_remediation(
    *,
    cohort: EffectCohort,
    router: Any,
    repo_root: Optional[Path],
    repo_name: str = "jarvis",
    override_dir: Optional[Path] = None,
    prepare: Optional[Callable[..., Any]] = None,
) -> str:
    """Remediate a regressed cohort (:func:`prepare_revert`): its revert held
    as a landing when it is clean and proven, else a P0 forward-fix proposal
    naming why not. Idempotent: once a cohort has ``remediation_routed`` set in
    the ledger, nothing is prepared or proposed again. NEVER raises.
    """
    if cohort.remediation_routed or repo_root is None or router is None:
        return cohort.remediation_routed or "skipped"
    try:
        import asyncio
        plan = await (prepare or prepare_revert)(
            repo_root, cohort, session_id=os.environ.get("JARVIS_OUROBOROS_SESSION_ID", ""))
        if plan.strategy == REVERT_HELD:
            disposition = f"{REVERT_HELD}:{plan.landing_state}"
            logger.warning("[ProofOfEffect] %s", plan.summary)
            await asyncio.to_thread(_append_event, {
                "schema": SCHEMA, "event": "remediation_routed", "sha": cohort.sha, "strategy": plan.strategy,
                "revert_sha": plan.revert_sha, "disposition": disposition, "at": round(time.time(), 3),
            }, override_dir=override_dir)
            return disposition
        from backend.core.ouroboros.governance.autonomy.proposal_inbox import (
            Proposal,
            route_proposal,
        )
        from backend.core.ouroboros.governance.intake.intent_envelope import make_envelope

        targets = cohort.target_files
        if not targets:
            return "no_target_files"

        description = (
            f"[P0 Proof-of-Effect Regression] Commit {cohort.sha[:12]} on sense={cohort.sense} "
            f"failed post-landing sequential verification ({cohort.reason}; "
            f"posterior failure rate={cohort.posterior_mean:.2%}, baseline={cohort.baseline_rate:.2%}). "
            f"Remediation strategy: {plan.strategy} ({plan.summary}). "
            f"Produce a surgical conflict-safe fix on {', '.join(targets[:4])}."
        )
        proposal = Proposal(
            producer=REMEDIATION_SOURCE,
            target_file=targets[0],
            description=description,
            rationale=plan.summary,
            score=0.98,
            evidence={
                "regressed_sha": cohort.sha,
                "sense": cohort.sense,
                "fingerprint": cohort.fingerprint,
                "target_files": list(targets),
                "exposures": cohort.exposures,
                "failures": cohort.failures,
                "llr": round(cohort.llr, 4),
                "strategy": plan.strategy,
                "conflicting_commits": list(plan.conflicting_commits[:8]),
                "conflicted_files": list(plan.conflicted_files[:8]),
                "unproven_revert": plan.revert_sha,
            },
        )
        disposition = str(
            await route_proposal(
                router=router,
                repo_root=repo_root,
                proposal=proposal,
                envelope_factory=lambda p=proposal: make_envelope(
                    source=REMEDIATION_SOURCE,
                    description=p.description,
                    target_files=tuple(targets),
                    repo=repo_name,
                    confidence=0.98,
                    urgency="critical",
                    evidence=dict(p.evidence),
                    requires_human_ack=False,
                ),
            )
        )
        await asyncio.to_thread(
            _append_event,
            {
                "schema": SCHEMA,
                "event": "remediation_routed",
                "sha": cohort.sha,
                "strategy": plan.strategy,
                "disposition": disposition,
                "at": round(time.time(), 3),
            },
            override_dir=override_dir,
        )
        return disposition
    except Exception:  # noqa: BLE001
        logger.warning("[ProofOfEffect] remediation routing failed for %s", cohort.sha[:12], exc_info=True)
        return "routing_failed"


def reset_for_tests() -> None:
    _SAID.clear()
    _OPENED_FOR.clear()


__all__ = [
    "EffectCohort",
    "GRADUATED_EFFECTIVE",
    "INCONCLUSIVE_EXHAUSTED",
    "PENDING_EXPOSURE",
    "ProofPolicy",
    "REGRESSION_DETECTED",
    "REMEDIATION_SOURCE",
    "P0_FORWARD",
    "REVERT_HELD",
    "RemediationPlan",
    "SCHEMA",
    "SequentialEvidence",
    "active_cohorts",
    "beta_posterior_prob_below",
    "cohorts",
    "evaluate_sequential_evidence",
    "ledger_path",
    "matches_exposure_scope",
    "observe_sense_pass",
    "open_running_cohorts",
    "prepare_revert",
    "policy",
    "register_landing",
    "register_landing_from_git",
    "revert_message",
    "reset_for_tests",
    "route_regression_remediation",
    "running_code",
]
