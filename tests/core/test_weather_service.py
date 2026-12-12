"""The weather is data, asked of a weather service -- never read off a screen.

JARVIS answered "what's the weather" by opening Weather.app and clicking its
sidebar at a fixed point with the user's pointer until a screenshot showed
one hardcoded city. ``backend.core.weather`` asks a keyless forecast service
instead: a place the user named is geocoded, "here" comes from the host's
location or the operator's configured place (never a guess), every call is
bounded, a reading is cached, and an unreachable service is a refusal a
caller can test -- or the last reading, with its age.

Every test passes its own network and its own location: nothing leaves the
machine.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any, Dict, List, Mapping, Optional, Tuple

import pytest

from backend.core import weather as wx

LISBON = {"name": "Lisbon", "latitude": 38.71667, "longitude": -9.13333, "admin1": "Lisbon", "country": "Portugal"}
PORTLANDS = [{"name": "Portland", "latitude": 43.66147, "longitude": -70.25533, "admin1": "Maine",
              "country": "United States"},
             {"name": "Portland", "latitude": 45.52345, "longitude": -122.67621, "admin1": "Oregon",
              "country": "United States"}]


def forecast(temp: float = 18.4, code: int = 2, days: int = 3) -> Dict[str, Any]:
    return {"current": {"temperature_2m": temp, "apparent_temperature": temp - 3, "relative_humidity_2m": 61,
                        "weather_code": code, "wind_speed_10m": 14.2},
            "daily": {"time": [f"2026-11-{21 + i}" for i in range(days)],
                      "weather_code": [code, 61, 0][:days], "temperature_2m_max": [21.0, 17.5, 19.0][:days],
                      "temperature_2m_min": [12.2, 11.0, 9.5][:days],
                      "precipitation_probability_max": [10, 80, None][:days]}}


class Net:
    """The network: what was asked, and what it answers (or raises)."""

    def __init__(self, places: Optional[List[Dict[str, Any]]] = None) -> None:
        self.asked: List[Tuple[str, Dict[str, Any]]] = []
        self.places = [LISBON] if places is None else places
        self.down: Optional[wx.Unreachable] = None
        self.temp = 18.4

    async def fetch(self, url: str, params: Mapping[str, Any]) -> Dict[str, Any]:
        self.asked.append((url, dict(params)))
        await asyncio.sleep(0)                                # a real request yields the loop
        if self.down is not None:
            raise self.down
        if "geocoding" in url:
            return {"results": self.places}
        return forecast(self.temp, days=int(params.get("forecast_days", 1)))

    def forecasts(self) -> List[Dict[str, Any]]:
        return [p for u, p in self.asked if "geocoding" not in u]


def code_of(module: Any) -> str:
    """The module's code, without the account of what it replaced."""
    return inspect.getsource(module).replace(module.__doc__ or "", "")


def service(net: Net, here: Optional[Mapping[str, Any]] = None) -> wx.Weather:
    async def locate() -> Optional[Mapping[str, Any]]:
        return here
    return wx.Weather(fetch=net.fetch, locate=locate)


@pytest.fixture(autouse=True)
def metric(monkeypatch):
    monkeypatch.setenv("JARVIS_WEATHER_UNITS", "metric")
    monkeypatch.delenv("JARVIS_WEATHER_PLACE", raising=False)


# -- what was asked ----------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "what's the weather", "weather in Lisbon tomorrow", "will it rain today", "is it going to snow tonight",
    "how hot is it outside", "what's the humidity", "what's the forecast for the week", "is it cold outside",
])
def test_a_question_about_the_weather_is_one(text):
    assert wx.is_weather_query(text)


@pytest.mark.parametrize("text", [
    "the brain is thinking", "training the model", "I took a shot at it", "hotfix deployed", "scold the agent",
    "a hot take on the design", "cold start latency", "brainstorm some names", "restrain the loop", "",
])
def test_a_word_inside_another_or_a_figure_of_speech_is_not(text):
    assert not wx.is_weather_query(text)


