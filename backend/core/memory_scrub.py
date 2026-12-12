"""
memory_scrub - the voice memory file scrubbed again under the current rules, deliberately.

The memory store scrubs itself when it is opened under a newer scrubber
(``voice_memory.VoiceMemory._scrub_if_due``: every row in one transaction,
its word index dropped and rebuilt, the file compacted -- checkpoint,
``VACUUM``, checkpoint -- and ``PRAGMA integrity_check``). That happens at
the next start of JARVIS. This is the same scrub run by the operator, with a
look first and a way back:

    python -m backend.core.memory_scrub             # look: what would change (counts and row ids, never text)
    python -m backend.core.memory_scrub --apply     # back up, scrub, compact, check -- then drop the backup
    python -m backend.core.memory_scrub --apply --keep-backup
    python -m backend.core.memory_scrub --path FILE ...

* **The look** copies the file into memory (SQLite's backup, to ``:memory:``:
  no second file is written) and runs the store's own scrub on the copy. It
  prints how many rows of each kind would change and which (ids), and
  NEVER a word of what they hold.
* **The apply** refuses while any other process has the file open (JARVIS
  must be stopped: ``lsof``; when that cannot be asked, it refuses too), or
  while the scrubber's policy cannot be read (every text would be dropped).
  It writes a backup beside the file -- created owner-only (0600) before a
  byte is in it -- then opens the store, which scrubs and compacts it, and
  checks that the file now says it was scrubbed and compacted under these
  rules and that SQLite finds it whole. Only then is the backup removed
  (``--keep-backup`` keeps it: it holds what was said as it was said; remove
  it once you are sure). A failure leaves the backup and says where it is.
* The session logs and turn traces are rewritten by ``log_scrub`` in the
  same run (``--apply``: atomically, each file keeping its own mode).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

# The file is opened only by the store's own module (voice_memory: its look,
# its backup, its check); this is the command around them.
from backend.core.voice_memory import scrub_backup as backup
from backend.core.voice_memory import scrub_preview as preview
from backend.core.voice_memory import scrub_verified as verify

#: How long ``lsof`` may take to say who holds the file.
_LSOF_TIMEOUT_S = 10.0


#: What a scrub that found nothing to do reports (the file was already scrubbed under these rules).
_NOTHING = {"turns": 0, "turns_changed": 0, "turn_ids": [], "activities": 0, "activities_changed": 0,
            "activity_ids": [], "facts": 0, "facts_forgotten": 0, "fact_ids": [], "plans": 0, "plans_dropped": 0,
            "secrets": 0}


def holders(path: Path) -> Optional[List[int]]:
    """The other processes that have *path* (or its log) open, or None when
    that cannot be asked."""
    files = [str(path)] + [str(path) + suffix for suffix in ("-wal", "-shm") if Path(str(path) + suffix).exists()]
    try:
        done = subprocess.run(["lsof", "-t", "--", *files], capture_output=True, text=True,
                              timeout=_LSOF_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode not in (0, 1):                     # 1: nobody has it open
        return None
    pids = {int(p) for p in done.stdout.split() if p.strip().isdigit()}
    pids.discard(os.getpid())
    return sorted(pids)


async def _open_and_close(path: Path) -> Dict[str, Any]:
    """Open the store as JARVIS does -- it scrubs and compacts a file kept
    under older rules -- and close it."""
    from backend.core.voice_memory import VoiceMemory

    store = VoiceMemory(path)
    try:
        await store._run(store._conn)
        return dict(store.last_scrub or _NOTHING)
    finally:
        await store.close()


def apply(path: Path, *, keep_backup: bool = False) -> Dict[str, Any]:
    """Back up, scrub, compact and check *path*. Raises ``RuntimeError`` (with
    why) when it may not be done; a failure after the backup leaves it."""
    from backend.core.redaction.spoken_secrets import check_policy

    check_policy()
    held = holders(path)
    if held is None:
        raise RuntimeError("who has the memory file open cannot be asked (lsof): stop JARVIS and try again")
    if held:
        raise RuntimeError(f"the memory file is open in process(es) {held}: stop JARVIS first")
    saved = backup(path)
    try:
        stats = asyncio.run(_open_and_close(path))
        checked = verify(path)
    except Exception as exc:
        raise RuntimeError(f"the scrub failed ({type(exc).__name__}: {exc}); the backup is kept at {saved}") from exc
    if not checked["ok"]:
        raise RuntimeError(f"the scrubbed file did not check out ({checked}); the backup is kept at {saved}")
    if keep_backup:
        stats["backup"] = str(saved)
    else:
        saved.unlink()
    stats.update(checked)
    return stats


def _say_rows(stats: Dict[str, Any]) -> List[str]:
    return [f"turns      {stats['turns_changed']:5d} of {stats['turns']:6d}  ids {stats['turn_ids']}",
            f"activities {stats['activities_changed']:5d} of {stats['activities']:6d}  ids {stats['activity_ids']}",
            f"facts      {stats['facts_forgotten']:5d} of {stats['facts']:6d}  ids {stats['fact_ids']}",
            f"plans      {stats['plans_dropped']:5d} of {stats['plans']:6d}",
            f"secrets    {stats['secrets']:5d}"]


def main(argv: Optional[Sequence[str]] = None) -> int:
    from backend.core import log_scrub
    from backend.core.voice_memory import memory_path

    parser = argparse.ArgumentParser(prog="memory_scrub",
                                     description="the voice memory file scrubbed again under the current rules")
    parser.add_argument("--apply", action="store_true", help="back up, scrub, compact and check the file")
    parser.add_argument("--keep-backup", action="store_true", help="keep the backup (it holds the old text)")
    parser.add_argument("--path", type=Path, default=None, help="the memory file (default: the store's)")
    args = parser.parse_args(argv)
    path = Path(args.path) if args.path else memory_path()
    if not path.exists():
        print(f"no memory file at {path}")
        return 1
    try:
        stats = apply(path, keep_backup=args.keep_backup) if args.apply else preview(path)
    except Exception as exc:  # noqa: BLE001 -- said; nothing changed, or the backup's place said
        print(f"not done: {exc}")
        return 2
    head = "scrubbed" if args.apply else f"would change (file scrubbed under rules {stats.get('scrubbed_with')}, " \
                                         f"now {stats.get('rules')})"
    print(f"{path}: {head}")
    for line in _say_rows(stats):
        print("  " + line)
    if args.apply:
        print(f"  integrity {stats['integrity']}; scrubbed and compacted under rules {stats['scrubbed_with']}"
              + (f"; backup kept at {stats['backup']}" if stats.get("backup") else "; backup removed"))
    logs = log_scrub.scrub(apply=args.apply)
    changed = sum(r.changed for r in logs)
    print(f"logs: {len(logs)} file(s), {changed} line(s) " + ("rewritten" if args.apply else "would change")
          + "".join(f"; {r.path.name}: {r.error}" for r in logs if r.error))
    return 1 if any(r.error for r in logs) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
