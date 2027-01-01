"""core.ref_prefixes: every short reference prefix, once, with its one owner.

Adversarial: a duplicate anywhere in the registry, a literal prefix written
anywhere else in backend (a new kind of reference minted without declaring
it, or a declared one spelled again), an owner that does not take its
prefix from here, and the vocabulary a person already reads changing by
accident.
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

import pytest

from backend.core import ref_prefixes as rp

REPO = Path(__file__).resolve().parents[2]
REGISTRY = "backend/core/ref_prefixes.py"

#: What a person reads today, byte for byte. A change here is a change to
#: every log line, journal and muscle memory that names one of these.
VOCABULARY: Dict[str, str] = {
    "OP": "o-", "FINDING": "f-", "INCIDENT": "i-", "TURN": "v-",
    "TOOL_BODY": "t-", "DIFF": "d-", "NARRATIVE": "n-", "MILESTONE": "ms-", "BACKGROUND_COMMAND": "bg-",
    "ASIDE": "a-", "SESSION": "s-", "MOLT_POST": "m-", "PERMISSION": "p-", "QA": "q-",
    "REPAIR_BRANCH": "b-", "TIMELINE": "r-", "COMMIT_AUTHORITY": "c-", "BOOKMARK": "bk-",
    "LINK_FRAME": "l-", "CONTEXT_MANIFEST": "mf-", "PHASE_BOUNDARY_CALL": "pb-", "GRANT": "ga-",
    "META_GOAL": "mg-", "MEMORY_ADMISSION": "ma-", "WORKSPACE_CHECKPOINT": "cp-",
    "REFACTOR_CHECKPOINT": "rc-", "UTTERANCE": "u-", "COMPUTER_USE_SESSION": "cu-",
    "WEBSOCKET_REQUEST": "ws-", "DOUBLEWORD_OP": "dw-", "WAKEUP": "wk-", "CONSOLE_FOLD": "fd-",
    "OPERATION_ID": "op-", "BATTLE_SESSION": "bt-",
}


# ------------------------------------------------------------------ the registry itself
def test_every_prefix_is_declared_once_with_no_exceptions():
    prefixes = [ref.prefix for ref in rp.REFS]
    assert len(prefixes) == len(set(prefixes)), sorted(p for p in prefixes if prefixes.count(p) > 1)


def test_every_prefix_has_the_declared_shape_an_owner_and_what_it_names():
    for ref in rp.REFS:
        assert rp.SHAPE.match(ref.prefix), ref
        assert ref.names.strip() and ref.owner.startswith("backend."), ref
    assert all(rp.SHAPE.match(key) for key in rp.KEY_NAMES)


def test_the_vocabulary_a_person_reads_is_byte_for_byte_what_it_was_meant_to_be():
    assert {name: getattr(rp, name) for name in VOCABULARY} == VOCABULARY
    assert rp.CONTEXT_ENTRY == {"file_read": "cf-", "tool_call": "ct-", "error": "ce-",
                                "decision": "cd-", "question": "cq-"}
    assert rp.CONTEXT_ENTRY_OTHER == "cx-" and (rp.KEY_CTRL, rp.KEY_SHIFT) == ("c-", "s-")


def test_every_named_prefix_is_in_the_registry_and_nothing_unnamed_is():
    named = set(VOCABULARY.values()) | set(rp.CONTEXT_ENTRY.values()) | {rp.CONTEXT_ENTRY_OTHER}
    assert {ref.prefix for ref in rp.REFS} == named


def test_the_four_collisions_are_gone():
    """t- (tool body / background command), s- (aside / session), m-
    (milestone / Moltbook post), p- (permission / unnamed plan): one each."""
    owners = {ref.prefix: ref.owner for ref in rp.REFS}
    assert owners["t-"].endswith("tool_render_store") and owners["bg-"].endswith("command_plane")
    assert owners["s-"].endswith("foreground_session") and owners["a-"].endswith("side_channel")
    assert owners["m-"].endswith("moltbook") and owners["ms-"].endswith("transcript_milestones")
    assert owners["p-"].endswith("permission_decision_archive")


@pytest.mark.parametrize("ref,prefix", [
    ("t-3", "t-"), ("bk-12", "bk-"), ("s-1a2b3c", "s-"), ("o-82", "o-"), ("cq-9f", "cq-"),
])
def test_a_reference_is_known_by_its_prefix(ref, prefix):
    assert rp.kind_of(ref) is rp.ref_of(prefix) and rp.kind_of(ref).prefix == prefix


@pytest.mark.parametrize("ref", ["", "t3", "x-1", "zz-123", "-3", None, "T-3", "unit-3"])
def test_what_no_declared_prefix_names_is_nothing(ref):
    assert rp.kind_of(ref) is None


@pytest.mark.parametrize("source,value", [
    ("ref_prefixes.BOOKMARK", "bk-"), ("BOOKMARK", "bk-"), ("ref_prefixes.SHAPE", None),
    ("ref_prefixes.ref_of", None), ("other.BOOKMARK", None), ("'bk-'", None), ("ref_prefixes.NOPE", None),
    ("ref_prefixes._GOV", None), ("ref_prefixes.__doc__", None), ("ref_prefixes.KEY_CTRL", "c-"),
])
def test_value_of_reads_only_a_declared_prefix_constant(source, value):
    assert rp.value_of(ast.parse(source, mode="eval").body) == value


# ------------------------------------------------------------------ the rest of backend
#: What the source of a file must hold for a string in it to be a short
#: prefix, or for an f-string to begin with one: a quote, at most two letters,
#: the dash, then the quote or brace that ends the literal (a line may be
#: continued inside it) -- or a character written as an escape. A file without
#: it is not parsed: reading 3,800 trees took a slow machine over 2 minutes.
_CONTINUED = r"(?:\\\r?\n)*"
_MAY_SPELL = re.compile(rf"""["']{_CONTINUED}[a-z]{{0,1}}{_CONTINUED}[a-z]{{0,1}}{_CONTINUED}-{_CONTINUED}["'{{]"""
                        r"""|\\(?:x2d|0?55|u002d|U0000002d|N\{)|\\[xuU0-7][^"'\n]*-["'{]""", re.IGNORECASE)


