"""Read-only spatial questions for the JARVIS assistant.

    question -> router -> SpatialAwarenessAdapter -> SpatialProvider
                                                                     |
                                                 GodsEyeViewProvider (the only
                                                 file naming God's Eye View tools)
                                                                     |
                                                 ReadOnlyMCPView -> the shared sterile
                                                                    MCP client (core/mcp_service)

This module has no route to O+V: it imports nothing from the pipeline and has no
way to submit a goal. tests/governance/test_spatial_routing.py enforces that. Answers are public data, labelled as
unverified, and they are spoken to a person. They authorize nothing.
"""
from __future__ import annotations

import asyncio
import enum
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Protocol, Tuple

logger = logging.getLogger("JARVIS.Spatial")

#: One id for every conversational read. Reads must not fill the taint record
#: one entry at a time: it is bounded, and evicting an O+V op's entry would lift
#: that op's human requirement. This id is never an O+V op's id.
CONVERSATION_OP_ID = "conversation:spatial"

#: About 11 km. Feeds behind the provider receive this position, so the user's
#: exact location never leaves the machine.
LOCATION_DECIMALS = 1


class SpatialKind(str, enum.Enum):
    HAZARDS = "hazards"
    AIR_TRAFFIC = "air_traffic"
    SEA_TRAFFIC = "sea_traffic"
    SATELLITES = "satellites"
    OVERVIEW = "overview"


class AnswerStatus(str, enum.Enum):
    OK = "ok"
    NEEDS_LOCATION = "needs_location"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Where:
    """A place by name, or a position. Self-relative questions become a position."""

    place: str = ""
    lat: Optional[float] = None
    lon: Optional[float] = None
    relative_to_user: bool = False
    #: "What flights are over this area?" The answer is on the screen, which
    #: nothing reads yet, so this asks. See docs/architecture/SPATIAL_AWARENESS.md.
    relative_to_screen: bool = False


@dataclass(frozen=True)
class SpatialQuery:
    kind: SpatialKind
    where: Where
    radius_km: float = 50.0
    limit: int = 10


@dataclass(frozen=True)
class KindDeclaration:
    """What one kind of question READS, in the capability's own words, and
    how far around a place it looks by default."""

    reads: str
    radius_km: float


#: What this capability declares it can read -- its contract, the way an
#: action declares its summary. The router decides from these words (and the
#: other capabilities' own), never from example sentences of what a user
#: might say (``core.spatial.router``, ``core.adaptive_exemplars``).
DECLARED: Dict[SpatialKind, KindDeclaration] = {
    SpatialKind.AIR_TRAFFIC: KindDeclaration(
        "Read live air traffic: which aircraft are in the air over or near a place right now.", 50.0),
    SpatialKind.SEA_TRAFFIC: KindDeclaration(
        "Read live sea traffic: which ships and vessels are in the water near a place right now.", 50.0),
    SpatialKind.SATELLITES: KindDeclaration(
        "Read which satellites or the space station are passing over a place right now.", 50.0),
    SpatialKind.HAZARDS: KindDeclaration(
        "Read current natural hazards near a place: earthquakes, wildfires, storms.", 500.0),
    SpatialKind.OVERVIEW: KindDeclaration(
        "Read a live overview of what is happening in an area right now.", 100.0),
}


@dataclass(frozen=True)
class SpatialItem:
    label: str
    lat: Optional[float] = None
    lon: Optional[float] = None
    when: str = ""


@dataclass(frozen=True)
class SpatialAnswer:
    """Never carries a provider's tool names or schema."""

    status: AnswerStatus
    kind: SpatialKind
    summary: str = ""
    items: Tuple[SpatialItem, ...] = ()
    freshness: str = "unknown"
    source: str = ""
    verified: bool = False  # always False for public feeds

    def spoken(self) -> str:
        if self.status is AnswerStatus.NEEDS_LOCATION:
            return "I don't have your location right now. Which place should I check?"
        if self.status is AnswerStatus.UNSUPPORTED:
            return "My current data source can't answer that."
        if self.status is AnswerStatus.UNAVAILABLE:
            return "I can't reach my map data right now, so I don't know."
        caveat = {
            "claimed_fresh": "From public reports, which I can't verify.",
            "stale": "This public data looks out of date, so don't rely on it.",
        }.get(self.freshness, "From public reports of unknown age, which I can't verify.")
        return f"{self.summary} {caveat}".strip()


class SpatialProvider(Protocol):
    name: str

    async def supports(self, kind: SpatialKind) -> bool: ...
    async def query(self, query: SpatialQuery, *, timeout_s: float) -> SpatialAnswer: ...


# ---------------------------------------------------------------------------
# Shared client, read-only view
# ---------------------------------------------------------------------------


