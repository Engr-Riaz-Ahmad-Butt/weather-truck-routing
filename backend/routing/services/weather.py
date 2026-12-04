"""Hourly forecasts from Open-Meteo (no API key required).

Why this module batches so aggressively
---------------------------------------
A 1,000-mile trip sampled every 10 miles is ~100 checkpoints, and three route
options means up to 300 forecast lookups for a single plan. Done one at a time
that is 300 round trips and a minute of latency. Open-Meteo accepts many
coordinates in a single request, so the whole plan resolves in two or three
calls -- measured at ~1.5s for 101 locations.

Units are requested directly in the units the risk rules are written in (mph,
inches) so no conversion maths sits between the provider and the thresholds.
`rain` and `snowfall` are requested as separate fields rather than using the
combined `precipitation` field: precipitation includes the liquid equivalent of
melted snow, so using it would count a snowstorm against the rain thresholds as
well as the snow ones and double-penalise the route.
"""

from __future__ import annotations

import logging
import math
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.core.cache import cache

from routing.exceptions import UpstreamUnavailable, WeatherError
from routing.services.geometry import Coord
from routing.services.http_client import cache_key, request_json

logger = logging.getLogger(__name__)

#: Open-Meteo's quota is weighted by locations x variables x days, not by
#: request count, so every variable asked for is paid for at every checkpoint.
#: This list is therefore exactly what the app uses and nothing more.
#:
#: `precipitation` is deliberately absent: it bundles the liquid-water
#: equivalent of melted snow, so scoring it would double-count a snowstorm
#: against both the rain and the snow thresholds. `weather_code` was dropped
#: because nothing renders an icon from it.
HOURLY_VARIABLES = (
    "wind_speed_10m",   # the wind thresholds
    "wind_gusts_10m",   # gusts decide a high-sided trailer long before the mean does
    "rain",             # the rain thresholds
    "snowfall",         # the snow thresholds
    "temperature_2m",   # distinguishes rain from freezing rain for the driver
)

#: Forecast points are snapped to this grid before fetching, in degrees.
#: Open-Meteo's models run at roughly 11 km, so at ~5.5 km this throws away no
#: real information while collapsing the overlapping miles that three route
#: options share -- and the heatmap corridor that sits on top of them -- into
#: single lookups. That matters directly: the quota is charged per location,
#: so halving the point count halves the cost of a plan.
DEDUPE_GRID_DEGREES = 0.05

#: Open-Meteo serves at most 16 days of forecast.
MAX_FORECAST_DAYS = 16


@dataclass(frozen=True)
class WeatherSample:
    """Conditions at one place at one hour."""

    valid_at: datetime
    wind_mph: float
    gust_mph: float
    rain_in_per_hr: float
    snow_in_per_hr: float
    temperature_f: float
    weather_code: int
    #: True when the requested time fell outside the forecast and the nearest
    #: available hour was used instead. Surfaced to the UI rather than hidden.
    clamped: bool = False

    def to_dict(self) -> dict:
        return {
            "valid_at": self.valid_at.isoformat(),
            "wind_mph": round(self.wind_mph, 1),
            "gust_mph": round(self.gust_mph, 1),
            "rain_in_per_hr": round(self.rain_in_per_hr, 3),
            "snow_in_per_hr": round(self.snow_in_per_hr, 3),
            "temperature_f": round(self.temperature_f, 1),
            "weather_code": self.weather_code,
            "clamped": self.clamped,
        }


