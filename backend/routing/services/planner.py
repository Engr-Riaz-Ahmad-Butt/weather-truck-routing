"""Orchestration: from two typed place names to a ranked, explained trip plan.

Request flow
------------
1. Geocode origin and destination.
2. Fetch up to three distinct route candidates.
3. Sample checkpoints along each route, carrying interpolated ETAs.
4. Collect every checkpoint from every route and fetch the forecast for all of
   them **in one batched call**, plus the heatmap corridor grid.
5. Score each checkpoint, aggregate per route, rank, and explain.

Step 4 is the reason this is one module rather than a loop over routes: the
forecast fetch is the only slow part of the request, so all three routes'
checkpoints and the whole corridor are resolved together instead of
sequentially. A three-route plan costs roughly the same wall-clock time as a
one-route plan.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from django.conf import settings

from routing.exceptions import ForecastHorizonExceeded
from routing.services.geocoding import Place, geocode
from routing.services.geometry import Coord, RoutePath, corridor_points, simplify
from routing.services.recommendation import (
    RankableRoute,
    RouteRiskSummary,
    explain_choice,
    rank,
    summarise,
)
from routing.services.risk import RiskAssessment, RiskLevel, assess
from routing.services.routing_api import RouteCandidate, fetch_route_candidates
from routing.services.simulation import Scenario, apply_scenario, get_scenario
from routing.services.weather import ForecastGrid, WeatherSample, fetch_forecasts

logger = logging.getLogger(__name__)

#: How far ahead a departure may be scheduled, bounded by the forecast horizon.
MAX_DEPARTURE_DAYS_AHEAD = 14
#: Corridor sampling for the heatmap.
HEATMAP_ALONG_SPACING_MILES = 50.0
HEATMAP_HALF_WIDTH_MILES = 35.0
#: The corridor grid is charged against the same per-location forecast quota as
#: the checkpoints, and it is the cheaper of the two to thin: the heatmap is
#: smoothed context, while every checkpoint is a scored decision point.
HEATMAP_MAX_POINTS = 160
#: Grid resolution for merging corridor points across route options, in
#: degrees (~11 km, matching the forecast models' own resolution).
HEATMAP_MERGE_PRECISION = 1


@dataclass(frozen=True)
class Checkpoint:
    """A sampled point with its arrival-time weather and risk verdict."""

    index: int
    coord: Coord
    distance_miles: float
    segment_miles: float
    eta: datetime
    elapsed_seconds: float
    weather: WeatherSample
    risk: RiskAssessment

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "longitude": round(self.coord[0], 5),
            "latitude": round(self.coord[1], 5),
            "distance_miles": round(self.distance_miles, 1),
            "segment_miles": round(self.segment_miles, 1),
            "eta": self.eta.isoformat(),
            "elapsed_seconds": round(self.elapsed_seconds),
            "risk_level": self.risk.level.slug,
            "risk_label": self.risk.level.label,
            "risk_score": int(self.risk.level),
            "risk_driver": self.risk.driver,
            "risk_reasons": list(self.risk.reasons),
            "wind_level": self.risk.wind_level.slug,
            "rain_level": self.risk.rain_level.slug,
            "snow_level": self.risk.snow_level.slug,
            "weather": self.weather.to_dict(),
        }


@dataclass
class PlannedRoute:
    """One scored route option."""

    index: int
    candidate: RouteCandidate
    checkpoints: list[Checkpoint]
    summary: RouteRiskSummary
    effective_interval_miles: float
    #: Labels such as "Fastest" / "Shortest", assigned across the option set.
    tags: list[str] = field(default_factory=list)

    @property
    def distance_miles(self) -> float:
        return self.candidate.distance_miles

    @property
    def duration_seconds(self) -> float:
        return self.candidate.duration_seconds

    def to_dict(self, *, recommended: bool) -> dict:
        return {
            "index": self.index,
            "name": f"Route {self.index + 1}",
            "tags": self.tags,
            "recommended": recommended,
            "provider": self.candidate.provider,
            "synthetic": self.candidate.synthetic,
            "via_roads": self.candidate.via_roads,
            "distance_miles": round(self.distance_miles, 1),
            "duration_seconds": round(self.duration_seconds),
            "effective_interval_miles": round(self.effective_interval_miles, 1),
            "geometry": [
                [round(lon, 5), round(lat, 5)]
                for lon, lat in simplify(self.candidate.path.coords, tolerance_miles=0.3)
            ],
            "risk": self.summary.to_dict(),
            "checkpoints": [c.to_dict() for c in self.checkpoints],
        }


@dataclass
class HeatmapFrames:
    """A 0-48 hour forecast cube over the trip corridor.

    Every frame is sent up front so the slider scrubs instantly: re-requesting
    on each drag would make the control feel broken regardless of how fast the
    server is.
    """

    points: list[Coord]
    hours: list[datetime]
    #: levels[point][hour] -- risk level 0-4, already including this truck's load.
    levels: list[list[int]]
    wind: list[list[float]]
    rain: list[list[float]]
    snow: list[list[float]]

    def to_dict(self) -> dict:
        return {
            "points": [[round(lon, 4), round(lat, 4)] for lon, lat in self.points],
            "hours": [h.isoformat() for h in self.hours],
            "levels": self.levels,
            "wind_mph": self.wind,
            "rain_in_per_hr": self.rain,
            "snow_in_per_hr": self.snow,
        }


@dataclass
class TripPlan:
    """Everything the UI needs for one planning request."""

    origin: Place
    destination: Place
    departure: datetime
    load_lb: float
    requested_interval_miles: float
    routes: list[PlannedRoute]
    recommended_index: int
    headline: str
    reasons: list[str]
    heatmap: HeatmapFrames | None
    generated_at: datetime
    #: Set when synthetic weather was overlaid; None for a real forecast.
    scenario: Scenario | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "origin": self.origin.to_dict(),
            "destination": self.destination.to_dict(),
            "departure": self.departure.isoformat(),
            "load_lb": self.load_lb,
            "requested_interval_miles": self.requested_interval_miles,
            "generated_at": self.generated_at.isoformat(),
            "recommended_index": self.recommended_index,
            "recommendation": {
                "route_index": self.recommended_index,
                "headline": self.headline,
                "reasons": self.reasons,
            },
            "warnings": self.warnings,
            "simulation": (
                {
                    "active": True,
                    "key": self.scenario.key,
                    "label": self.scenario.label,
                    "description": self.scenario.description,
                }
                if self.scenario
                else {"active": False}
            ),
            "routes": [
                route.to_dict(recommended=route.index == self.recommended_index)
                for route in self.routes
            ],
            "heatmap": self.heatmap.to_dict() if self.heatmap else None,
        }


def plan_trip(
    *,
    origin_query: str,
    destination_query: str,
    departure: datetime,
    load_lb: float,
    interval_miles: float,
    route_count: int = 3,
    include_heatmap: bool = True,
    simulate: str | None = None,
) -> TripPlan:
    """Build a complete, ranked trip plan."""
    now = datetime.now(timezone.utc)
    if departure.tzinfo is None:
        departure = departure.replace(tzinfo=timezone.utc)
    if departure > now + timedelta(days=MAX_DEPARTURE_DAYS_AHEAD):
        raise ForecastHorizonExceeded(
            f"Departure is more than {MAX_DEPARTURE_DAYS_AHEAD} days away, beyond "
            f"the available forecast. Choose an earlier departure time."
        )

    origin = geocode(origin_query)
    destination = geocode(destination_query)

    candidates = fetch_route_candidates(
        origin.coord, destination.coord, want=route_count
    )

    # --- Sample checkpoints on every route before touching the weather API ---
    sampled: list[tuple[RouteCandidate, list, float]] = []
    for candidate in candidates:
        points, effective = candidate.path.sample_checkpoints(
            interval_miles, max_points=settings.MAX_CHECKPOINTS_PER_ROUTE
        )
        sampled.append((candidate, points, effective))

    # --- One batched forecast fetch for everything ---------------------------
    heatmap_points = (
        _merge_corridors([c.path for c in candidates]) if include_heatmap else []
    )
    checkpoint_coords = [p.coord for _, points, _ in sampled for p in points]
    latest_arrival = departure + timedelta(
        seconds=max(c.duration_seconds for c in candidates)
    )
    heatmap_start = departure.replace(minute=0, second=0, microsecond=0)
    heatmap_end = heatmap_start + timedelta(hours=settings.FORECAST_HORIZON_HOURS)

    grid = fetch_forecasts(
        checkpoint_coords + heatmap_points,
        start=min(departure, heatmap_start),
        end=max(latest_arrival, heatmap_end if include_heatmap else latest_arrival),
    )

    # Optional synthetic weather, applied to the single shared grid so that
    # checkpoints and the heatmap always agree with each other.
    scenario = get_scenario(simulate)
    if scenario is not None:
        grid = apply_scenario(
            grid,
            scenario,
            origin=origin.coord,
            destination=destination.coord,
            reference=heatmap_start,
        )

    # --- Score ---------------------------------------------------------------
    warnings: list[str] = []
    if scenario is not None:
        warnings.append(
            f"Simulated weather is active ({scenario.label}). These conditions are "
            f"synthetic and overlaid on the real forecast for demonstration."
        )
    routes: list[PlannedRoute] = []
    for index, (candidate, points, effective) in enumerate(sampled):
        checkpoints = _score_checkpoints(points, grid, departure=departure, load_lb=load_lb)
        summary = summarise((c.risk.level, c.segment_miles) for c in checkpoints)
        routes.append(
            PlannedRoute(
                index=index,
                candidate=candidate,
                checkpoints=checkpoints,
                summary=summary,
                effective_interval_miles=effective,
            )
        )
        if effective > interval_miles + 0.05:
            warnings.append(
                f"Route {index + 1} is {candidate.distance_miles:,.0f} miles, so "
                f"checkpoints are spaced every {effective:.0f} miles instead of "
                f"{interval_miles:.0f} to stay within the forecast budget."
            )
        if any(c.weather.clamped for c in checkpoints):
            warnings.append(
                f"Route {index + 1} arrives beyond the forecast horizon; the last "
                f"checkpoints use the furthest available forecast hour."
            )

    _assign_tags(routes)

    # --- Rank and explain ----------------------------------------------------
    rankable = [
        RankableRoute(
            index=r.index,
            summary=r.summary,
            duration_seconds=r.duration_seconds,
            distance_miles=r.distance_miles,
        )
        for r in routes
    ]
    ordered = rank(rankable)
    winner = ordered[0]
    headline, reasons = explain_choice(winner, rankable)

    heatmap = (
        _build_heatmap(heatmap_points, grid, start=heatmap_start, load_lb=load_lb)
        if include_heatmap and heatmap_points
        else None
    )

    logger.info(
        "Planned %s -> %s: %d routes, %d checkpoints, recommended route %d",
        origin.query, destination.query, len(routes),
        sum(len(r.checkpoints) for r in routes), winner.index + 1,
    )

    return TripPlan(
        origin=origin,
        destination=destination,
        departure=departure,
        load_lb=load_lb,
        requested_interval_miles=interval_miles,
        routes=routes,
        recommended_index=winner.index,
        headline=headline,
        reasons=reasons,
        heatmap=heatmap,
        generated_at=now,
        scenario=scenario,
        warnings=_dedupe_preserving_order(warnings),
    )


def _score_checkpoints(
    points, grid: ForecastGrid, *, departure: datetime, load_lb: float
) -> list[Checkpoint]:
    """Attach arrival-time weather and a risk verdict to each sampled point."""
    checkpoints: list[Checkpoint] = []
    for index, point in enumerate(points):
        eta = departure + timedelta(seconds=point.elapsed_seconds)
        sample = grid.for_coord(point.coord).sample_at(eta)
        verdict = assess(
            wind_mph=sample.wind_mph,
            rain_in_per_hr=sample.rain_in_per_hr,
            snow_in_per_hr=sample.snow_in_per_hr,
            load_lb=load_lb,
        )
        checkpoints.append(
            Checkpoint(
                index=index,
                coord=point.coord,
                distance_miles=point.distance_miles,
                segment_miles=point.segment_miles,
                eta=eta,
                elapsed_seconds=point.elapsed_seconds,
                weather=sample,
                risk=verdict,
            )
        )
    return checkpoints


def _merge_corridors(paths: list[RoutePath]) -> list[Coord]:
    """Union of every route's corridor, deduplicated at forecast resolution.

    The heatmap must cover whichever route the driver selects, so it spans all
    options rather than just the recommended one. Overlapping options share
    most of their corridor, so merging on a ~11 km grid keeps the point count
    close to that of a single route.
    """
    merged: dict[tuple[float, float], Coord] = {}
    for path in paths:
        for point in corridor_points(
            path.coords,
            along_spacing_miles=HEATMAP_ALONG_SPACING_MILES,
            half_width_miles=HEATMAP_HALF_WIDTH_MILES,
            lateral_steps=2,
            max_points=HEATMAP_MAX_POINTS,
        ):
            key = (
                round(point[0], HEATMAP_MERGE_PRECISION),
                round(point[1], HEATMAP_MERGE_PRECISION),
            )
            merged.setdefault(key, point)
    return list(merged.values())[:HEATMAP_MAX_POINTS]


def _build_heatmap(
    points: list[Coord], grid: ForecastGrid, *, start: datetime, load_lb: float
) -> HeatmapFrames:
    """Pre-compute every hourly frame of the corridor heatmap."""
    hours_count = settings.FORECAST_HORIZON_HOURS
    hours = [start + timedelta(hours=h) for h in range(hours_count)]

    levels: list[list[int]] = []
    wind: list[list[float]] = []
    rain: list[list[float]] = []
    snow: list[list[float]] = []

    for point in points:
        series = grid.for_coord(point).series_from(start, hours_count)
        point_levels, point_wind, point_rain, point_snow = [], [], [], []
        for sample in series:
            verdict = assess(
                wind_mph=sample.wind_mph,
                rain_in_per_hr=sample.rain_in_per_hr,
                snow_in_per_hr=sample.snow_in_per_hr,
                load_lb=load_lb,
            )
            point_levels.append(int(verdict.level))
            point_wind.append(round(sample.wind_mph, 1))
            point_rain.append(round(sample.rain_in_per_hr, 3))
            point_snow.append(round(sample.snow_in_per_hr, 2))
        levels.append(point_levels)
        wind.append(point_wind)
        rain.append(point_rain)
        snow.append(point_snow)

    return HeatmapFrames(
        points=points, hours=hours, levels=levels, wind=wind, rain=rain, snow=snow
    )


def _assign_tags(routes: list[PlannedRoute]) -> None:
    """Label the option set so the UI can describe each route at a glance."""
    if not routes:
        return
    fastest = min(routes, key=lambda r: r.duration_seconds)
    shortest = min(routes, key=lambda r: r.distance_miles)
    safest = min(
        routes,
        key=lambda r: (
            r.summary.no_travel_miles,
            r.summary.severe_miles,
            r.summary.high_miles,
            r.summary.average_risk,
        ),
    )
    fastest.tags.append("Fastest")
    if shortest is not fastest:
        shortest.tags.append("Shortest")
    if safest is not fastest and "Fastest" not in safest.tags:
        safest.tags.append("Lowest risk")
    for route in routes:
        if route.candidate.synthetic:
            route.tags.append("Alternate corridor")


def _dedupe_preserving_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out