class ReadOnlyMCPView:
    """What conversation may see of the shared client: one named server's tools.

    The shared client also holds servers conversation must never touch, such as
    a GitHub server that can write or the flight planner. They are simply absent.
    """

    def __init__(self, client: Any, server: str) -> None:
        self._client, self._server = client, server

    async def tools(self) -> Dict[str, Mapping[str, Any]]:
        found = await self._client.discover_tools()
        return {t["original_name"]: t for t in found
                if t.get("server") == self._server and t.get("untrusted") is True}

    async def call(self, tool: str, arguments: Mapping[str, Any], *, timeout_s: float) -> Optional[Mapping[str, Any]]:
        return await self._client.call_tool(
            f"mcp_{self._server}_{tool}", dict(arguments), timeout=timeout_s, op_id=CONVERSATION_OP_ID)


# ---------------------------------------------------------------------------
# God's Eye View. Replacing the provider means replacing this class only.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Call:
    tool: str
    where_param: str
    extra: Mapping[str, Any] = field(default_factory=dict)
    takes_radius: bool = True
    takes_limit: bool = True


_TRANSLATION: Mapping[SpatialKind, Tuple[_Call, ...]] = {
    SpatialKind.HAZARDS: (
        _Call("get_earthquakes", "area"),
        _Call("get_active_fires", "area"),
        _Call("get_cyclones", "area", takes_limit=False),
    ),
    SpatialKind.AIR_TRAFFIC: (_Call("aircraft_in_area", "area", {"airborne_only": True}),),
    SpatialKind.SEA_TRAFFIC: (_Call("vessels_in_area", "area"),),
    SpatialKind.SATELLITES: (_Call("satellites_overhead", "location", {"group": "visual"}, takes_radius=False),),
    SpatialKind.OVERVIEW: (_Call("situation_brief", "area", takes_limit=False),),
}
_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')
_LABEL_KEYS = ("callsign", "name", "title", "place", "flight", "registration", "id")
_RANK = {"stale": 3, "invalid_future_timestamp": 3, "unknown": 2, "claimed_fresh": 1}


class GodsEyeViewProvider:
    name = "gods_eye_view"

    def __init__(self, view: ReadOnlyMCPView) -> None:
        self._view = view

    def _usable(self, kind: SpatialKind, tools: Mapping[str, Mapping[str, Any]]) -> List[_Call]:
        """The calls that still fit what the server offers now. A renamed tool or
        a changed parameter drops out here, and never becomes a malformed call."""
        usable = []
        for call in _TRANSLATION.get(kind, ()):
            props = (tools.get(call.tool, {}).get("input_schema") or {}).get("properties", {})
            if call.where_param in props and set(call.extra) <= set(props):
                usable.append(call)
        return usable

    async def supports(self, kind: SpatialKind) -> bool:
        return bool(self._usable(kind, await self._view.tools()))

    @staticmethod
    def _arguments(call: _Call, query: SpatialQuery) -> Dict[str, Any]:
        where = query.where
        place: Dict[str, Any] = ({"place": where.place} if where.place
                                 else {"lat": where.lat, "lon": where.lon})
        if call.takes_radius:
            place["radius_km"] = query.radius_km
        args: Dict[str, Any] = {call.where_param: place, **call.extra}
        if call.takes_limit:
            args["limit"] = query.limit
        return args

    @staticmethod
    def _parse(text: str) -> Tuple[Dict[str, str], str, List[Mapping[str, Any]]]:
        """Envelope attributes, the summary line, and rows. Anything else is dropped."""
        lines = text.split("\n")
        attrs = dict(_ATTR_RE.findall(lines[0])) if lines else {}
        body = text.split("\n---\n", 1)[1].rsplit("\n", 1)[0] if "\n---\n" in text else ""
        summary, rows = "", []
        for line in body.split("\n"):
            try:
                data = json.loads(line)
            except ValueError:
                summary = summary or line.strip()
                continue
            found = data.get("rows") if isinstance(data, Mapping) else None
            if isinstance(found, list):
                rows = [r for r in found if isinstance(r, Mapping)]
        return attrs, summary, rows

    @staticmethod
    def _item(row: Mapping[str, Any]) -> SpatialItem:
        label = next((str(row[k]) for k in _LABEL_KEYS if row.get(k)), "")
        lat, lon = row.get("lat"), row.get("lon")
        return SpatialItem(
            label=label[:80],
            lat=lat if isinstance(lat, (int, float)) else None,
            lon=lon if isinstance(lon, (int, float)) else None,
            when=str(row.get("time") or "")[:40],
        )

    async def query(self, query: SpatialQuery, *, timeout_s: float) -> SpatialAnswer:
        calls = self._usable(query.kind, await self._view.tools())
        if not calls:
            return SpatialAnswer(AnswerStatus.UNSUPPORTED, query.kind, source=self.name)
        results = await asyncio.gather(
            *(self._view.call(c.tool, self._arguments(c, query), timeout_s=timeout_s) for c in calls),
            return_exceptions=True)
        summaries: List[str] = []
        items: List[SpatialItem] = []
        worst = ""
        for result in results:
            if not isinstance(result, Mapping) or result.get("isError") or not result.get("content"):
                continue
            attrs, summary, rows = self._parse(str(result["content"][0].get("text", "")))
            if attrs.get("status") != "ok":
                continue
            if summary:
                summaries.append(summary.rstrip("."))
            items.extend(self._item(r) for r in rows)
            freshness = attrs.get("freshness", "unknown")
            if _RANK.get(freshness, 2) > _RANK.get(worst, 0):
                worst = freshness
        if not worst:
            return SpatialAnswer(AnswerStatus.UNAVAILABLE, query.kind, source=self.name)
        # Everything spoken is sanitized public text, and it is bounded.
        text = ". ".join(summaries)[:400] + "." if summaries else "Nothing was reported."
        return SpatialAnswer(AnswerStatus.OK, query.kind, summary=text, items=tuple(items[:query.limit]),
                             freshness=worst, source=self.name)