@pytest.mark.parametrize("text,place", [
    ("what's the weather in Lisbon", "Lisbon"),
    ("weather in lisbon tomorrow", "lisbon"),
    ("what's the weather for Portland, Oregon this weekend", "Portland, Oregon"),
    ("is it raining in New York right now?", "New York right"),      # a candidate only: the geocoder decides
    ("what's the weather in the morning in San Francisco", "San Francisco"),
    ("what's the weather", None), ("weather for today", None), ("how hot is it in celsius", None),
    ("what's the weather for the next 5 days", None), ("will it rain tomorrow", None),
])
def test_the_place_is_the_users_own_word_and_a_time_is_not_a_place(text, place):
    assert wx.place_named(text) == place


@pytest.mark.parametrize("text,days", [("what's the weather", 1), ("will it rain tomorrow", 2),
                                        ("5-day forecast", 5), ("the weather this week", 7),
                                        ("forecast for the next 30 days", 16)])
def test_the_days_asked_about(text, days):
    assert wx.days_asked(text) == days


# -- where --------------------------------------------------------------------------------------------

def test_a_named_place_is_geocoded_and_only_rounded_coordinates_are_sent():
    net = Net()
    report = asyncio.run(service(net).report("Lisbon"))
    assert report.ok and report.place.label() == "Lisbon, Lisbon" and report.condition == "partly cloudy"
    (geo_url, geo), (url, sent) = net.asked
    assert geo_url == wx.GEOCODING_URL and geo["name"] == "Lisbon" and url == wx.FORECAST_URL
    assert (sent["latitude"], sent["longitude"]) == (38.72, -9.13)          # about a kilometre, not the doorstep
    assert set(sent) == {"latitude", "longitude", "timezone", "forecast_days", "current", "daily",
                         "temperature_unit", "wind_speed_unit"}              # and nothing else about the user


def test_a_place_with_its_state_picks_that_one_among_its_namesakes():
    net = Net(places=PORTLANDS)
    report = asyncio.run(service(net).report("Portland, Oregon"))
    assert report.place.region == "Oregon" and net.asked[0][1]["name"] == "Portland"
    assert asyncio.run(service(Net(places=PORTLANDS)).report("Portland")).place.region == "Maine"   # the service's first


def test_a_place_nobody_knows_is_said_and_no_forecast_is_asked_for():
    net = Net(places=[])
    report = asyncio.run(service(net).report("Zzyzxville"))
    assert not report.ok and report.refusal == wx.PLACE_NOT_FOUND and "Zzyzxville" in report.error
    assert net.forecasts() == []


def test_here_is_the_hosts_location_else_the_configured_place_else_a_question_never_a_guess(monkeypatch):
    net = Net()
    here = {"latitude": 43.653226, "longitude": -79.383184, "city": "Toronto", "state": "Ontario"}
    report = asyncio.run(service(net, here).report())
    assert report.ok and report.place.label() == "Toronto, Ontario"
    assert (net.asked[0][1]["latitude"], net.asked[0][1]["longitude"]) == (43.65, -79.38)

    net = Net()
    monkeypatch.setenv("JARVIS_WEATHER_PLACE", "Lisbon")                    # the operator's own setting
    assert asyncio.run(service(net).report()).place.name == "Lisbon"

    net = Net()
    monkeypatch.delenv("JARVIS_WEATHER_PLACE")
    unknown = asyncio.run(service(net).report())
    assert not unknown.ok and unknown.refusal == wx.PLACE_UNKNOWN and "Which city" in unknown.error
    assert net.asked == []                                                  # nothing is asked about nowhere
    source = code_of(wx)
    for guess in ("ipapi", "ipinfo", "geocoder.ip", "Toronto"):
        assert guess not in source, guess                                   # no network-address guess, no home city


