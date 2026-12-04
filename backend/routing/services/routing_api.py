"""Fetch candidate driving routes, with a guarantee of genuine variety.

Two things make this harder than "call a routing API":

1. **Providers do not reliably return three alternatives.** Asking the public
   OSRM server for three Chicago -> Denver routes returns two, because there
   simply are not three competitively-fast corridors and OSRM will not offer a
   route it considers unreasonable. The spec needs three options, so when the
   provider runs out we synthesise additional candidates by routing through a
   via-point offset perpendicular to the direct line. That produces a real,
   drivable road route that deliberately bows north or south -- which is
   exactly the kind of option a driver wants when a storm sits on the direct
   corridor.

2. **Alternatives can be near-duplicates.** Two routes differing only by which
   side of one interchange they take are not two options. Candidates are
   fingerprinted on a coarse coordinate grid and rejected when they overlap an
   existing route too heavily.

OpenRouteService is preferred when a key is present because its `driving-hgv`
profile routes for heavy goods vehicles -- respecting truck restrictions,
bridge heights and weight limits -- which matters for this use case. The
keyless OSRM server uses a car profile and is the fallback.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.core.cache import cache

from routing.exceptions import RoutingError, UpstreamUnavailable
from routing.services.geometry import (
    METERS_PER_MILE,
    Coord,
    RoutePath,
    destination_point,
    haversine_miles,
    initial_bearing_degrees,
)
from routing.services.http_client import cache_key, request_json

logger = logging.getLogger(__name__)

#: Two candidates whose coarse fingerprints overlap by more than this are
#: treated as the same road, not two options.
DUPLICATE_OVERLAP_THRESHOLD = 0.65
#: Fallback threshold used only to fill the last slot when strict filtering
#: left fewer than three routes. A candidate sharing 80% of its length but
#: diverging for the other 20% is a weak option, yet still a real choice and
#: more useful to a driver than an empty slot.
RELAXED_OVERLAP_THRESHOLD = 0.88
#: Fingerprint grid size in decimal degrees (~1.1 km).
FINGERPRINT_PRECISION = 2

#: Detour search. Lateral offset is expressed as a fraction of the straight-line
#: trip length so it scales from a 50-mile run to a coast-to-coast haul, bounded
#: at both ends. Attempts are capped because each one is a routing request.
DETOUR_OFFSET_FRACTIONS = (0.12, 0.28)
DETOUR_ANCHOR_FRACTIONS = (0.5, 0.33)
MIN_DETOUR_OFFSET_MILES = 20.0
MAX_DETOUR_OFFSET_MILES = 200.0
MAX_DETOUR_ATTEMPTS = 5


@dataclass
class RouteCandidate:
    """One drivable option between the origin and destination."""

    path: RoutePath
    provider: str
    #: True when produced by a forced detour rather than offered by the provider.
    synthetic: bool = False
    #: Major roads carrying the most distance, for the route summary line.
    via_roads: list[str] = field(default_factory=list)

    @property
    def distance_miles(self) -> float:
        return self.path.total_miles

    @property
    def duration_seconds(self) -> float:
        return self.path.total_seconds

    def fingerprint(self) -> set[tuple[float, float]]:
        return {
            (round(lon, FINGERPRINT_PRECISION), round(lat, FINGERPRINT_PRECISION))
            for lon, lat in self.path.coords
        }


def fetch_route_candidates(
    origin: Coord, destination: Coord, *, want: int = 3
) -> list[RouteCandidate]:
    """Return up to `want` meaningfully different routes, fastest first."""
    if haversine_miles(origin, destination) < 0.5:
        raise RoutingError(
            "The origin and destination are effectively the same place.",
            detail={"straight_line_miles": round(haversine_miles(origin, destination), 2)},
        )

    key = cache_key("routes", {"o": origin, "d": destination, "want": want,
                               "p": settings.ROUTING_PROVIDER})
    cached = cache.get(key)
    if cached is not None:
        return _deserialise(cached)

    candidates = _fetch_from_provider(origin, destination, want=want)
    candidates = _add_detour_candidates(origin, destination, candidates, want=want)

    if not candidates:
        raise RoutingError(
            "No drivable route could be found between those locations. "
            "They may be on different continents or unreachable by road."
        )

    candidates.sort(key=lambda c: c.duration_seconds)
    candidates = candidates[:want]
    cache.set(key, _serialise(candidates), settings.ROUTE_CACHE_SECONDS)
    return candidates


def _fetch_from_provider(origin: Coord, destination: Coord, *, want: int) -> list[RouteCandidate]:
    """Try the configured provider, falling back to keyless OSRM on failure."""
    if settings.ROUTING_PROVIDER == "ors" and settings.ORS_API_KEY:
        try:
            return _fetch_ors(origin, destination, want=want)
        except (UpstreamUnavailable, RoutingError) as exc:
            logger.warning("OpenRouteService unavailable (%s); falling back to OSRM.", exc)
    return _fetch_osrm(origin, destination, want=want)


# --- OSRM ------------------------------------------------------------------

def _fetch_osrm(
    origin: Coord, destination: Coord, *, want: int = 3, via: Coord | None = None
) -> list[RouteCandidate]:
    points = [origin, via, destination] if via else [origin, destination]
    path_param = ";".join(f"{lon:.6f},{lat:.6f}" for lon, lat in points if lon is not None)

    payload = request_json(
        "GET",
        f"{settings.OSRM_BASE_URL}/route/v1/driving/{path_param}",
        params={
            # Via-point requests must not ask for alternatives: OSRM rejects
            # the combination.
            "alternatives": "false" if via else str(max(1, want)),
            "overview": "full",
            "geometries": "geojson",
            "annotations": "distance,duration",
            "steps": "true",
        },
        service="routing service (OSRM)",
    )

    if payload.get("code") != "Ok":
        raise RoutingError(
            _osrm_message(payload.get("code")),
            detail={"provider": "osrm", "code": payload.get("code")},
        )

    candidates: list[RouteCandidate] = []
    for route in payload.get("routes", []):
        coords = [(float(c[0]), float(c[1])) for c in route["geometry"]["coordinates"]]
        distances: list[float] = []
        durations: list[float] = []
        for leg in route.get("legs", []):
            annotation = leg.get("annotation") or {}
            distances.extend(float(v) for v in annotation.get("distance", []))
            durations.extend(float(v) for v in annotation.get("duration", []))

        path = _build_path(
            coords,
            distances,
            durations,
            total_duration=float(route.get("duration", 0.0)),
        )
        candidates.append(
            RouteCandidate(
                path=path,
                provider="osrm",
                synthetic=via is not None,
                via_roads=_major_roads_from_osrm(route),
            )
        )
    return candidates


def _osrm_message(code: str | None) -> str:
    return {
        "NoRoute": "No road route exists between those locations.",
        "NoSegment": "One of those locations is too far from a drivable road.",
        "TooBig": "That trip is too large for the public routing server.",
    }.get(code or "", "The routing service could not build a route.")


def _major_roads_from_osrm(route: dict) -> list[str]:
    """The named roads carrying the most distance, longest first."""
    by_road: dict[str, float] = {}
    for leg in route.get("legs", []):
        for step in leg.get("steps", []):
            name = (step.get("ref") or step.get("name") or "").strip()
            if name:
                # A step's `ref` can list several concurrent routes, e.g. "I 80; I 90".
                primary = name.split(";")[0].strip()
                by_road[primary] = by_road.get(primary, 0.0) + float(step.get("distance", 0.0))
    ranked = sorted(by_road.items(), key=lambda kv: kv[1], reverse=True)
    return [name for name, _ in ranked[:3]]


# --- OpenRouteService ------------------------------------------------------

def _fetch_ors(origin: Coord, destination: Coord, *, want: int = 3) -> list[RouteCandidate]:
    """Query ORS using the heavy-goods-vehicle profile."""
    body: dict = {
        "coordinates": [list(origin), list(destination)],
        "instructions": True,
        "units": "mi",
        "geometry_simplify": False,
    }
    if want > 1:
        body["alternative_routes"] = {
            "target_count": want,
            # Allow alternatives up to 1.6x the optimal weight and sharing at
            # most 60% of the fastest route, which is what produces genuinely
            # different corridors rather than interchange variations.
            "weight_factor": 1.6,
            "share_factor": 0.6,
        }

    payload = request_json(
        "POST",
        f"{settings.ORS_BASE_URL}/v2/directions/driving-hgv/geojson",
        json_body=body,
        headers={
            "Authorization": settings.ORS_API_KEY,
            "Content-Type": "application/json",
        },
        service="routing service (OpenRouteService)",
    )

    features = payload.get("features") or []
    if not features:
        raise RoutingError(
            "OpenRouteService returned no route for those locations.",
            detail={"provider": "ors"},
        )

    candidates: list[RouteCandidate] = []
    for feature in features:
        coords = [(float(c[0]), float(c[1])) for c in feature["geometry"]["coordinates"]]
        properties = feature.get("properties", {})
        summary = properties.get("summary", {})
        distances, durations = _ors_segment_timings(coords, properties)
        path = _build_path(
            coords,
            distances,
            durations,
            total_duration=float(summary.get("duration", 0.0)),
        )
        candidates.append(
            RouteCandidate(
                path=path,
                provider="ors",
                via_roads=_major_roads_from_ors(properties),
            )
        )
    return candidates


def _ors_segment_timings(coords: list[Coord], properties: dict) -> tuple[list[float], list[float]]:
    """Expand ORS per-step totals into per-coordinate-segment values.

    ORS reports distance and duration per navigation step, with `way_points`
    giving the coordinate index range the step covers. Each step's duration is
    distributed across its own segments in proportion to their length, so
    speed differences between steps (city street vs motorway) are preserved
    even though ORS gives no per-coordinate annotation.
    """
    n = len(coords)
    seg_distances = [
        haversine_miles(coords[i], coords[i + 1]) * METERS_PER_MILE for i in range(n - 1)
    ]
    seg_durations = [0.0] * (n - 1)
    covered = [False] * (n - 1)

    for segment in properties.get("segments", []):
        for step in segment.get("steps", []):
            way_points = step.get("way_points") or []
            if len(way_points) != 2:
                continue
            start, end = int(way_points[0]), int(way_points[1])
            indices = [i for i in range(max(0, start), min(end, n - 1))]
            if not indices:
                continue
            span = sum(seg_distances[i] for i in indices)
            step_duration = float(step.get("duration", 0.0))
            for i in indices:
                share = (seg_distances[i] / span) if span > 0 else (1.0 / len(indices))
                seg_durations[i] = step_duration * share
                covered[i] = True

    # Any segment no step claimed (rare, at step boundaries) gets the route's
    # average pace so the cumulative timing stays monotonic.
    total_duration = float(properties.get("summary", {}).get("duration", 0.0))
    claimed_duration = sum(seg_durations)
    leftover_duration = max(0.0, total_duration - claimed_duration)
    uncovered = [i for i in range(n - 1) if not covered[i]]
    if uncovered and leftover_duration > 0:
        span = sum(seg_distances[i] for i in uncovered) or 1.0
        for i in uncovered:
            seg_durations[i] = leftover_duration * (seg_distances[i] / span)

    return seg_distances, seg_durations


def _major_roads_from_ors(properties: dict) -> list[str]:
    by_road: dict[str, float] = {}
    for segment in properties.get("segments", []):
        for step in segment.get("steps", []):
            name = (step.get("name") or "").strip()
            if name and name != "-":
                primary = name.split(",")[0].strip()
                by_road[primary] = by_road.get(primary, 0.0) + float(step.get("distance", 0.0))
    ranked = sorted(by_road.items(), key=lambda kv: kv[1], reverse=True)
    return [name for name, _ in ranked[:3]]


# --- Shared helpers --------------------------------------------------------

def _build_path(
    coords: list[Coord],
    distances: list[float],
    durations: list[float],
    *,
    total_duration: float,
) -> RoutePath:
    """Assemble a RoutePath, degrading gracefully if per-segment data is absent."""
    expected = len(coords) - 1
    if len(distances) == expected and len(durations) == expected:
        return RoutePath(
            coords=coords, segment_distances_m=distances, segment_durations_s=durations
        )
    logger.info(
        "Per-segment timing unusable (%d/%d distances, %d/%d durations); "
        "falling back to proportional distribution.",
        len(distances), expected, len(durations), expected,
    )
    return RoutePath.from_coords_with_total_duration(coords, total_duration)


def _add_detour_candidates(
    origin: Coord,
    destination: Coord,
    candidates: list[RouteCandidate],
    *,
    want: int,
) -> list[RouteCandidate]:
    """Top up to `want` routes by forcing detours through offset via-points.

    Attempts are ordered cheapest-first and stop as soon as enough distinct
    routes exist, so the common case costs one extra request. A via-point can
    land in a lake, inside a national park or on the wrong side of a mountain
    range, so a single fixed offset is not enough to reliably produce a third
    option -- alternating sides and widening the offset is what makes three
    routes dependable.

    Detours rejected as too similar are kept in a pool rather than thrown away.
    If strict filtering leaves fewer than `want` routes, the most distinct
    pooled candidates fill the remaining slots under a relaxed threshold. On a
    short trip there may genuinely be only two sensible corridors, and a weak
    third option tells the driver more than a missing one.
    """
    accepted: list[RouteCandidate] = []
    for candidate in candidates:
        if _is_distinct(candidate, accepted):
            accepted.append(candidate)

    if len(accepted) >= want:
        return accepted

    direct_miles = haversine_miles(origin, destination)
    bearing = initial_bearing_degrees(origin, destination)

    attempts: list[tuple[float, float, float]] = []
    for fraction_of_trip in DETOUR_OFFSET_FRACTIONS:
        offset_miles = min(
            MAX_DETOUR_OFFSET_MILES,
            max(MIN_DETOUR_OFFSET_MILES, direct_miles * fraction_of_trip),
        )
        for along in DETOUR_ANCHOR_FRACTIONS:
            for side in (90.0, -90.0):
                attempts.append((along, side, offset_miles))

    pool: list[RouteCandidate] = []
    for attempt_number, (along, side, offset_miles) in enumerate(attempts, start=1):
        if len(accepted) >= want or attempt_number > MAX_DETOUR_ATTEMPTS:
            break
        anchor = destination_point(origin, bearing, direct_miles * along)
        via = destination_point(anchor, (bearing + side) % 360.0, offset_miles)
        try:
            detours = _fetch_osrm(origin, destination, want=1, via=via)
        except (RoutingError, UpstreamUnavailable) as exc:
            # An unroutable via-point is an expected outcome of synthesising
            # options, not a failure of the user's request.
            logger.info("Detour via %.3f,%.3f unusable: %s", via[0], via[1], exc)
            continue
        for detour in detours:
            detour.synthetic = True
            if _is_distinct(detour, accepted):
                accepted.append(detour)
                logger.info(
                    "Synthesised alternate corridor: %.0f mi via offset %.0f mi "
                    "at %.0f%% along the trip.",
                    detour.distance_miles, offset_miles, along * 100,
                )
            else:
                pool.append(detour)

    # Relaxed fill: take the most distinct leftovers, best first.
    while len(accepted) < want and pool:
        pool.sort(key=lambda candidate: _max_overlap(candidate, accepted))
        best = pool.pop(0)
        overlap = _max_overlap(best, accepted)
        if overlap > RELAXED_OVERLAP_THRESHOLD:
            break
        accepted.append(best)
        logger.info(
            "Added a partially overlapping alternate (%.0f%% shared) to reach "
            "%d route options.",
            overlap * 100, len(accepted),
        )

    if len(accepted) < want:
        logger.info(
            "Only %d distinct route(s) exist for this trip; returning those "
            "rather than padding with duplicates.",
            len(accepted),
        )
    return accepted


def _max_overlap(candidate: RouteCandidate, existing: list[RouteCandidate]) -> float:
    """Largest fractional overlap between `candidate` and any accepted route."""
    fingerprint = candidate.fingerprint()
    if not fingerprint:
        return 1.0
    worst = 0.0
    for other in existing:
        other_fingerprint = other.fingerprint()
        smaller = min(len(fingerprint), len(other_fingerprint)) or 1
        worst = max(worst, len(fingerprint & other_fingerprint) / smaller)
    return worst


def _is_distinct(
    candidate: RouteCandidate,
    existing: list[RouteCandidate],
    *,
    threshold: float = DUPLICATE_OVERLAP_THRESHOLD,
) -> bool:
    """True when `candidate` is not a near-duplicate of anything accepted."""
    if not candidate.fingerprint():
        return False
    return _max_overlap(candidate, existing) <= threshold


# --- Cache serialisation ---------------------------------------------------

def _serialise(candidates: list[RouteCandidate]) -> list[dict]:
    return [
        {
            "coords": c.path.coords,
            "distances": c.path.segment_distances_m,
            "durations": c.path.segment_durations_s,
            "provider": c.provider,
            "synthetic": c.synthetic,
            "via_roads": c.via_roads,
        }
        for c in candidates
    ]


def _deserialise(raw: list[dict]) -> list[RouteCandidate]:
    return [
        RouteCandidate(
            path=RoutePath(
                coords=[tuple(c) for c in item["coords"]],
                segment_distances_m=item["distances"],
                segment_durations_s=item["durations"],
            ),
            provider=item["provider"],
            synthetic=item["synthetic"],
            via_roads=item["via_roads"],
        )
        for item in raw
    ]
