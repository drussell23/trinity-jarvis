"""Exercise 4.4 — the semantic loop breaker as a bounded window (§19.5).

``SemanticLoopBreaker`` (``cognitive_loop_breaker.py:84``) watches the last three
rounds of tool calls. It trips when every consecutive pair of them calls the
same set of tool names with argument signatures at least 90 % similar
(``difflib.SequenceMatcher``). The tool loop nudges the model on the first trip
and ejects on the second (``tool_executor.py:6839-6859``). Implement the
signature and the breaker, then use them to see two of its weaknesses.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-iv -k ex_4_4
Use only the standard library.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence, Tuple

# Defaults with no JARVIS_* variable set (cognitive_loop_breaker.py:34-53).
WINDOW = 3            # JARVIS_VENOM_LOOP_BREAKER_WINDOW (never below 2)
SIMILARITY = 0.9      # JARVIS_VENOM_LOOP_BREAKER_SIMILARITY

Call = Tuple[str, Mapping[str, Any]]     # (tool name, arguments)


def call_signature(calls: Sequence[Call]) -> str:
    """``call_signature`` (``:55``): one round's order-independent signature.

    Each call becomes ``f"{name}({args})"`` where ``args`` is
    ``",".join(f"{k}={v}" for k in sorted(arguments, key=str))``; the parts are sorted,
    joined with ``"|"``, stripped, lower-cased, and every run of whitespace becomes a
    single space. An empty round gives ``""``.
    """
    raise NotImplementedError


class LoopBreaker:
    """``SemanticLoopBreaker``: a ring buffer of the last ``window`` observed rounds."""

    def __init__(self, window: int = WINDOW, threshold: float = SIMILARITY) -> None:
        raise NotImplementedError

    def observe(self, calls: Sequence[Call]) -> bool:
        """Record a round; return True iff the model is repeating itself.

        An empty round, or one whose signature is ``""``, returns False and is NOT
        recorded. Otherwise append ``(frozenset(names), signature)``, dropping the
        oldest entry beyond ``window``. With fewer than ``window`` entries return False.
        Otherwise return True iff for every consecutive pair of the window the name sets
        are equal and the ``SequenceMatcher(None, a, b).ratio()`` of the signatures is at
        least the threshold. Memory O(window); time O(window * L^2) worst case for
        signatures of length L.
        """
        raise NotImplementedError

    def reset(self) -> None:
        """Clear the window (the real class has this method; the loop never calls it)."""
        raise NotImplementedError