# -- the reading --------------------------------------------------------------------------------------

def test_a_reading_is_said_as_a_person_would_say_it():
    report = asyncio.run(service(Net()).report("Lisbon", days=3))
    assert report.spoken() == ("It's 18°C and partly cloudy in Lisbon, Lisbon, feels like 15°C. "
                               "High 21°C, low 12°C. Wind 14 km/h.")
    assert report.spoken(days=2) == ("Tomorrow in Lisbon, Lisbon: light rain, high 18°C, low 11°C, "
                                     "80% chance of precipitation.")
    assert report.spoken(days=3) == (
        "The forecast for Lisbon, Lisbon. Today: partly cloudy, high 21\u00b0C, low 12\u00b0C, 10% chance of "
        "precipitation. Sunday: light rain, high 18\u00b0C, low 11\u00b0C, 80% chance of precipitation. "
        "Monday: clear, high 19\u00b0C, low 10\u00b0C.")
    said = report.as_dict()
    assert said["success"] and said["formatted_response"] == report.spoken() and said["location"] == "Lisbon, Lisbon"
    assert said["data"]["current"]["humidity"] == 61 and len(said["data"]["forecast"]) == 3


def test_the_units_are_the_users(monkeypatch):
    monkeypatch.setenv("JARVIS_WEATHER_UNITS", "imperial")
    net = Net()
    report = asyncio.run(service(net).report("Lisbon"))
    sent = net.forecasts()[0]
    assert (sent["temperature_unit"], sent["wind_speed_unit"]) == ("fahrenheit", "mph")
    assert "°F" in report.spoken() and "mph" in report.spoken()
    monkeypatch.setenv("JARVIS_WEATHER_UNITS", "kelvin")                    # not a system: the host's, never a crash
    assert wx.units() in ("metric", "imperial")


def test_a_reading_is_kept_and_concurrent_requests_share_one_fetch(monkeypatch):
    net = Net()
    weather = service(net)

    async def twice_then_at_once() -> None:
        await weather.report("Lisbon")
        await weather.report("lisbon ")                                     # the same place, however it was typed
        assert len(net.forecasts()) == 1 and len(net.asked) == 2            # one geocode, one forecast
        monkeypatch.setenv("JARVIS_WEATHER_TTL_S", "0")
        await asyncio.gather(*(weather.report("Lisbon", days=2) for _ in range(5)))
    asyncio.run(twice_then_at_once())
    assert len(net.forecasts()) == 2                                        # five askers, one more fetch


@pytest.mark.parametrize("refusal,said", [(wx.OFFLINE, "may be offline"), (wx.TIMEOUT, "didn't answer in time"),
                                           (wx.SERVICE_ERROR, "couldn't read")])
def test_an_unreachable_service_is_a_refusal_a_caller_can_test(refusal, said):
    net = Net()
    weather = service(net, {"latitude": 1.0, "longitude": 2.0})
    net.down = wx.Unreachable(refusal, "the wire")
    report = asyncio.run(weather.report())
    assert not report.ok and report.refusal == refusal and said in report.error
    out = report.as_dict()
    assert out["success"] is False and out["refusal"] == refusal and out["formatted_response"] == report.error


def test_offline_the_last_reading_is_given_with_its_age_and_not_past_its_limit(monkeypatch):
    net = Net()
    weather = service(net)
    monkeypatch.setenv("JARVIS_WEATHER_TTL_S", "0")                         # a reading is asked for afresh each time

    async def read_then_lose_the_network() -> Tuple[wx.Report, wx.Report]:
        await weather.report("Lisbon")
        net.down = wx.Unreachable(wx.OFFLINE, "no route")
        stale = await weather.report("Lisbon")
        monkeypatch.setenv("JARVIS_WEATHER_STALE_MAX_S", "0")
        return stale, await weather.report("Lisbon")
    stale, refused = asyncio.run(read_then_lose_the_network())
    assert stale.ok and stale.stale_s is not None and "I can't reach the weather service; as of 1 minute ago" in \
        stale.spoken()
    assert not refused.ok and refused.refusal == wx.OFFLINE


