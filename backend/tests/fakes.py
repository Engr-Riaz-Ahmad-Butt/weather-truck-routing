"""Deterministic stand-ins for the three third-party services.

Shared by the planner and API test modules so both exercise the real
orchestration code with the network boundary replaced, rather than mocking the
orchestration itself.

The fake routes deliberately head from the origin toward the destination, like
real ones do. A fixture whose routes contradicted its own geocoder would place
simulated storms nowhere near the road and make the scenario tests vacuous --
which is exactly the bug the first version of this fixture had.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from routing.services.geocoding import Place
from routing.services.geometry import (
    METERS_PER_MILE,
    RoutePath,
    destination_point,
    initial_bearing_degrees,
)
from routing.services.routing_api import RouteCandidate
from routing.services.weather import ForecastGrid, HourlyForecast, _dedupe_key

ORIGIN = (-87.6298, 41.8781)      # Chicago
DESTINATION = (-104.99, 39.74)    # Denver
DEPARTURE = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
DAY_START = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)

BASE_BEARING = initial_bearing_degrees(ORIGIN, DESTINATION)
SEGMENTS = 40


def path(total_miles: float, total_hours: float, bearing_offset: float = 0.0) -> RoutePath:
    """A plausible route of a given length, bowed off the direct line."""
    miles_per_segment = total_miles / SEGMENTS
    coords = [ORIGIN]
    for _ in range(SEGMENTS):
        coords.append(
            destination_point(coords[-1], BASE_BEARING + bearing_offset, miles_per_segment)
        )
    return RoutePath(
        coords=coords,
        segment_distances_m=[miles_per_segment * METERS_PER_MILE] * SEGMENTS,
        segment_durations_s=[total_hours * 3600.0 / SEGMENTS] * SEGMENTS,
    )


def fake_geocode(query: str) -> Place:
    coord = ORIGIN if "chicago" in query.lower() else DESTINATION
    return Place(query=query, name=f"{query} (test)", longitude=coord[0], latitude=coord[1])


def fake_routes(origin, destination, *, want: int = 3) -> list[RouteCandidate]:
    return [
        RouteCandidate(path=path(1000.0, 17.8), provider="test", via_roads=["I 80"]),
        RouteCandidate(
            path=path(1100.0, 19.9, bearing_offset=5.0), provider="test", via_roads=["I 70"]
        ),
        RouteCandidate(
            path=path(1270.0, 23.6, bearing_offset=-6.0),
            provider="test",
            synthetic=True,
            via_roads=["I 90"],
        ),
    ][:want]


class FakeWeather:
    """A forecast grid that answers uniformly for every coordinate asked of it."""

    def __init__(self, **conditions):
        self.conditions = conditions
        self.calls = 0
        self.last_point_count = 0

    def __call__(self, coords, *, start, end) -> ForecastGrid:
        self.calls += 1
        self.last_point_count = len(coords)
        hours = 96
        wind = self.conditions.get("wind", 5.0)
        forecasts = {}
        for coord in coords:
            # Snap exactly as the real client does, so the fake exercises the
            # same lookup path instead of silently relying on the grid's
            # nearest-neighbour fallback.
            key = _dedupe_key(coord)
            forecasts[key] = HourlyForecast(
                coord=key,
                times=[DAY_START + timedelta(hours=h) for h in range(hours)],
                wind_mph=[wind] * hours,
                gust_mph=[wind * 1.3] * hours,
                rain_in=[self.conditions.get("rain", 0.0)] * hours,
                snow_in=[self.conditions.get("snow", 0.0)] * hours,
                temperature_f=[35.0] * hours,
                weather_code=[0] * hours,
            )
        return ForecastGrid(forecasts)
