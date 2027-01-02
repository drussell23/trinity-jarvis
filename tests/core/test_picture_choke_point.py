"""One way out for a picture of the screen (operator lock 5, 2026-12-29), read from the source.

``backend/vision/outgoing_picture.py`` paints at full size and only then shrinks and encodes. Here:
no module that sends pictures shrinks or encodes one itself; nobody else writes a picture down as
painted; the policy asks for it of every caller that sends the screen; and no reader that decides
what may leave answers yes or no (lock 1: clean, sensitive or unknown, with a reason).
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

import pytest

from backend.core import frame_gate, image_egress, painted_pictures, policy_file

ROOT = Path(__file__).resolve().parents[2]
CHOKE = "backend/vision/outgoing_picture.py"

#: Names only a module that sends pictures uses: the gate's questions, the choke point, the one client.
SENDS = frozenset({"require_payload_egress", "evaluate_payload_egress", "evaluate_frame_egress", "seal_screen",
                   "outgoing_picture", "get_local_vision_client", "send_vision_request"})
#: Methods that make a picture smaller or encode it.
MAKES = frozenset({"resize", "thumbnail", "imencode", "reduce", "tobitmap"})

#: (file, function) -> why. Each one is read by a person.
EXEMPT: Dict[Tuple[str, str], str] = {
    ("backend/vision/local_vision_client.py", "to_jpeg"):
        "makes a picture already painted smaller for the model; encode() carries the mark over, and one "
        "that has none is refused by the gate",
    ("backend/vision/lean_loop.py", "_encode_cu_frame"):
        "Windows, where the windows on the screen are not read yet: its picture is never written down as "
        "painted, so the gate refuses to send it",
}
for _file, _fn, _why in (
    ("backend/vision/ghost_observation.py", "_encode_png", "the frame kept on this Mac and read by its own OCR"),
    ("backend/vision/ocr_processor.py", "_downsample_if_needed", "read by this Mac's own OCR"),
    ("backend/vision/ocr_processor.py", "_jpeg", "read by this Mac's own OCR"),
    ("backend/vision/vision_reflex.py", "_reflex_ocr_server", "read by this Mac's own OCR"),
    ("backend/vision/vision_reflex.py", "_reflex_green_hud", "read by this Mac's own OCR"),
    ("backend/vision/claude_vision_analyzer_main.py", "_compute_hash", "hashed, never sent"),
    ("backend/vision/claude_vision_analyzer_main.py", "_resize_image", "the old analyzer: never written down as "
     "painted, so the gate at the paid seam refuses its pictures (its removal waits on the operator)"),
    ("backend/vision/claude_vision_analyzer_main.py", "_compress_and_encode", "the old analyzer, as above"),
    ("backend/vision/claude_vision_analyzer_main.py", "_encode_image", "the old analyzer, as above"),
):
    EXEMPT[(_file, _fn)] = _why
#: Who may say a picture was painted.
WRITERS = {"record": {CHOKE, "backend/core/painted_pictures.py"}, "carry": {"backend/vision/local_vision_client.py"}}
#: The modules that decide what may leave.
READERS = ("backend/core/egress_verdict.py", "backend/ghost_hands/window_privacy.py", "backend/vision/system_layers.py",
           "backend/core/page_words.py", "backend/ghost_hands/page_reader.py",
           "backend/vision/sending_rule.py", "backend/vision/window_facts.py", "backend/vision/sending_mask.py",
           "backend/vision/capture_bracket.py", "backend/vision/ring_shot.py", CHOKE)


#: (file, function) -> a yes or no that is not a reading of the Mac.
PLAIN = {
    ("backend/ghost_hands/window_privacy.py", "ask"): "whether Accessibility answered: how an unknown is told",
    ("backend/ghost_hands/window_privacy.py", "_inside"): "whether Accessibility answered: how an unknown is told",
    ("backend/core/page_words.py", "_known"): "whether the browser named its page: an unknown is told by same_page",
    ("backend/vision/system_layers.py", "holds"): "whether the policy's line names a level",
    ("backend/vision/system_layers.py", "_owned"): "whether the policy names an owner; one not known is not named",
}


def _name(node: ast.AST) -> Optional[str]:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None


def _files() -> List[str]:
    out = subprocess.run(["git", "ls-files", "backend/*.py", "unified_supervisor.py"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout.splitlines()
    return [f for f in out if "/tests/" not in f and "/archive/" not in f]


def _names(tree: ast.AST) -> set:
    found = {_name(n) for n in ast.walk(tree)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found |= {a.name.rsplit(".", 1)[-1] for a in node.names}
    return found


def _owners(tree: ast.AST) -> Dict[int, str]:
    return {id(n): fn.name for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            for n in ast.walk(fn)}


def _made(tree: ast.AST) -> Iterator[Tuple[int, str, str]]:
    owner = _owners(tree)
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)):
        picture_saved = call.func.attr == "save" and (len(call.args) > 1 or any(k.arg == "format" for k in call.keywords))
        if call.func.attr in MAKES or picture_saved:
            yield call.lineno, owner.get(id(call), "<module>"), call.func.attr


def _senders() -> Iterator[Tuple[str, ast.AST]]:
    for path in _files():
        source = (ROOT / path).read_text(errors="replace")
        if path != CHOKE and any(name in source for name in SENDS):
            tree = ast.parse(source, filename=path)
            if _names(tree) & SENDS:
                yield path, tree


def test_no_sender_makes_a_picture_smaller_or_encodes_one_itself():
    found = {(path, fn): f"{path}:{line} {fn}: {what}" for path, tree in _senders() for line, fn, what in _made(tree)}
    wrong = sorted(said for key, said in found.items() if key not in EXEMPT)
    assert not wrong, "a picture made outside outgoing_picture.encoded:\n  " + "\n  ".join(wrong)
    assert sorted(set(EXEMPT) - set(found)) == [], "an exemption for something that is gone"


def test_only_the_choke_point_says_a_picture_was_painted():
    for path in _files():
        source = (ROOT / path).read_text(errors="replace")
        if "painted_pictures" not in source:
            continue
        for call in (n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)):
            what = _name(call.func)
            if what in WRITERS and isinstance(call.func, ast.Attribute) and _name(call.func.value) == "painted_pictures":
                assert path in WRITERS[what], f"{path}:{call.lineno} says a picture was painted"


def test_the_register_is_named_only_where_it_is_written_read_and_handed_on():
    """By any name: an import under another one would pass the rule above."""
    named = {path for path in _files() if "painted_pictures" in (ROOT / path).read_text(errors="replace")}
    assert named == {"backend/core/painted_pictures.py", CHOKE, "backend/core/frame_gate.py",
                     "backend/vision/local_vision_client.py"}


def test_only_the_choke_point_makes_a_painted_picture():
    """Made by hand, one would be encoded and written down as painted without having been."""
    makers = {path for path in _files() if "Painted" in (ROOT / path).read_text(errors="replace")
              for call in ast.walk(ast.parse((ROOT / path).read_text())) if isinstance(call, ast.Call)
              and _name(call.func) == "Painted"}
    assert makers == {CHOKE}


def test_only_the_gate_approves_a_picture_of_the_screen():
    callers = {path for path in _files() if "seal_screen" in (ROOT / path).read_text(errors="replace")
               for call in ast.walk(ast.parse((ROOT / path).read_text())) if isinstance(call, ast.Call)
               and _name(call.func) == "seal_screen"}
    assert callers == {"backend/core/frame_gate.py"}


def test_the_policy_asks_for_it_of_everyone_who_sends_the_screen():
    callers = [c.name for c in image_egress.policy().callers.values() if c.provenance == image_egress.SCREEN]
    without = {name for name in callers if "painted_first" not in frame_gate.profile_of(name)[1]}
    assert without == {"sight_bench"}                    # its pictures are rendered, never the screen
    assert "painted_first" in frame_gate.profile_of("nobody-has-named-this-one")[1]
    said = policy_file.section("vision_egress")["mask_gate"]["profiles"]
    assert set(said["strict_sent"]) == {"painted_first", *said["strict"]}


@pytest.mark.parametrize("path", READERS)
def test_no_reader_of_what_may_leave_answers_yes_or_no(path):
    tree = ast.parse((ROOT / path).read_text())
    told = [n for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.returns
            and fn.name != "__bool__" for n in ast.walk(fn.returns)]
    told += [n for held in ast.walk(tree) if isinstance(held, ast.AnnAssign) for n in ast.walk(held.annotation)]
    owner = _owners(tree)
    yes_or_no = {owner.get(id(n), "<module>") for n in told if isinstance(n, ast.Name) and n.id == "bool"}
    assert yes_or_no == {fn for file, fn in PLAIN if file == path}
    untold = [fn.name for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
              and fn.returns is None]
    assert untold == [], "a function that does not say what it answers"


def test_the_rules_see_each_shape():
    tree = ast.parse('''
def a(): img.resize((1, 2))
def b(): img.thumbnail((1, 2))
def c(): img.save(buf, format="PNG")
def d(): img.save(buf, "JPEG", quality=90)
def e(): cv2.imencode(".jpg", x)
def f(): settings.save()
def g(): store.save(path)
''')
    assert [fn for _l, fn, _w in _made(tree)] == ["a", "b", "c", "d", "e"]


# -- what is written down -------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def nothing_written(monkeypatch):
    monkeypatch.setattr(painted_pictures, "_painted", type(painted_pictures._painted)())


def _asked(*images, caller="computer_use"):
    return frame_gate.evaluate_frame_egress(caller, frame_gate.FrameFacts(images=images or None))


def test_a_picture_nobody_painted_is_refused():
    painted_pictures.record(b"painted")
    assert _asked(b"painted").allowed
    for asked in ((b"another",), (b"painted", b"another"), ()):
        verdict = _asked(*asked)
        assert not verdict.allowed and verdict.reason is frame_gate.Reason.NOT_PAINTED


def test_the_mark_goes_only_from_a_painted_picture_to_what_was_made_of_it():
    painted_pictures.record(b"painted")
    painted_pictures.carry(b"painted", b"smaller")
    painted_pictures.carry(b"another", b"its own")
    assert painted_pictures.all_painted([b"smaller"]) and not painted_pictures.all_painted([b"its own"])
    assert painted_pictures.all_painted(None) is False and painted_pictures.all_painted([])


def test_the_oldest_is_forgotten_and_what_is_forgotten_is_refused(monkeypatch):
    from backend.core import tainted_fields
    monkeypatch.setattr(tainted_fields, "MAX_CLEARED", 2)
    for one in (b"1", b"2", b"1", b"3"):                 # 1 again: the newer of the two
        painted_pictures.record(one)
    assert [painted_pictures.all_painted([one]) for one in (b"1", b"2", b"3")] == [True, False, True]