@dataclass
class HourlyForecast:
    """A full hourly time series for one coordinate."""

    coord: Coord
    times: list[datetime]
    wind_mph: list[float]
    gust_mph: list[float]
    rain_in: list[float]
    snow_in: list[float]
    temperature_f: list[float]
    weather_code: list[int]

    def sample_at(self, when: datetime) -> WeatherSample:
        """Conditions at the hour containing `when`.

        Times are a contiguous hourly series, so the index is found
        arithmetically rather than by scanning.
        """
        if not self.times:
            raise WeatherError("The forecast contained no hours.")
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)

        offset_hours = (when - self.times[0]).total_seconds() / 3600.0
        index = int(math.floor(offset_hours + 0.5))
        clamped = index < 0 or index >= len(self.times)
        index = max(0, min(len(self.times) - 1, index))

        return WeatherSample(
            valid_at=self.times[index],
            wind_mph=_value(self.wind_mph, index),
            gust_mph=_value(self.gust_mph, index),
            rain_in_per_hr=_value(self.rain_in, index),
            snow_in_per_hr=_value(self.snow_in, index),
            temperature_f=_value(self.temperature_f, index),
            weather_code=int(_value(self.weather_code, index)),
            clamped=clamped,
        )

    def series_from(self, start: datetime, hours: int) -> list[WeatherSample]:
        """`hours` consecutive hourly samples beginning at `start`.

        Used by the heatmap, which needs every frame of the 0-48 hour window up
        front so the slider can scrub without refetching.
        """
        return [self.sample_at(start + timedelta(hours=h)) for h in range(hours)]


def _value(series: list, index: int) -> float:
    """Read a series defensively: Open-Meteo sends null for missing hours."""
    try:
        raw = series[index]
    except (IndexError, TypeError):
        return 0.0
    if raw is None:
        return 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if math.isnan(value) else value


class ForecastGrid:
    """Forecasts for a set of coordinates, queryable by position.

    Lookups snap to the deduplicated grid the forecasts were fetched on, so a
    caller can ask for any coordinate it originally supplied.
    """

    def __init__(self, forecasts: dict[tuple[float, float], HourlyForecast]):
        self._forecasts = forecasts
        self._keys = sorted(forecasts.keys())

    def __len__(self) -> int:
        return len(self._forecasts)

    def for_coord(self, coord: Coord) -> HourlyForecast:
        key = _dedupe_key(coord)
        forecast = self._forecasts.get(key)
        if forecast is not None:
            return forecast
        if not self._keys:
            raise WeatherError("No forecast data is available for this trip.")
        # Defensive fallback: snap to the nearest fetched grid cell.
        nearest = min(
            self._keys,
            key=lambda k: (k[0] - key[0]) ** 2 + (k[1] - key[1]) ** 2,
        )
        logger.debug("Forecast miss for %s; snapped to %s", key, nearest)
        return self._forecasts[nearest]

    def coords(self) -> list[tuple[float, float]]:
        return list(self._keys)


def _dedupe_key(coord: Coord) -> tuple[float, float]:
    """Snap a coordinate to the shared forecast grid."""
    grid = DEDUPE_GRID_DEGREES
    return (
        round(round(float(coord[0]) / grid) * grid, 4),
        round(round(float(coord[1]) / grid) * grid, 4),
    )


def forecast_days_needed(start: datetime, end: datetime) -> int:
    """How many forecast days to request to cover a window.

    Open-Meteo counts days from 00:00 today in the requested timezone, so the
    span is measured from the start of the current UTC day, not from `start`.
    """
    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    horizon = max(end, start, now)
    days = math.ceil((horizon - day_start).total_seconds() / 86400.0) + 1
    return max(2, min(MAX_FORECAST_DAYS, days))


def fetch_forecasts(coords: list[Coord], *, start: datetime, end: datetime) -> ForecastGrid:
    """Fetch hourly forecasts for every coordinate, in as few calls as possible."""
    if not coords:
        raise WeatherError("No locations were supplied for the forecast.")

    unique: list[tuple[float, float]] = []
    seen: set[tuple[float, float]] = set()
    for coord in coords:
        key = _dedupe_key(coord)
        if key not in seen:
            seen.add(key)
            unique.append(key)

    days = forecast_days_needed(start, end)
    logger.info(
        "Fetching %d-day forecast for %d unique points (from %d requested).",
        days, len(unique), len(coords),
    )

    forecasts: dict[tuple[float, float], HourlyForecast] = {}
    batch_size = max(1, settings.WEATHER_BATCH_SIZE)
    for offset in range(0, len(unique), batch_size):
        batch = unique[offset : offset + batch_size]
        try:
            forecasts.update(_fetch_batch(batch, days=days))
        except UpstreamUnavailable as exc:
            # Open-Meteo's free quota is per IP, and cloud hosts share egress
            # IPs, so a busy neighbour can exhaust it for us. MET Norway is a
            # keyless second source for the same hourly variables.
            logger.warning("Open-Meteo unavailable (%s); falling back to MET Norway", exc.message)
            forecasts.update(_fetch_batch_met(batch))

    if not forecasts:
        raise WeatherError("The weather service returned no usable forecast data.")
    return ForecastGrid(forecasts)


