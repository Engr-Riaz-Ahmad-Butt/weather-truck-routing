"""Injectable synthetic weather, for demonstration and end-to-end testing.

Why this exists
---------------
Real forecasts are usually benign. On a calm week every route scores Low, the
recommendation is trivially the fastest route, and most of the risk engine
never executes outside unit tests. That is a problem twice over: there is no
way to show the tool doing its job, and the integration path from forecast ->
risk -> ranking -> map colour is never exercised with interesting data.

A scenario overlays a **moving storm** on top of the real forecast. The storm
has a centre that travels with time, so scrubbing the heatmap slider shows a
system sweeping across the corridor, and a truck departing at different times
meets it at different points along its route. That is the behaviour the tool
exists to reveal, and it is genuinely hard to verify any other way.

Scenarios never fire unless explicitly requested, and a plan built with one
carries a flag the UI surfaces prominently -- simulated conditions must never
be mistakable for a real forecast.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from routing.services.geometry import Coord, destination_point, haversine_miles
from routing.services.weather import ForecastGrid, HourlyForecast


@dataclass(frozen=True)
class Scenario:
    """A synthetic weather system."""

    key: str
    label: str
    description: str
    #: Radius of influence in miles; intensity falls off to zero at the edge.
    radius_miles: float
    peak_wind_mph: float
    peak_rain_in_per_hr: float
    peak_snow_in_per_hr: float
    #: Storm motion. Mid-latitude systems track broadly west to east.
    track_bearing_degrees: float = 90.0
    track_speed_mph: float = 28.0
    #: Where the centre sits relative to the trip, as a fraction of the
    #: straight-line origin->destination distance.
    start_along_fraction: float = 0.15
    #: Lateral offset of the track from the direct line, in miles.
    start_offset_miles: float = 0.0


SCENARIOS: dict[str, Scenario] = {
    "winter_storm": Scenario(
        key="winter_storm",
        label="Winter storm",
        description=(
            "A snow system tracking east across the corridor. Produces High to "
            "No Travel conditions at its core from snowfall rate combined with wind."
        ),
        radius_miles=260.0,
        peak_wind_mph=42.0,
        peak_rain_in_per_hr=0.0,
        peak_snow_in_per_hr=3.6,
    ),
    "high_wind": Scenario(
        key="high_wind",
        label="High wind event",
        description=(
            "A broad wind field with gusts above the 55 mph No Travel limit at "
            "its core. The clearest demonstration of the load rules, which only "
            "bite between 35 and 54 mph."
        ),
        radius_miles=320.0,
        peak_wind_mph=58.0,
        peak_rain_in_per_hr=0.05,
        peak_snow_in_per_hr=0.0,
        track_speed_mph=34.0,
    ),
    "heavy_rain": Scenario(
        key="heavy_rain",
        label="Heavy rain band",
        description=(
            "A fast-moving, tightly focused rain band exceeding 1.00 in/hr at "
            "its core. Narrow enough that routes a hundred miles apart score "
            "very differently."
        ),
        radius_miles=170.0,
        peak_wind_mph=30.0,
        peak_rain_in_per_hr=1.25,
        peak_snow_in_per_hr=0.0,
        track_speed_mph=38.0,
        start_along_fraction=0.3,
    ),
    "mixed": Scenario(
        key="mixed",
        label="Mixed severe weather",
        description=(
            "Wind, rain and snow all elevated, so the worst-of-three rule and "
            "the load escalations interact across the whole trip."
        ),
        radius_miles=300.0,
        peak_wind_mph=47.0,
        peak_rain_in_per_hr=0.65,
        peak_snow_in_per_hr=1.8,
        start_offset_miles=60.0,
    ),
}


def available_scenarios() -> list[dict]:
    """Scenario metadata for the UI's scenario picker."""
    return [
        {"key": s.key, "label": s.label, "description": s.description}
        for s in SCENARIOS.values()
    ]


def get_scenario(key: str | None) -> Scenario | None:
    if not key or key == "none":
        return None
    return SCENARIOS.get(key)


def _intensity(distance_miles: float, radius_miles: float) -> float:
    """Smooth 1 -> 0 falloff from the storm centre to its edge.

    A cosine taper rather than a linear ramp, so the heatmap has no visible
    hard ring at the boundary and gradients look like weather.
    """
    if distance_miles >= radius_miles:
        return 0.0
    normalised = distance_miles / radius_miles
    return 0.5 * (1.0 + math.cos(math.pi * normalised))


