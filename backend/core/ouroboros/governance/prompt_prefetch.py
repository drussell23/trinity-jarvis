"""Prompt prefetch — the expensive, op-stable prompt sections, computed off-loop.

Why this exists (2026-10-20)
----------------------------
The generation prompt builders are synchronous (ten call sites across the
providers), and two of their sections are not cheap:

* the AST signature anchor (``ast_signature_anchor.build_signature_anchor``):
  module-index walk + file reads + ``ast.parse`` of every anchored module --
  660 ms on the event loop in one live op (py-spy, bt-2026-10-20-052919);
* the relevant-experience recall (``episodic_core.render_relevant_context``):
  an ONNX embedding of the op's description -- 120-280 ms per call.

Both are pure functions of inputs that do not change while an op generates:
``(target_files, description, repo_root)``. So they are computed ONCE, at the
async seam every GENERATE-bound op already passes (beside
``test_exemplars.with_exemplar``, in the PLAN runner and its orchestrator
twin), through the one off-loop primitive:

* the anchor on the PROCESS pool (``offload(cpu_bound=True)``) -- pure-Python
  AST work holds the GIL, so a thread would still starve the loop;
* the recall on the THREAD pool (``offload(cpu_bound=False)``) -- the
  embedding model lives in this process and ONNX releases the GIL; a process
  worker would load its own copy of the model.

The result rides the context as :class:`PromptPrefetch`, stamped with the
inputs it was computed for -- the same pattern as ``dependency_summary``
(computed at CONTEXT_EXPANSION, read by the builders). A builder takes the
prefetched section only while the context still has those inputs (a
GENERATE_RETRY that re-targets falls back to computing inline, exactly as
before); a section that could not be prefetched is simply absent and the
builder computes it, so nothing is ever lost -- only moved off the loop.
NEVER raises.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
from pathlib import Path
from typing import Any, Optional, Sequence, Tuple

logger = logging.getLogger("Ouroboros.PromptPrefetch")

#: Sections a builder may take from the prefetch, by field name.
SIGNATURE_ANCHOR = "signature_anchor"
RELEVANT_EXPERIENCE = "relevant_experience"


@dataclasses.dataclass(frozen=True)
class PromptPrefetch:
    """Prompt sections computed off-loop for one set of op inputs. ``None``
    means "not prefetched" (the builder computes it); ``""`` is a real answer
    ("nothing to inject")."""

    key: str
    signature_anchor: Optional[str] = None
    relevant_experience: Optional[str] = None
    #: The inputs ``key`` digests, kept so a miss can say WHICH one moved.
    inputs: Tuple[Tuple[str, ...], str, str] = ((), "", "")


def inputs_key(target_files: Sequence[str], description: str, repo_root: Any) -> str:
    """The identity of the inputs every prefetched section is a function of."""
    h = hashlib.sha256()
    for part in (*(str(t) for t in target_files or ()), "\0", description or "",
                 "\0", str(Path(str(repo_root)).resolve()) if repo_root else ""):
        h.update(part.encode("utf-8", "replace"))
        h.update(b"\x1f")
    return h.hexdigest()


def _root_str(repo_root: Any) -> str:
    return str(Path(str(repo_root)).resolve()) if repo_root else ""


def _ctx_inputs(ctx: Any, repo_root: Any) -> Tuple[Tuple[str, ...], str, str]:
    """``(targets, description sha256, resolved root)`` -- what ``key`` digests."""
    targets = tuple(str(t) for t in getattr(ctx, "target_files", ()) or ())
    description = str(getattr(ctx, "description", "") or "")
    return (targets, hashlib.sha256(description.encode("utf-8", "replace")).hexdigest(),
            _root_str(repo_root))


def _ctx_key(ctx: Any, repo_root: Any) -> str:
    return inputs_key(tuple(getattr(ctx, "target_files", ()) or ()),
                      str(getattr(ctx, "description", "") or ""), repo_root)


def _moved(pf: "PromptPrefetch", ctx: Any, repo_root: Any) -> str:
    """Which inputs differ from the ones *pf* was computed for."""
    now = _ctx_inputs(ctx, repo_root)
    names = ("targets", "description", "root")
    return ", ".join(n for n, a, b in zip(names, pf.inputs, now) if a != b) or "unknown"


def prefetched(ctx: Any, section: str, repo_root: Any) -> Optional[str]:
    """The prefetched *section* when it was computed for *ctx*'s current
    inputs, else ``None`` (compute it). NEVER raises."""
    try:
        pf = getattr(ctx, "prompt_prefetch", None)
        if not isinstance(pf, PromptPrefetch):
            return None
        if pf.key != _ctx_key(ctx, repo_root):
            logger.debug(
                "[PromptPrefetch] op=%s inputs changed since the prefetch "
                "(%s; root %s) -- %s computed inline",
                getattr(ctx, "op_id", "?"), _moved(pf, ctx, repo_root), repo_root, section,
            )
            return None
        value = getattr(pf, section, None)
        return value if isinstance(value, str) else None
    except Exception:  # noqa: BLE001
        return None


async def _section(fn: Any, *args: Any, cpu_bound: bool) -> Optional[str]:
    from backend.core.ouroboros.governance.cooperative_fs_io import (  # noqa: PLC0415
        is_offload_error, offload,
    )
    try:
        out = await offload(fn, *args, cpu_bound=cpu_bound)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — a pickling bug degrades, never blocks GENERATE
        logger.debug("[PromptPrefetch] %s could not be offloaded",
                     getattr(fn, "__name__", fn), exc_info=True)
        return None
    if is_offload_error(out):
        logger.debug("[PromptPrefetch] %s degraded: %s", getattr(fn, "__name__", fn), out)
        return None
    return out if isinstance(out, str) else None


async def _compute(ctx: Any, repo_root: Any) -> Optional[PromptPrefetch]:
    """Both sections for *ctx*'s current inputs, concurrently and off-loop;
    None when neither could be computed."""
    from backend.core.ouroboros.governance.ast_signature_anchor import (  # noqa: PLC0415
        build_signature_anchor,
    )
    from backend.core.ouroboros.governance.episodic_core import (  # noqa: PLC0415
        render_relevant_context,
    )
    targets = tuple(str(t) for t in getattr(ctx, "target_files", ()) or ())
    description = str(getattr(ctx, "description", "") or "")
    anchor, relevant = await asyncio.gather(
        _section(build_signature_anchor, targets, description, str(repo_root),
                 cpu_bound=True),
        _section(render_relevant_context, description, cpu_bound=False),
    )
    if anchor is None and relevant is None:
        return None
    return PromptPrefetch(
        key=inputs_key(targets, description, repo_root),
        signature_anchor=anchor, relevant_experience=relevant,
        inputs=_ctx_inputs(ctx, repo_root),
    )


async def with_prompt_prefetch(ctx: Any, repo_root: Path) -> Any:
    """*ctx* carrying its op-stable prompt sections, computed concurrently and
    off-loop; *ctx* unchanged when nothing could be prefetched. NEVER raises."""
    try:
        pf = await _compute(ctx, repo_root)
        if pf is None:
            return ctx
        return dataclasses.replace(ctx, prompt_prefetch=pf, previous_hash=ctx.context_hash)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("[PromptPrefetch] context prefetch degraded", exc_info=True)
        return ctx


async def ensure_prompt_prefetch(ctx: Any, repo_root: Any) -> None:
    """Bring *ctx*'s prefetch up to date for its CURRENT inputs, in place,
    before a synchronous builder reads it.

    Called by every async generation path immediately before it runs a
    builder, with the root that builder will be given. The PLAN seam computes
    the prefetch once, but a context can reach a builder with other inputs
    (a fallback lane after a rejected candidate, a retry), and the builder
    then computed both sections ON the loop -- an ONNX embedding and a git
    fingerprint inside the sync builder (py-spy 2026-10-20). A prefetch that
    already matches costs one digest. Assigned in place because the context
    the caller holds is the one its retries reuse; ``prompt_prefetch`` is a
    cache of the context's own inputs, not part of its state, so its hash
    chain is unaffected. NEVER raises."""
    try:
        pf = getattr(ctx, "prompt_prefetch", None)
        if isinstance(pf, PromptPrefetch) and pf.key == _ctx_key(ctx, repo_root):
            return
        fresh = await _compute(ctx, repo_root)
        if fresh is not None:
            object.__setattr__(ctx, "prompt_prefetch", fresh)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — the builder computes inline, as before
        logger.debug("[PromptPrefetch] ensure degraded", exc_info=True)


__all__ = ["PromptPrefetch", "RELEVANT_EXPERIENCE", "SIGNATURE_ANCHOR",
           "ensure_prompt_prefetch", "inputs_key", "prefetched", "with_prompt_prefetch"]
