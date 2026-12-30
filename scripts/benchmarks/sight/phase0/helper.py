"""helper -- the small Swift programs the probes hold the screen with: built once, started, asked, gone.

``capture_probe.swift`` holds the screen (``layouts``, ``desktop``, ``memory``); ``memory_probe.swift``
reads text or encodes pictures it drew itself (``memory``). Each is built for the run together with
``probe_common.swift``, into the benchmark's own folder, under a name that carries its sources' hash.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Mapping, Optional, Sequence

from .. import rows, settings
from ..settings import Refused

HERE = Path(__file__).parent
COMMON = HERE / "probe_common.swift"
LAST = "released"                    # the last stage every staged helper says


def flags(asked: Mapping[str, Any]) -> List[str]:
    return [part for name, value in asked.items() for part in (f"--{name}", str(value))]


async def built(source: Path) -> Path:
    """The helper of *source*, compiled for these sources (once: its name carries their hash)."""
    digest = hashlib.sha256(source.read_bytes() + COMMON.read_bytes()).hexdigest()[:12]
    out = rows.folder() / "helper" / f"{source.stem}-{digest}"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        *settings.names("phase0", "layouts", "compiler"), str(source), str(COMMON), "-o", str(out),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _out, said = await asyncio.wait_for(proc.communicate(), settings.number("phase0", "layouts", "build_timeout_s"))
    except asyncio.TimeoutError as exc:
        proc.kill()
        raise Refused(f"the helper {source.stem} did not finish compiling in time") from exc
    if proc.returncode:
        raise Refused(f"the helper {source.stem} did not compile: {said.decode(errors='replace')[-400:]}")
    return out


class Helper:
    """A helper at work. ``async with``: ready inside, gone after."""

    def __init__(self, binary: Path, arguments: Sequence[str], answer_s: Optional[float] = None) -> None:
        self._command = [str(binary), *arguments]
        self._answer_s = answer_s or settings.number("capture", "start_timeout_s")
        self._proc: Any = None
        self.pid = 0
        self.first: Dict[str, Any] = {}                  # what it said once it was ready

    async def _line(self) -> Dict[str, Any]:
        try:
            raw = await asyncio.wait_for(self._proc.stdout.readline(), self._answer_s)
        except asyncio.TimeoutError as exc:
            raise Refused(f"the helper said nothing for {self._answer_s:g} s") from exc
        found = json.loads(raw) if raw else {"refused": "it ended without a word"}
        if "refused" in found:
            raise Refused(f"the helper refused: {found['refused']}")
        return found

    async def _say(self, word: str) -> None:
        self._proc.stdin.write(word.encode() + b"\n")
        await self._proc.stdin.drain()

    async def __aenter__(self) -> "Helper":
        self._proc = await asyncio.create_subprocess_exec(
            *self._command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        self.pid = int(self._proc.pid)
        try:
            self.first = await self._line()
        except BaseException:                            # not entered, so not left either: never left running
            await self.__aexit__(None, None, None)
            raise
        return self

    async def stopped(self) -> Dict[str, Any]:
        await self._say("stop")
        return (await self._line())["done"]

    async def stages(self) -> AsyncIterator[Dict[str, Any]]:
        """Each stage a staged helper reaches. It stays at one until the next is asked for."""
        said = self.first
        yield said
        while said["stage"] != LAST:
            await self._say("go")
            said = await self._line()
            yield said

    async def __aexit__(self, *exc: Any) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), settings.number("capture", "start_timeout_s"))
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()


__all__ = ["COMMON", "HERE", "Helper", "LAST", "built", "flags"]
