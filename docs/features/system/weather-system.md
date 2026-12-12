# Weather

JARVIS answers a weather question from weather **data**. It does not open
Weather.app, click in it, or read it off a screenshot.

One module does it: `backend/core/weather.py`. Every route that answers a
weather question asks it (`unified_command_processor`, `jarvis_voice_api`,
`jarvis_agent_voice`, `jarvis_voice`, `intelligent_command_handler`,
`claude_command_interpreter`, `automation_engine`).

## What is asked, of whom

| Question | Source |
|---|---|
| The forecast | Open-Meteo (`JARVIS_WEATHER_API_URL`); no API key |
| A place the user named ("in Lisbon", "for Portland, Oregon") | Open-Meteo geocoding (`JARVIS_WEATHER_GEOCODING_URL`) |
| "Here" | the host's location service, else `JARVIS_WEATHER_PLACE`, else JARVIS says it cannot tell and asks for a city |

There is no list of cities and no default one. "Here" is never guessed from
the network address.

## What leaves the Mac

Coordinates rounded to `JARVIS_WEATHER_COORD_DECIMALS` places (2: about a
kilometre), or the city name the user said. Nothing else.

## What comes back

A `Report`: the reading, or a refusal a caller can test.

| `refusal` | Meaning |
|---|---|
| `place_unknown` | there is nowhere to ask about: no place named, and "here" cannot be told |
| `place_not_found` | the geocoder knows no such place |
| `offline` | the service could not be reached |
| `timeout` | it did not answer within `JARVIS_WEATHER_TIMEOUT_S` |
| `service_error` | it answered something that is not a reading |

A reading is kept for `JARVIS_WEATHER_TTL_S`. When the service cannot be
reached, the last reading for that place is given with its age (up to
`JARVIS_WEATHER_STALE_MAX_S`). Concurrent requests for one place share one
fetch.

## Is it a weather question?

`backend.core.weather.is_weather_query` is the one classifier: whole words
only ("training the model" is not about rain), and an ambiguous word ("hot",
"cold", "storm") needs a question around it.

## Configuration

| Variable | Default | What |
|---|---|---|
| `JARVIS_WEATHER_API_URL` | Open-Meteo forecast | The forecast endpoint |
| `JARVIS_WEATHER_GEOCODING_URL` | Open-Meteo geocoding | The place-name endpoint |
| `JARVIS_WEATHER_TIMEOUT_S` | `5` | One network call, at most |
| `JARVIS_WEATHER_TTL_S` | `600` | How long a reading is current |
| `JARVIS_WEATHER_STALE_MAX_S` | `10800` | The oldest reading given when offline |
| `JARVIS_WEATHER_PLACE_TTL_S` | `86400` | How long a place name's coordinates are kept |
| `JARVIS_WEATHER_LOCATE_S` | `6` | How long "here" may take to resolve |
| `JARVIS_WEATHER_COORD_DECIMALS` | `2` | Decimals of the coordinates sent |
| `JARVIS_WEATHER_UNITS` | the system's | `metric` or `imperial` |
| `JARVIS_WEATHER_PLACE` | (unset) | Where "here" is when the Mac cannot say |

## Opening Weather.app

Only when the user asks to open the app, through the ordinary "open an app"
route. No weather question opens it.