def apply_scenario(
    grid: ForecastGrid,
    scenario: Scenario,
    *,
    origin: Coord,
    destination: Coord,
    reference,
) -> ForecastGrid:
    """Return a new grid with the scenario's storm overlaid on real data.

    Values are combined with `max()` rather than added, so the synthetic system
    raises conditions to its own intensity without ever reducing genuinely bad
    real weather.
    """
    from routing.services.geometry import initial_bearing_degrees

    direct_miles = haversine_miles(origin, destination)
    route_bearing = initial_bearing_degrees(origin, destination)
    anchor = destination_point(
        origin, route_bearing, direct_miles * scenario.start_along_fraction
    )
    if scenario.start_offset_miles:
        anchor = destination_point(
            anchor, (route_bearing + 90.0) % 360.0, scenario.start_offset_miles
        )

    # Start the track upwind so the system sweeps through during the window
    # rather than beginning already on top of the origin.
    centre_at_reference = destination_point(
        anchor,
        (scenario.track_bearing_degrees + 180.0) % 360.0,
        scenario.track_speed_mph * 8.0,
    )

    updated: dict[tuple[float, float], HourlyForecast] = {}
    for key in grid.coords():
        forecast = grid.for_coord(key)
        # Every series is sized to the time axis before anything is written
        # into it. A provider can omit a variable, and this app can stop
        # requesting one -- either leaves a short list that reads fine through
        # the defensive getters but raises IndexError on assignment.
        hours = len(forecast.times)
        wind = _sized(forecast.wind_mph, hours)
        gust = _sized(forecast.gust_mph, hours)
        rain = _sized(forecast.rain_in, hours)
        snow = _sized(forecast.snow_in, hours)
        temperature = _sized(forecast.temperature_f, hours)
        codes = _sized(forecast.weather_code, hours)

        for index, valid_at in enumerate(forecast.times):
            hours_from_reference = (valid_at - reference).total_seconds() / 3600.0
            centre = destination_point(
                centre_at_reference,
                scenario.track_bearing_degrees,
                scenario.track_speed_mph * hours_from_reference,
            )
            factor = _intensity(haversine_miles(forecast.coord, centre), scenario.radius_miles)
            if factor <= 0.0:
                continue

            wind[index] = max(_safe(wind, index), scenario.peak_wind_mph * factor)
            gust[index] = max(_safe(gust, index), wind[index] * 1.3)
            if scenario.peak_rain_in_per_hr:
                rain[index] = max(_safe(rain, index), scenario.peak_rain_in_per_hr * factor)
            if scenario.peak_snow_in_per_hr:
                snow[index] = max(_safe(snow, index), scenario.peak_snow_in_per_hr * factor)
                # Snow implies freezing air; keep the displayed temperature coherent.
                temperature[index] = min(_safe(temperature, index, default=30.0), 30.0)
            codes[index] = _weather_code(scenario, factor) or _safe_int(codes, index)

        updated[key] = HourlyForecast(
            coord=forecast.coord,
            times=list(forecast.times),
            wind_mph=wind,
            gust_mph=gust,
            rain_in=rain,
            snow_in=snow,
            temperature_f=temperature,
            weather_code=codes,
        )

    return ForecastGrid(updated)


def _weather_code(scenario: Scenario, factor: float) -> int:
    """A WMO code matching the dominant synthetic condition, for UI icons."""
    if factor < 0.15:
        return 0
    if scenario.peak_snow_in_per_hr >= max(scenario.peak_rain_in_per_hr, 0.2):
        return 75 if factor > 0.5 else 73       # heavy / moderate snowfall
    if scenario.peak_rain_in_per_hr >= 0.2:
        return 65 if factor > 0.5 else 63       # heavy / moderate rain
    return 0


def _sized(series: list, length: int) -> list:
    """A copy of `series` exactly `length` long, padded with zeroes."""
    values = [0.0 if v is None else v for v in (series or [])]
    if len(values) >= length:
        return values[:length]
    return values + [0.0] * (length - len(values))


def _safe(series: list, index: int, *, default: float = 0.0) -> float:
    try:
        value = series[index]
    except IndexError:
        return default
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(series: list, index: int) -> int:
    return int(_safe(series, index))
