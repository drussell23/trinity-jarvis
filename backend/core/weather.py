"""
weather - what the weather is, asked of a weather service; never read off a screen.

JARVIS used to answer "what's the weather" by opening Weather.app, clicking
its sidebar at (125, 65) with the user's pointer until a screenshot showed
"Toronto", and having a vision model read the window -- seven files of it,
beside a cascade of five other providers, two more clients that needed an
API key nobody had set, and a keyboard macro that typed arrow keys into
whatever app was in front. The weather is DATA. It is asked for here, once,
and every part of JARVIS that answers a weather question asks here.

WHAT IS ASKED, OF WHOM
----------------------
* The forecast: Open-Meteo (``JARVIS_WEATHER_API_URL``), which needs no key.
* A place the user named ("in Lisbon", "for Portland, Oregon"): Open-Meteo's
  geocoding (``JARVIS_WEATHER_GEOCODING_URL``). The name is the user's own
  word; there is no list of cities here and no default one.
* "Here": the host's location service (``system_control.location_service``),
  else the place the operator configured (``JARVIS_WEATHER_PLACE``), else
  nothing -- and then the answer is that JARVIS cannot tell where it is and
  asks for a city. It is never guessed from the network address.

WHAT LEAVES THIS MAC
--------------------
A weather service must be told where. It is told coordinates rounded to
``JARVIS_WEATHER_COORD_DECIMALS`` places (2: about a kilometre), or the city
name the user said, and nothing else.

WHAT COMES BACK
---------------
A :class:`Report`: the reading, or a refusal a caller can test --
``place_unknown`` (nowhere to ask about), ``place_not_found``, ``offline``,
``timeout``, ``service_error`` -- with a sentence for a person. A reading is
kept for ``JARVIS_WEATHER_TTL_S``; when the service cannot be reached, the
last reading for that place is given WITH ITS AGE (up to
``JARVIS_WEATHER_STALE_MAX_S``) rather than nothing. Concurrent requests for
one place share one fetch. Every network call is bounded by
``JARVIS_WEATHER_TIMEOUT_S``.

Nothing here opens an app, takes a picture, or touches the pointer.

Configuration:
  JARVIS_WEATHER_API_URL          the forecast endpoint (Open-Meteo's)
  JARVIS_WEATHER_GEOCODING_URL    the place-name endpoint (Open-Meteo's)
  JARVIS_WEATHER_TIMEOUT_S        one network call, at most (5)
  JARVIS_WEATHER_TTL_S            how long a reading is current (600)
  JARVIS_WEATHER_STALE_MAX_S      the oldest reading given when offline (10800)
  JARVIS_WEATHER_PLACE_TTL_S      how long a place name's coordinates are kept (86400)
  JARVIS_WEATHER_LOCATE_S         how long "here" may take to resolve (6)
  JARVIS_WEATHER_COORD_DECIMALS   decimals of the coordinates sent (2)
  JARVIS_WEATHER_UNITS            "metric" or "imperial" (default: the system's)
  JARVIS_WEATHER_PLACE            where "here" is when the Mac cannot say

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"

#: Why there is no reading (``Report.refusal``).
PLACE_UNKNOWN, PLACE_NOT_FOUND = "place_unknown", "place_not_found"
OFFLINE, TIMEOUT, SERVICE_ERROR = "offline", "timeout", "service_error"

#: One network request: ``(url, params) -> the JSON it answered``. Raises
#: :class:`Unreachable` (``refusal`` says which way). A test passes its own.
Fetch = Callable[[str, Mapping[str, Any]], Awaitable[Dict[str, Any]]]
#: Where the host is: ``{"latitude", "longitude", "city"?, "state"?}`` or None.
Locate = Callable[[], Awaitable[Optional[Mapping[str, Any]]]]

#: WMO weather interpretation codes (the forecast's ``weather_code``), as a
#: person says them.
_CONDITIONS: Dict[int, str] = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy with rime",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "light freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "light freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light rain showers", 81: "rain showers", 82: "violent rain showers",
    85: "light snow showers", 86: "snow showers",
    95: "a thunderstorm", 96: "a thunderstorm with hail", 99: "a thunderstorm with heavy hail",
}


class Unreachable(Exception):
    """The weather service did not answer: ``refusal`` is :data:`OFFLINE`,
    :data:`TIMEOUT` or :data:`SERVICE_ERROR`."""

    def __init__(self, refusal: str, detail: str = "") -> None:
        super().__init__(detail or refusal)
        self.refusal = refusal


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def units() -> str:
    """"metric" or "imperial": ``JARVIS_WEATHER_UNITS``, else what the system
    is set to, else metric."""
    said = (os.environ.get("JARVIS_WEATHER_UNITS") or "").strip().lower()
    if said in ("metric", "imperial"):
        return said
    try:
        from Foundation import NSLocale  # type: ignore[import-not-found]

        return "metric" if bool(NSLocale.currentLocale().usesMetricSystem()) else "imperial"
    except Exception:  # noqa: BLE001 -- not macOS, or no Foundation
        return "metric"


# -- what was asked ------------------------------------------------------------

#: Words that mean weather and essentially nothing else. A match on one of
#: these, as a WHOLE WORD, is enough.
_WEATHER_STRONG = re.compile(r"\b(?:weather|forecast|temperature|humidity)\b", re.IGNORECASE)
#: Words that OFTEN mean weather but are ordinary English besides. These
#: never decide on their own -- see :func:`is_weather_query`.
_WEATHER_WEAK = re.compile(r"\b(?:rain|snow|sunny|cloudy|hot|cold|humid|windy|storm|storms)\b", re.IGNORECASE)
#: Interrogative shape. A weak word inside an actual QUESTION is a weather
#: query; the same word inside a statement is just a word.
_WEATHER_QUESTION = re.compile(r"\b(?:what|what's|whats|how|is|are|will|going to|gonna|should)\b", re.IGNORECASE)

#: Words after "in" / "for" that are a time or a unit, not a place.
_NOT_A_PLACE = frozenset(
    "in for at near around a an the this that next coming following today tonight tomorrow now moment minute minutes hour hours day days "
    "week weeks weekend month morning afternoon evening night noon midnight later soon monday tuesday wednesday "
    "thursday friday saturday sunday celsius fahrenheit centigrade metric imperial degrees general my me us here "
    "area location place rest while bit forecast weather long short term outside".split())
_PLACE = re.compile(r"\b(?:in|for|at|near|around)\s+([^\d?!.;:]+)", re.I)


def is_weather_query(text: str) -> bool:
    """Is *text* actually asking about the weather? THE classifier: every
    part of JARVIS that routes a weather question asks this.

    What it replaced, in five places, was a bare substring scan
    (``any(word in text.lower() for word in ['weather', ..., 'rain', 'hot',
    'cold'])``). ``in`` on a string matches anywhere, so short common words
    matched INSIDE other words -- "the brain is thinking", "training the
    model", "hotfix deployed", "scold the agent" -- and one variant took
    anything that said "today" or "outside". Two rules:

    * whole words only;
    * an ambiguous word needs interrogative context: "is it cold outside"
      asks about the weather; "the cold start took 12 seconds" does not.

    NEVER raises."""
    try:
        said = str(text or "")
        if _WEATHER_STRONG.search(said):
            return True
        return bool(_WEATHER_WEAK.search(said) and _WEATHER_QUESTION.search(said))
    except Exception:  # noqa: BLE001
        return False


def place_named(text: str) -> Optional[str]:
    """The place *text* asks about ("the weather in Lisbon tomorrow" ->
    "Lisbon"), or None -- then it means here. Whatever comes back is only a
    candidate: the geocoder says whether such a place exists."""
    for found in _PLACE.finditer(text or ""):
        words: List[str] = []
        for word in found.group(1).replace(",", " , ").split():
            if word != "," and word.lower().strip("'’") in _NOT_A_PLACE:
                if words:
                    break                              # "in Lisbon tomorrow": the place ended
                continue                               # "in the morning in Lisbon": not started
            words.append(word)
        name = re.sub(r"\s+,", ",", " ".join(words)).strip(" ,'\"")
        if name and any(ch.isalpha() for ch in name):
            return name
    return None


def days_asked(text: str) -> int:
    """How many days *text* asks about, today included: 1 for now, 2 when it
    says tomorrow, the number it names ("5-day forecast"), 7 for a week."""
    low = (text or "").lower()
    named = re.search(r"\b(\d{1,2})[\s-]*days?\b", low)
    if named:
        return max(1, min(16, int(named.group(1))))
    if re.search(r"\b(week|weekend|next few days|coming days)\b", low):
        return 7
    return 2 if "tomorrow" in low else 1


# -- what is answered ----------------------------------------------------------

@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float
    region: str = ""
    country: str = ""

    def label(self) -> str:
        return ", ".join(part for part in (self.name, self.region or self.country) if part)


@dataclass(frozen=True)
class Day:
    date: str
    high: Optional[float]
    low: Optional[float]
    condition: str
    precipitation_chance: Optional[int] = None


@dataclass(frozen=True)
class Report:
    """A reading of the weather -- or why there is none (``refusal``)."""
    ok: bool
    place: Optional[Place] = None
    temperature: Optional[float] = None
    feels_like: Optional[float] = None
    humidity: Optional[int] = None
    wind: Optional[float] = None
    condition: str = ""
    days: Tuple[Day, ...] = ()
    units: str = "metric"
    refusal: str = ""
    error: str = ""
    read_at: float = field(default_factory=time.time)
    #: Seconds old when the service could not be reached and this is the
    #: last reading there was; None for a current one.
    stale_s: Optional[float] = None

    def spoken(self, *, days: int = 1) -> str:
        """The reading as a person would say it: now; with *days* 2,
        tomorrow; more, the days ahead. A refusal says itself."""
        if not self.ok or self.place is None:
            return self.error or "I couldn't get the weather."
        deg = "°C" if self.units == "metric" else "°F"
        speed = "km/h" if self.units == "metric" else "mph"
        where = self.place.label()

        def n(value: Optional[float]) -> str:
            return "unknown" if value is None else str(int(round(value)))

        def day(d: Day, called: str) -> str:
            said = f"{called}: {d.condition}, high {n(d.high)}{deg}, low {n(d.low)}{deg}"
            if d.precipitation_chance is not None:
                said += f", {d.precipitation_chance}% chance of precipitation"
            return said
        aged = ""
        if self.stale_s is not None:
            minutes = max(1, int(round(self.stale_s / 60)))
            aged = f"I can't reach the weather service; as of {minutes} minute{'s' if minutes != 1 else ''} ago: "
        if days >= 3 and len(self.days) > 1:
            return aged + f"The forecast for {where}. " + ". ".join(
                day(d, "Today" if i == 0 else _weekday(d.date)) for i, d in enumerate(self.days[:days])) + "."
        if days == 2 and len(self.days) > 1:
            return aged + day(self.days[1], f"Tomorrow in {where}") + "."
        said = f"It's {n(self.temperature)}{deg} and {self.condition} in {where}"
        if self.feels_like is not None and self.temperature is not None \
                and abs(self.feels_like - self.temperature) >= 2:
            said += f", feels like {n(self.feels_like)}{deg}"
        if self.days:
            said += f". High {n(self.days[0].high)}{deg}, low {n(self.days[0].low)}{deg}"
        if self.wind is not None:
            said += f". Wind {n(self.wind)} {speed}"
        return aged + said + "."

    def as_dict(self, *, days: int = 1) -> Dict[str, Any]:
        """The shape JARVIS's command handlers pass on: ``success``,
        ``formatted_response`` (what to say), and the reading as data."""
        out: Dict[str, Any] = {"success": self.ok, "formatted_response": self.spoken(days=days),
                               "source": "open-meteo", "timestamp": self.read_at}
        if not self.ok:
            out.update(error=self.error, refusal=self.refusal, message=self.error)
            return out
        place = self.place
        out.update(location=place.label() if place else "", units=self.units, stale_s=self.stale_s, data={
            "location": place.label() if place else "",
            "current": {"temperature": self.temperature, "feels_like": self.feels_like, "condition": self.condition,
                        "humidity": self.humidity, "wind": self.wind},
            "forecast": [{"date": d.date, "high": d.high, "low": d.low, "condition": d.condition,
                          "precipitation_chance": d.precipitation_chance} for d in self.days]})
        return out


def _weekday(date: str) -> str:
    """"2026-11-22" as the day a person calls it; the date itself when it
    is not one."""
    try:
        import datetime

        return datetime.date.fromisoformat(date).strftime("%A")
    except ValueError:
        return date


def _refused(refusal: str, error: str) -> Report:
    return Report(ok=False, refusal=refusal, error=error)


# -- the network ---------------------------------------------------------------

async def _http_fetch(url: str, params: Mapping[str, Any]) -> Dict[str, Any]:
    """One bounded GET. Raises :class:`Unreachable`."""
    import aiohttp

    budget = _num("JARVIS_WEATHER_TIMEOUT_S", 5.0, 0.1, 60.0)
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=budget)) as session:
            async with session.get(url, params=dict(params)) as response:
                if response.status != 200:
                    raise Unreachable(SERVICE_ERROR, f"the weather service answered {response.status}")
                body = await response.json(content_type=None)
                if not isinstance(body, dict):
                    raise Unreachable(SERVICE_ERROR, "the weather service answered something that is not a reading")
                return body
    except Unreachable:
        raise
    except asyncio.TimeoutError:
        raise Unreachable(TIMEOUT, f"the weather service did not answer in {budget:g}s") from None
    except aiohttp.ClientConnectionError as exc:
        raise Unreachable(OFFLINE, f"the weather service could not be reached ({type(exc).__name__})") from None
    except (aiohttp.ClientError, ValueError) as exc:
        raise Unreachable(SERVICE_ERROR, f"the weather service's answer could not be read ({exc})") from None
    except OSError as exc:
        raise Unreachable(OFFLINE, f"the weather service could not be reached ({exc})") from None


async def _host_location() -> Optional[Mapping[str, Any]]:
    """Where the host says it is (the location service), bounded. None when
    it cannot say. NEVER raises."""
    try:
        from backend.system_control.location_service import MacOSLocationService

        return await asyncio.wait_for(MacOSLocationService().get_current_location(),
                                      timeout=_num("JARVIS_WEATHER_LOCATE_S", 6.0, 0.1, 60.0))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- not macOS, not permitted, not in time
        logger.debug("[Weather] the host's location was not read: %r", exc)
        return None


class Weather:
    """The one weather service (module docstring). *fetch* and *locate* are
    the network and the host's location: a test passes its own."""

    def __init__(self, *, fetch: Optional[Fetch] = None, locate: Optional[Locate] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._fetch: Fetch = fetch or _http_fetch
        self._locate: Locate = locate or _host_location
        self._clock = clock
        self._readings: Dict[Tuple[Any, ...], Tuple[float, Report]] = {}
        self._places: Dict[str, Tuple[float, Optional[Place]]] = {}
        self._flying: Dict[Tuple[Any, ...], "asyncio.Future[Report]"] = {}

    # -- where ---------------------------------------------------------------

    @staticmethod
    def _rounded(value: Any) -> float:
        return round(float(value), int(_num("JARVIS_WEATHER_COORD_DECIMALS", 2, 0, 6)))

    async def place(self, name: str) -> Optional[Place]:
        """The place called *name* ("Lisbon", "Portland, Oregon"), or None
        when the geocoder knows none. Raises :class:`Unreachable`."""
        wanted = " ".join(name.split()).strip(" ,")
        key = wanted.lower()
        kept = self._places.get(key)
        if kept is not None and kept[0] > self._clock():
            return kept[1]
        city, _, rest = wanted.partition(",")
        body = await self._fetch((os.environ.get("JARVIS_WEATHER_GEOCODING_URL") or "").strip() or GEOCODING_URL,
                                 {"name": city.strip(), "count": 10, "format": "json"})
        found = [r for r in body.get("results") or [] if isinstance(r, dict)
                 and r.get("latitude") is not None and r.get("longitude") is not None]
        narrowed = rest.strip().lower()
        if narrowed:
            # "Portland, Oregon": among the Portlands, the one in what the user added.
            matching = [r for r in found if narrowed in " ".join(
                str(r.get(k) or "") for k in ("admin1", "admin2", "country", "country_code")).lower()]
            found = matching or found
        place = None
        if found:
            best = found[0]
            place = Place(name=str(best.get("name") or city.strip()), latitude=self._rounded(best["latitude"]),
                          longitude=self._rounded(best["longitude"]), region=str(best.get("admin1") or ""),
                          country=str(best.get("country") or ""))
        self._places[key] = (self._clock() + _num("JARVIS_WEATHER_PLACE_TTL_S", 86_400.0, 0.0, 31_536_000.0), place)
        return place

    async def here(self) -> Optional[Place]:
        """Where "here" is: the host's location, else the place the operator
        configured -- else None, never a guess. Raises :class:`Unreachable`
        (only when the configured place has to be looked up)."""
        found = await self._locate()
        if found and found.get("latitude") is not None and found.get("longitude") is not None:
            return Place(name=str(found.get("city") or "") or "your location",
                         latitude=self._rounded(found["latitude"]), longitude=self._rounded(found["longitude"]),
                         region=str(found.get("state") or ""), country=str(found.get("country") or ""))
        configured = (os.environ.get("JARVIS_WEATHER_PLACE") or "").strip()
        return await self.place(configured) if configured else None

    # -- the reading ---------------------------------------------------------

    async def report(self, place: Optional[str] = None, *, days: int = 1) -> Report:
        """The weather at *place* (a name the user said), or here: now and
        the *days* ahead. NEVER raises."""
        days = max(1, min(16, int(days)))
        try:
            where = await self.place(place) if place else await self.here()
        except Unreachable as exc:
            return _refused(exc.refusal, f"I can't look up where that is right now: {exc}.")
        if where is None:
            if place:
                return _refused(PLACE_NOT_FOUND, f"I couldn't find a place called {place}.")
            return _refused(PLACE_UNKNOWN, "I can't tell where you are from this Mac. Which city do you want the "
                                           "weather for?")
        system = units()
        key = (where.latitude, where.longitude, system)
        kept = self._readings.get(key)
        if kept is not None and kept[0] > self._clock() and len(kept[1].days) >= days:
            return kept[1]
        flying = self._flying.get(key + (days,))
        if flying is not None:
            return await asyncio.shield(flying)
        future: "asyncio.Future[Report]" = asyncio.get_running_loop().create_future()
        self._flying[key + (days,)] = future
        try:
            report = await self._read(where, days, system, kept)
            future.set_result(report)
            return report
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
                future.exception()                    # consumed: nobody else may be waiting
            raise
        finally:
            self._flying.pop(key + (days,), None)

    async def _read(self, where: Place, days: int, system: str,
                    kept: Optional[Tuple[float, Report]]) -> Report:
        imperial = system == "imperial"
        params = {
            "latitude": where.latitude, "longitude": where.longitude, "timezone": "auto", "forecast_days": days,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "temperature_unit": "fahrenheit" if imperial else "celsius",
            "wind_speed_unit": "mph" if imperial else "kmh",
        }
        try:
            body = await self._fetch((os.environ.get("JARVIS_WEATHER_API_URL") or "").strip() or FORECAST_URL, params)
            report = self._parsed(body, where, system)
        except Unreachable as exc:
            if kept is not None:
                age = time.time() - kept[1].read_at
                if age <= _num("JARVIS_WEATHER_STALE_MAX_S", 10_800.0, 0.0, 604_800.0):
                    return Report(**{**kept[1].__dict__, "stale_s": age})
            said = {OFFLINE: "I can't reach the weather service; this Mac may be offline.",
                    TIMEOUT: "The weather service didn't answer in time."}.get(
                        exc.refusal, "The weather service answered with something I couldn't read.")
            logger.info("[Weather] no reading for %s: %s", where.label(), exc)
            return _refused(exc.refusal, said)
        self._readings[(where.latitude, where.longitude, system)] = (
            self._clock() + _num("JARVIS_WEATHER_TTL_S", 600.0, 0.0, 86_400.0), report)
        return report

    @staticmethod
    def _parsed(body: Mapping[str, Any], where: Place, system: str) -> Report:
        current, daily = body.get("current"), body.get("daily") or {}
        if not isinstance(current, dict) or current.get("temperature_2m") is None:
            raise Unreachable(SERVICE_ERROR, "the weather service's answer has no current reading")

        def said(code: Any) -> str:
            try:
                return _CONDITIONS.get(int(code), "unsettled")
            except (TypeError, ValueError):
                return "unsettled"

        def at(name: str, i: int) -> Any:
            values = daily.get(name) or []
            return values[i] if i < len(values) else None
        ahead = tuple(
            Day(date=str(date), high=at("temperature_2m_max", i), low=at("temperature_2m_min", i),
                condition=said(at("weather_code", i)),
                precipitation_chance=None if at("precipitation_probability_max", i) is None
                else int(at("precipitation_probability_max", i)))
            for i, date in enumerate(daily.get("time") or []))
        humidity = current.get("relative_humidity_2m")
        return Report(ok=True, place=where, temperature=float(current["temperature_2m"]),
                      feels_like=None if current.get("apparent_temperature") is None
                      else float(current["apparent_temperature"]),
                      humidity=None if humidity is None else int(humidity),
                      wind=None if current.get("wind_speed_10m") is None else float(current["wind_speed_10m"]),
                      condition=said(current.get("weather_code")), days=ahead, units=system)

    async def answer(self, text: str) -> Dict[str, Any]:
        """What to say to *text* (a person's own words about the weather),
        in the shape the command handlers pass on. NEVER raises."""
        days = days_asked(text)
        return (await self.report(place_named(text), days=days)).as_dict(days=days)


_SERVICE: Optional[Weather] = None


def get_weather() -> Weather:
    """The process's weather service."""
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = Weather()
    return _SERVICE


async def answer(text: str) -> Dict[str, Any]:
    """:meth:`Weather.answer` of the process's service."""
    return await get_weather().answer(text)


def reset_for_tests() -> None:
    global _SERVICE
    _SERVICE = None


__all__ = ["Day", "OFFLINE", "PLACE_NOT_FOUND", "PLACE_UNKNOWN", "Place", "Report", "SERVICE_ERROR", "TIMEOUT",
           "Unreachable", "Weather", "answer", "days_asked", "get_weather", "is_weather_query", "place_named",
           "units"]
