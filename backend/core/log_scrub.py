"""
log_scrub - the logs and traces already on disk, through the one redactor.

The session log and the turn traces are scrubbed as they are written
(``session_log._LogWriter``, ``turn_trace.scrubbed``). The files written
BEFORE that hold what was said as it was said. This reads each of them with
the same two functions and, when asked to (``--apply``), rewrites the ones
that change -- so what the writers would not keep now is not kept from then.

    python -m backend.core.log_scrub                 # say what would change (counts, never text)
    python -m backend.core.log_scrub --apply         # rewrite the files that change
    python -m backend.core.log_scrub --apply FILE... # these files instead of the log folder's

A rewrite goes through a file beside the original that holds only the
SCRUBBED text, then replaces it in one step: at no point is there a second
copy of the unscrubbed file. (What the old file's blocks held is the
filesystem's to reuse; nothing here can zero them.) A file nothing changes
in is not touched.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Sequence


@dataclass
class Scrubbed:
    """What scrubbing one file came to. Counts, never text."""

    path: Path
    lines: int = 0
    changed: int = 0
    rewritten: bool = False
    error: str = ""
    kinds: Counter = field(default_factory=Counter)


#: A session log's name: ``<name>-<YYYYMMDD>-<HHMMSS>.log`` (``session_log.new_session_log``).
_SESSION_LOG = re.compile(r"^.+-\d{8}-\d{6}\.log$")


def targets() -> List[Path]:
    """The files that hold what was said: this machine's session logs and
    turn traces (``host_platform.log_dir``), oldest first. Only those: the
    folder also holds build logs and loop measurements, which no one's words
    are in and which are not written through the scrubber either (a
    look-only run over all of it, 2026-11-22, would have changed 172 lines
    of compiler output)."""
    from backend.core.host_platform import log_dir

    folder = log_dir()
    if not folder.is_dir():
        return []
    found = [p for p in folder.iterdir() if p.is_file() and (
        _SESSION_LOG.match(p.name) or p.name.startswith("turn-traces.jsonl"))]
    return sorted(found, key=lambda p: p.stat().st_mtime)


def _scrubbed(line: str, as_records: bool) -> str:
    """One line as it would be kept now: a trace record through
    ``turn_trace.scrubbed``, anything else through ``session_log.scrubbed_line``."""
    from backend.core.session_log import scrubbed_line

    if as_records and line.strip():
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        if isinstance(record, dict):
            from backend.core.turn_trace import scrubbed
            return json.dumps(scrubbed(record), ensure_ascii=False) + ("\n" if line.endswith("\n") else "")
    return scrubbed_line(line)


def scrub_file(path: Path, *, apply: bool = False) -> Scrubbed:
    """Read *path* line by line as it would be kept now; with *apply*,
    rewrite it when anything changes. NEVER raises: what went wrong is in
    the result."""
    from backend.core.session_log import _ANSI, WITHHELD

    result = Scrubbed(Path(path))
    as_records = ".jsonl" in result.path.name
    beside = result.path.with_name(result.path.name + ".scrubbing")
    out = None
    try:
        if apply:
            out = open(beside, "w", encoding="utf-8")  # noqa: SIM115 -- holds only scrubbed text
            os.chmod(beside, result.path.stat().st_mode & 0o777)
        with open(result.path, encoding="utf-8", errors="replace", newline="") as src:
            for line in src:
                result.lines += 1
                clean = _scrubbed(line, as_records)
                # Changed means a SECRET went: a record re-encoded the same is
                # the record, and a line that only lost its terminal escapes
                # (an old log a launcher redirected) says what it said.
                if _differs(line, clean) if as_records else clean != _ANSI.sub("", line):
                    result.changed += 1
                    result.kinds["withheld" if WITHHELD in clean else "redacted"] += 1
                else:
                    clean = line
                if out is not None:
                    out.write(clean)
        if out is not None:
            out.flush()
            os.fsync(out.fileno())
            out.close()
            out = None
            if result.changed:
                os.replace(beside, result.path)
                result.rewritten = True
            else:
                os.unlink(beside)
    except Exception as exc:  # noqa: BLE001
        result.error = f"{type(exc).__name__}: {exc}"
    finally:
        if out is not None:
            out.close()
        try:
            if beside.exists():
                os.unlink(beside)                        # never left behind, whatever happened
        except OSError:
            pass
    return result


def _differs(line: str, clean: str) -> bool:
    """Do two encodings of a record say different things?"""
    try:
        return json.loads(line) != json.loads(clean)
    except ValueError:
        return line != clean


def scrub(paths: Optional[Iterable[Path]] = None, *, apply: bool = False) -> List[Scrubbed]:
    """Every file through :func:`scrub_file`. RAISES when the scrubber cannot
    read its policy (``spoken_secrets.check_policy``): it would drop every
    line it read, and a rewrite would empty every log -- nothing is read."""
    from backend.core.redaction.spoken_secrets import check_policy

    check_policy()
    return [scrub_file(Path(p), apply=apply) for p in (targets() if paths is None else paths)]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="log_scrub", description=__doc__.split("\n\n")[0].strip())
    parser.add_argument("--apply", action="store_true", help="rewrite the files that change")
    parser.add_argument("files", nargs="*", type=Path, help="files to read (default: the log folder's)")
    args = parser.parse_args(argv)
    try:
        results = scrub(args.files or None, apply=args.apply)
    except Exception as exc:  # noqa: BLE001 -- said, and nothing touched
        print(f"nothing read: the scrubber's policy cannot be read ({type(exc).__name__}: {exc})")
        return 2
    failed = 0
    for r in results:
        state = r.error or ("rewritten" if r.rewritten else ("would change" if r.changed else "unchanged"))
        failed += bool(r.error)
        print(f"{r.changed:5d} of {r.lines:7d} line(s)  {state:12s} {r.path}")
    total = sum(r.changed for r in results)
    print(f"{len(results)} file(s), {total} line(s) " + ("changed" if args.apply else "would change")
          + ("" if args.apply or not total else "; run again with --apply to rewrite them"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
