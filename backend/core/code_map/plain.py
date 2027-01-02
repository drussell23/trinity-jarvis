"""The code map's questions answered by searching the files' text, for when there is no map.

``git grep`` knows words, not meaning: a caller is a line that calls that name, never
``sure``; a change reaches the files that name its module, one hop away. Each answer
stops at its limit. What text cannot tell (what a definition calls) is an empty
answer marked ``cut``. Works wherever git does. Python 3.9+, standard library only.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterator, List, Sequence, Tuple

from backend.core.code_map.reader import module_name
from backend.core.code_map.store import Answer

#: The most rows of an answer when the policy names no cap (it has no sound ``oracle:`` section).
MOST = 50
_EDGE = "[^[:alnum:]_]"
_DEFINED = re.compile(r"\s*(?:async\s+)?(def|class)\s+(\w+)")


def _last(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def _quoted(text: str) -> str:
    """*text* as itself in an extended expression."""
    return re.sub(r"([^\w])", r"\\\1", text)


def _lines(root: Path, limit: int, *how: str) -> List[str]:
    """The first lines ``git grep`` finds, at most *limit*; it is ended there, and always waited for."""
    command = ["git", "-C", str(root), "grep", "-I", "--no-color", "--untracked", *how, "--", "*.py"]
    found: List[str] = []
    try:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace") as running:
            assert running.stdout is not None
            for line in running.stdout:
                found.append(line.rstrip("\r\n"))
                if len(found) >= limit:
                    running.kill()
                    break
    except OSError:
        return []
    return found


def _places(lines: Sequence[str]) -> Iterator[Tuple[str, int, str]]:
    for line in lines:
        path, number, text = (line.split("\0", 2) + ["", ""])[:3]
        if number.isdigit():
            yield path, int(number), text


def _definitions(root: Path, limit: int, *how: str) -> Answer:
    rows: List[Dict[str, Any]] = []
    for path, line, text in _places(_lines(root, limit + 1, "-z", "-n", *how)):
        made = _DEFINED.match(text)
        if made is not None:
            rows.append({"name": f"{module_name(path)}.{made[2]}", "path": path, "line": line, "end_line": line,
                         "kind": "class" if made[1] == "class" else "function", "doc": ""})
    return Answer(rows[:limit], len(rows) > limit)


def find_symbols(root: Path, names: Sequence[str], limit: int) -> Answer:
    wanted = "|".join(sorted({_quoted(_last(name)) for name in names}))
    return _definitions(root, limit, "-E", "-e", f"^[[:space:]]*(async[[:space:]]+)?(def|class)[[:space:]]+({wanted}){_EDGE}")


def search(root: Path, words: str, limit: int) -> Answer:
    how = ["-i", "-E", "-e", "^[[:space:]]*(async[[:space:]]+)?(def|class)[[:space:]]"]
    wanted = re.findall(r"[^\W_]+", words)
    for word in wanted:
        how += ["--and", "-e", word]
    return _definitions(root, limit, *how) if wanted else Answer([], False)


def callers_of(root: Path, name: str, limit: int) -> Answer:
    called = f"(^|{_EDGE}){_quoted(_last(name))}[[:space:]]*\\("
    defined = f"(def|class)[[:space:]]+{_quoted(_last(name))}[[:space:]]*\\("
    lines = _lines(root, limit + 1, "-z", "-n", "-E", "-e", called, "--and", "--not", "-e", defined)
    rows = [{"name": module_name(path), "path": path, "line": line, "sure": False} for path, line, _ in _places(lines)]
    return Answer(rows[:limit], len(rows) > limit)


def callees_of(_root: Path, _name: str, _limit: int) -> Answer:
    return Answer([], True)


def impact_radius(root: Path, paths: Sequence[str], _max_hops: int, limit: int) -> Answer:
    how: List[str] = []
    for module in (module_name(path) for path in paths):
        package, _, last = module.rpartition(".")
        how += ["-e", f"(^|{_EDGE}){_quoted(module)}({_EDGE}|$)"]
        if package:
            how += ["-e", f"from[[:space:]]+{_quoted(package)}[[:space:]]+import[[:space:]](.*{_EDGE})?{_quoted(last)}({_EDGE}|$)"]
    found = _lines(root, limit + len(paths), "-l", "-E", *how)
    rows = [{"path": path, "hops": 1} for path in found if path not in set(paths)]
    return Answer(rows[:limit], True)           # what lies further away is not looked for