def _fetch_batch(batch: list[tuple[float, float]], *, days: int) -> dict:
    key = cache_key("weather", {"points": batch, "days": days})
    cached = cache.get(key)
    if cached is not None:
        return {k: _forecast_from_cache(k, v) for k, v in cached.items()}

    payload = request_json(
        "GET",
        settings.OPEN_METEO_BASE_URL,
        params={
            "latitude": ",".join(f"{lat:.4f}" for _, lat in batch),
            "longitude": ",".join(f"{lon:.4f}" for lon, _ in batch),
            "hourly": ",".join(HOURLY_VARIABLES),
            # Request the units the risk rules are written in.
            "wind_speed_unit": "mph",
            "precipitation_unit": "inch",
            "temperature_unit": "fahrenheit",
            "timezone": "UTC",
            "forecast_days": days,
        },
        service="weather service",
    )

    # Open-Meteo returns a bare object for one location and a list for many.
    entries = payload if isinstance(payload, list) else [payload]
    if len(entries) != len(batch):
        raise WeatherError(
            "The weather service returned a different number of locations than requested.",
            detail={"requested": len(batch), "returned": len(entries)},
        )

    forecasts: dict[tuple[float, float], HourlyForecast] = {}
    serialisable: dict = {}
    for requested_key, entry in zip(batch, entries):
        if entry.get("error"):
            raise WeatherError(
                str(entry.get("reason") or "The weather service rejected the request."),
                detail={"point": requested_key},
            )
        hourly = entry.get("hourly") or {}
        raw_times = hourly.get("time") or []
        if not raw_times:
            raise WeatherError("The weather service returned an empty time series.")

        record = {
            "times": raw_times,
            "wind_mph": hourly.get("wind_speed_10m") or [],
            "gust_mph": hourly.get("wind_gusts_10m") or [],
            "rain_in": hourly.get("rain") or [],
            "snow_in": hourly.get("snowfall") or [],
            "temperature_f": hourly.get("temperature_2m") or [],
            # No longer requested; kept on the model so cached payloads written
            # by an older build still deserialise.
            "weather_code": hourly.get("weather_code") or [],
        }
        serialisable[requested_key] = record
        forecasts[requested_key] = _forecast_from_cache(requested_key, record)

    cache.set(key, serialisable, settings.WEATHER_CACHE_SECONDS)
    return forecasts


#: The fallback fetches one point per request, so it uses a coarser grid
#: (~17 miles) than Open-Meteo's batches; that is still finer than the
#: weather models behind either service.
MET_GRID_DEGREES = 0.25
MET_WORKERS = 8
#: Open-Meteo-equivalent snow depth per mm of water (7:1).
SNOW_CM_PER_MM_WATER = 0.7


def _fetch_batch_met(batch: list[tuple[float, float]]) -> dict:
    """Forecasts for `batch` from MET Norway, keyed like `_fetch_batch`."""
    grid = MET_GRID_DEGREES

    def coarse(key: tuple[float, float]) -> tuple[float, float]:
        return (round(round(key[0] / grid) * grid, 4), round(round(key[1] / grid) * grid, 4))

    cells = sorted({coarse(k) for k in batch})
    with ThreadPoolExecutor(max_workers=MET_WORKERS) as pool:
        records = dict(zip(cells, pool.map(_met_record, cells)))
    return {k: _forecast_from_cache(k, records[coarse(k)]) for k in batch}