# ---------------------------------------------------------------------------
# The adapter JARVIS calls
# ---------------------------------------------------------------------------

LocationSource = Callable[[], Awaitable[Optional[Tuple[float, float]]]]


class SpatialAwarenessAdapter:
    """NEVER raises. Knows kinds and places, and no provider's tools."""

    def __init__(self, provider: SpatialProvider, location: LocationSource,
                 *, timeout_s: float = 8.0, cache_ttl_s: float = 30.0) -> None:
        self._provider, self._location = provider, location
        self._timeout_s, self._ttl = timeout_s, cache_ttl_s
        self._cache: Dict[SpatialQuery, Tuple[float, SpatialAnswer]] = {}

    async def _resolve(self, query: SpatialQuery) -> Optional[SpatialQuery]:
        if query.where.relative_to_screen:
            return None
        if not query.where.relative_to_user:
            return query
        try:
            position = await self._location()
        except Exception as exc:  # noqa: BLE001
            logger.debug("location failed: %r", exc)
            position = None
        if position is None:
            return None  # Never guess where the user is.
        lat, lon = round(position[0], LOCATION_DECIMALS), round(position[1], LOCATION_DECIMALS)
        return SpatialQuery(query.kind, Where(lat=lat, lon=lon), query.radius_km, query.limit)

    async def ask(self, query: SpatialQuery) -> SpatialAnswer:
        try:
            resolved = await self._resolve(query)
            if resolved is None:
                return SpatialAnswer(AnswerStatus.NEEDS_LOCATION, query.kind)
            hit = self._cache.get(resolved)
            if hit and time.monotonic() - hit[0] < self._ttl:
                return hit[1]
            answer = await asyncio.wait_for(
                self._provider.query(resolved, timeout_s=self._timeout_s), self._timeout_s + 1)
            if answer.status is AnswerStatus.OK:
                self._cache[resolved] = (time.monotonic(), answer)
            return answer
        except Exception as exc:  # noqa: BLE001 — "I don't know" is a valid answer
            logger.warning("spatial query failed: %r", exc)
            return SpatialAnswer(AnswerStatus.UNAVAILABLE, query.kind, source=getattr(self._provider, "name", ""))


# ---------------------------------------------------------------------------
# The one instance a process uses
# ---------------------------------------------------------------------------


async def _user_location() -> Optional[Tuple[float, float]]:
    """The host's location service, or None. Only exists on macOS today."""
    from backend.system_control.location_service import MacOSLocationService

    found = await MacOSLocationService().get_current_location()
    if not found or found.get("latitude") is None or found.get("longitude") is None:
        return None
    return float(found["latitude"]), float(found["longitude"])


class _LazyProvider:
    """Connects to the shared client on first use, so a machine with no data
    source pays nothing at startup and answers "I can't" instead of failing."""

    name = GodsEyeViewProvider.name

    async def _inner(self) -> GodsEyeViewProvider:
        from backend.core.mcp_service import shared_mcp_service

        client = await shared_mcp_service().acquire("spatial")
        return GodsEyeViewProvider(ReadOnlyMCPView(client, self.name))

    async def supports(self, kind: SpatialKind) -> bool:
        return await (await self._inner()).supports(kind)

    async def query(self, query: SpatialQuery, *, timeout_s: float) -> SpatialAnswer:
        return await (await self._inner()).query(query, timeout_s=timeout_s)


_adapter: Optional[SpatialAwarenessAdapter] = None


def get_spatial_adapter() -> SpatialAwarenessAdapter:
    global _adapter
    if _adapter is None:
        _adapter = SpatialAwarenessAdapter(_LazyProvider(), _user_location)
    return _adapter
