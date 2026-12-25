"""Exercise 119.1: paths that avoid every gate, and the fewest gates that cover them (§119.4).

§119.4 names a pattern: "A gate says nothing about the paths that do not call it." Here the system is a
directed graph. Nodes are functions; an edge u -> v means a picture made or held in u is handed to v.
Sources are captures, sinks are exits to a model, and a gate is a node that runs the screen gate's check.
A path is covered if one of its nodes (its ends included) is a gate.

The graph below is drawn from jarvis 6cb13aea1b and is simplified. Its three captures are the single
pictures AG12 lists (backend/api/unified_command_processor.py:6242, backend/vision/lean_loop.py:1579,
backend/core/look_and_act.py:366). Their gate calls are frame_gate.require_payload_egress
(backend/core/frame_gate.py:282-288; called at unified_command_processor.py:6304, lean_loop.py:763 and
:998, look_and_act.py:245). Their exit is the paid seam, which since #71356 runs image_egress.sending
(backend/core/voice_brain_lane.py:782; backend/core/image_egress.py:660-679); prime_client._checked
(backend/core/prime_client.py:639-644) is the J-Prime exit. Which module leaves by which exit follows the
BUILDERS table of tests/core/test_image_egress_ratchet.py:34-55. Left out: every other caller, the
approval registry, the profiles (a gate here is a yes or no), the stop control and the stream path.
Each edge stands for a chain of calls that was not traced call by call. BEFORE_71356 makes lean_loop's
messages go straight to the paid seam, as AG7 says they did at 882a27d390; the other edges of that
graph are kept as at 6cb13aea1b, which is a simplification.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/s119 -k ex_119_1
Use only the standard library.
"""
from __future__ import annotations

from collections import deque
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Set, Tuple

Graph = Mapping[str, Iterable[str]]

#: A small graph drawn from §119.4 (AG7) and the ratchet test's BUILDERS table at 6cb13aea1b.
#: Each edge stands for a chain of calls; nothing here was traced call by call.
CAPTURES = ("ucp.screencapture", "lean_loop.screencapture_fallback", "look_and_act.picture_of_the_display")
EXITS = ("voice_brain_lane.paid_call", "prime_client.post")
GATE = "frame_gate.require_payload_egress"
AFTER_71356: Dict[str, Tuple[str, ...]] = {
    "ucp.screencapture": ("ucp.handle_screen_observation",),
    "ucp.handle_screen_observation": (GATE,),
    "lean_loop.screencapture_fallback": ("lean_loop.messages",),
    "lean_loop.messages": (GATE,),
    "look_and_act.picture_of_the_display": ("look_and_act.ask",),
    "look_and_act.ask": (GATE,),
    GATE: ("voice_brain_lane.paid_call",),
}
#: The same, with lean_loop's messages going straight to the paid seam, as AG7 says they did at 882a27d390.
BEFORE_71356: Dict[str, Tuple[str, ...]] = dict(AFTER_71356, **{"lean_loop.messages": ("voice_brain_lane.paid_call",)})


def nodes_of(graph: Graph) -> Set[str]:
    """Every node named in *graph*, as a key or as a successor."""
    out: Set[str] = set(graph)
    for succ in graph.values():
        out.update(succ)
    return out


def ungated_pairs(graph: Graph, sources: Iterable[str], sinks: Iterable[str],
                  gates: Iterable[str]) -> Set[Tuple[str, str]]:
    """Every (source, sink) pair joined by a directed path on which no node is a gate.

    *graph* maps a node to its successors; a node that is only a successor has none. A source or sink
    that is itself a gate is covered, so it is in no pair. A node that is both a source and a sink and
    not a gate gives the pair (node, node): the path of length zero. Unknown names are allowed and have
    no successors. Required: O(|S| (V + E)), one search from each source that never enters a gate.
    """
    raise NotImplementedError


def shortest_ungated_path(graph: Graph, source: str, sink: str, gates: Iterable[str]) -> Optional[List[str]]:
    """A path with the fewest edges from *source* to *sink* through no gate, as a list of nodes from
    *source* to *sink* inclusive, or None when there is none (including when an end is a gate).
    [source] when source == sink and it is not a gate. Any shortest path is accepted. O(V + E).
    """
    raise NotImplementedError


def min_extra_gates(graph: Graph, sources: Iterable[str], sinks: Iterable[str], gates: Iterable[str] = (),
                    fixed: Iterable[str] = ()) -> Optional[FrozenSet[str]]:
    """The fewest extra nodes to gate so that, with *gates*, ungated_pairs is empty.

    A node in *fixed* cannot hold a gate (code that may not be changed). Existing gates are never
    returned. Return frozenset() when nothing is uncovered, and None when no set will do: some ungated
    path runs through fixed nodes only. Minimum sets are not unique, so return the one nearest the
    sources: after a maximum flow, the nodes whose entry is reachable from the super-source in the
    residual network and whose exit is not. Method: a minimum vertex cut by max-flow with node
    splitting (each node v becomes v_in -> v_out of capacity 1, or "infinite" if v is fixed; every
    edge u -> v becomes u_out -> v_in of infinite capacity). Edmonds-Karp is enough:
    O(V E^2) at worst, and here O(k E) for a cut of size k, as every augmenting path carries 1.
    """
    raise NotImplementedError