def _met_record(cell: tuple[float, float]) -> dict:
    """One MET Norway forecast, resampled to the hourly record format."""
    key = cache_key("weather-met", cell)
    cached = cache.get(key)
    if cached is not None:
        return cached

    payload = request_json(
        "GET",
        settings.MET_NORWAY_BASE_URL,
        params={"lat": f"{cell[1]:.4f}", "lon": f"{cell[0]:.4f}"},
        headers={"User-Agent": settings.MET_NORWAY_USER_AGENT},
        service="weather service",
    )
    series = ((payload or {}).get("properties") or {}).get("timeseries") or []
    record = met_to_record(series)
    if not record["times"]:
        raise WeatherError("The weather service returned an empty time series.")
    cache.set(key, record, settings.WEATHER_CACHE_SECONDS)
    return record


def met_to_record(series: list[dict]) -> dict:
    """Turn MET Norway's timeseries into the hourly record `_forecast_from_cache` reads.

    MET steps hourly for about 2.5 days and 6-hourly after that; later hours
    hold the last reported state, with 6-hour precipitation spread evenly.
    MET has no rain/snow split, so precipitation is snow at or below 0 C and
    rain above it. Gusts are not published for every region; where missing,
    the mean wind is used rather than inventing a gust factor.
    """
    steps = []
    for entry in series:
        data = entry.get("data") or {}
        now = (data.get("instant") or {}).get("details") or {}
        if "next_1_hours" in data:
            precip_mm, span = (data["next_1_hours"].get("details") or {}).get("precipitation_amount", 0.0), 1
        elif "next_6_hours" in data:
            precip_mm, span = (data["next_6_hours"].get("details") or {}).get("precipitation_amount", 0.0), 6
        else:
            precip_mm, span = 0.0, 1
        steps.append((_parse_hour(entry["time"].replace("Z", "")), now, (precip_mm or 0.0) / span))

    record = {k: [] for k in ("times", "wind_mph", "gust_mph", "rain_in", "snow_in", "temperature_f", "weather_code")}
    if not steps:
        return record
    ms_to_mph = 2.236936
    hour, end, index = steps[0][0], steps[-1][0], 0
    while hour <= end:
        while index + 1 < len(steps) and steps[index + 1][0] <= hour:
            index += 1
        _, now, precip_mm = steps[index]
        temp_c = float(now.get("air_temperature") or 0.0)
        wind = float(now.get("wind_speed") or 0.0) * ms_to_mph
        gust = float(now.get("wind_speed_of_gust") or 0.0) * ms_to_mph
        frozen = temp_c <= 0.0
        record["times"].append(hour.strftime("%Y-%m-%dT%H:%M"))
        record["wind_mph"].append(round(wind, 2))
        record["gust_mph"].append(round(max(gust, wind), 2))
        record["rain_in"].append(0.0 if frozen else round(precip_mm / 25.4, 4))
        record["snow_in"].append(round(precip_mm * SNOW_CM_PER_MM_WATER / 2.54, 4) if frozen else 0.0)
        record["temperature_f"].append(round(temp_c * 9 / 5 + 32, 1))
        record["weather_code"].append(0)
        hour += timedelta(hours=1)
    return record


def _align(series, length: int) -> list[float]:
    """Pad or trim a series to the length of the time axis.

    Guarantees that `len(series) == len(times)` for every variable, so any
    index valid for `times` is valid for all of them. Without this, a variable
    the provider omits -- or one this app stopped requesting -- leaves a short
    or empty list that reads fine through the defensive getters but raises
    IndexError the moment anything assigns to it. That is exactly how dropping
    `weather_code` from the request broke the scenario overlay.
    """
    values = [0.0 if v is None else v for v in (series or [])]
    if len(values) >= length:
        return list(values[:length])
    return list(values) + [0.0] * (length - len(values))


def _forecast_from_cache(key: tuple[float, float], record: dict) -> HourlyForecast:
    times = [_parse_hour(t) for t in record["times"]]
    n = len(times)
    return HourlyForecast(
        coord=(key[0], key[1]),
        times=times,
        wind_mph=_align(record.get("wind_mph"), n),
        gust_mph=_align(record.get("gust_mph"), n),
        rain_in=_align(record.get("rain_in"), n),
        snow_in=_align(record.get("snow_in"), n),
        temperature_f=_align(record.get("temperature_f"), n),
        weather_code=_align(record.get("weather_code"), n),
    )


def _parse_hour(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    # Open-Meteo emits naive local time; we always request UTC.
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