def test_a_reading_the_service_garbled_is_a_refusal_not_a_made_up_temperature():
    net = Net()

    async def garbled(url: str, params: Mapping[str, Any]) -> Dict[str, Any]:
        return {"results": [LISBON]} if "geocoding" in url else {"current": {}}
    report = asyncio.run(wx.Weather(fetch=garbled, locate=service(net)._locate).report("Lisbon"))
    assert not report.ok and report.refusal == wx.SERVICE_ERROR
    assert "20" not in report.spoken() and "68" not in report.spoken()       # the old code answered 20 C / 68 F


def test_an_answer_reads_the_place_and_the_days_out_of_what_was_said():
    net = Net()
    out = asyncio.run(service(net).answer("what's the weather in Lisbon tomorrow?"))
    assert out["success"] and out["formatted_response"].startswith("Tomorrow in Lisbon")
    assert net.forecasts()[0]["forecast_days"] == 2


def test_the_real_fetch_is_bounded_and_says_which_way_it_failed(monkeypatch):
    """No network: the port answers nothing."""
    monkeypatch.setenv("JARVIS_WEATHER_TIMEOUT_S", "0.5")
    with pytest.raises(wx.Unreachable) as failed:
        asyncio.run(wx._http_fetch("http://127.0.0.1:9/forecast", {"latitude": 0}))
    assert failed.value.refusal in (wx.OFFLINE, wx.TIMEOUT)


def test_nothing_here_opens_an_app_takes_a_picture_or_touches_the_pointer():
    source = code_of(wx)
    # Spelled in halves: the guard (test_nothing_takes_the_cursor) reads this file too.
    for gone in ("sub" + "process", "osa" + "script", "screen" + "capture", "click_at", "py" + "autogui",
                 "Weather.app", "open -a"):
        assert gone not in source, gone


# -- every route asks the one service ------------------------------------------------------------------

ROUTES = ("backend/api/unified_command_processor.py", "backend/api/jarvis_voice_api.py",
          "backend/voice/jarvis_agent_voice.py", "backend/voice/jarvis_voice.py",
          "backend/voice/intelligent_command_handler.py", "backend/system_control/claude_command_interpreter.py",
          "backend/engines/automation_engine.py")
#: What answered the weather before: the Weather.app workflow, its clickers,
#: the provider cascade, and two clients of a service that needs a key.
GONE = ("weather_system_config", "weather_bridge", "unified_vision_weather", "weather_app_vision",
        "services.weather_service", "WeatherService(", "OPENWEATHER_API_KEY", "api.openweathermap.org")


@pytest.mark.parametrize("route", ROUTES)
def test_every_route_that_answers_the_weather_asks_the_one_service(route):
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / route).read_text(encoding="utf-8")
    assert "backend.core.weather" in source, route
    for old in GONE:
        assert old not in source, (route, old)
    # No weather question opens an app or types into the one in front.
    assert "'open', '-a', 'Weather'" not in source and 'async_open_app("Weather")' not in source, route


def test_the_controller_has_no_coordinate_click_left_for_anyone_to_call():
    from pathlib import Path

    controller = (Path(__file__).resolve().parents[2] / "backend/system_control/macos_controller.py").read_text()
    for gone in ("def click_at", "def click_and_hold", "click " + "at {"):
        assert gone not in controller, gone


def test_the_location_service_runs_its_tools_off_the_event_loop():
    from backend.system_control import location_service

    get = "".join(inspect.getsource(getattr(location_service.MacOSLocationService, name)) for name in (
        "_get_location_via_shortcuts", "_get_location_via_corelocation", "_get_location_via_apple_script"))
    assert "asyncio.to_thread(" in get and "= subprocess.run(" not in get