def _backend_sources() -> Iterator[Tuple[str, ast.AST]]:
    listed = subprocess.run(["git", "ls-files", "backend"], cwd=REPO, capture_output=True, text=True,
                            check=True).stdout.split()
    for path in listed:
        if not path.endswith(".py") or path == REGISTRY or "/tests/" in path \
                or Path(path).name.startswith("test_"):
            continue
        try:
            source = (REPO / path).read_text(encoding="utf-8")
            if _MAY_SPELL.search(source):
                yield path, ast.parse(source)
        except (SyntaxError, UnicodeDecodeError):
            continue


def _short(value: object) -> bool:
    return isinstance(value, str) and bool(rp.SHAPE.match(value))


def _spelled(node: ast.AST) -> bool:
    """*node* writes a short prefix: as a whole string, or as the literal
    head of an f-string or a concatenation (``f"t-{n}"``, ``"t-" + n``)."""
    if isinstance(node, ast.Constant):
        return _short(node.value)
    if isinstance(node, ast.JoinedStr) and len(node.values) > 1:
        head = node.values[0]
        return isinstance(head, ast.Constant) and _short(head.value)
    return False


def _spellings(tree: ast.AST) -> List[int]:
    """The lines of *tree* that write a short prefix."""
    nodes = list(ast.walk(tree))
    joined_parts = {id(v) for n in nodes if isinstance(n, ast.JoinedStr) for v in n.values}
    return [node.lineno for node in nodes if id(node) not in joined_parts and _spelled(node)]


@pytest.mark.parametrize("source", [
    'x = "o-"', "x = 'op-'", 'x = f"o-{n}"', 'x = "t-" + n', 'x = "o" "-"', 'x = "o" \'p-\'', 'x = """o-"""',
    'x = r"o-"', 'x = f"o-" f"{n}"', 'x = "o\\x2d"', 'x = "o\\u002d"', 'x = "o\\55"', 'x = "o\\055"', 'x = "\\x6f-"',
    'x = "o\\N{HYPHEN-MINUS}"', 'x = "o\\U0000002d"', 'x = ("o"\n     "-")', 'x = "o-\\\n"', 'x = "o-" "" ""',
    'x = "\\\no-"', 'x = "o\\\np-"',
    'x = "\\157-"'])
def test_no_way_to_write_a_prefix_is_skipped_unread(source):
    assert _spellings(ast.parse(source)) and _MAY_SPELL.search(source)


@pytest.mark.parametrize("source", ['x = "foo-"', "x = a - b", 'x = "o-1"', 'x = f"{n}-{m}"[0]'])
def test_what_is_not_a_prefix_is_not_one(source):
    assert not _spellings(ast.parse(source))


def test_no_short_prefix_is_spelled_anywhere_in_backend_but_the_registry():
    found = [f"{path}:{line}" for path, tree in _backend_sources() for line in _spellings(tree)]
    assert found == [], "declare it in backend/core/ref_prefixes.py and import it: " + ", ".join(found)


def _owner_source(owner: str) -> str:
    return (REPO / (owner.replace(".", "/") + ".py")).read_text(encoding="utf-8")


def _names_for(prefix: str) -> List[str]:
    return [name for name, value in vars(rp).items()
            if name.isupper() and value == prefix and name not in ("KEY_CTRL", "KEY_SHIFT")]


@pytest.mark.parametrize("ref", rp.REFS, ids=lambda ref: ref.prefix)
def test_every_owner_takes_its_prefix_from_the_registry(ref):
    source = _owner_source(ref.owner)
    names = _names_for(ref.prefix) or ["CONTEXT_ENTRY"]
    assert "ref_prefixes" in source and any(f"ref_prefixes.{name}" in source for name in names), ref


def test_the_spine_families_are_the_registry_letters():
    from backend.core import event_spine
    assert {family: letter + "-" for family, letter in event_spine.ID_PREFIX.items()} == {
        "finding": rp.FINDING, "incident": rp.INCIDENT, "op": rp.OP, "turn": rp.TURN}


def test_the_moltbook_fence_checks_its_own_posts_and_diffs_by_the_registry():
    from backend.core.ouroboros.governance import moltbook
    assert [m.group(0) for m in moltbook._REF_RE.finditer("m-3 d-4 ms-5 t-6 xm-7")] == ["m-3", "d-4"]
