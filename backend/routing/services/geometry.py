"""Great-circle geometry, checkpoint sampling and polyline simplification.

The central idea here is `RoutePath`: a provider-agnostic polyline that carries
a distance **and a duration** for every segment between consecutive vertices.
Routing providers differ in how they expose timing (OSRM returns per-coordinate
annotations, OpenRouteService returns per-step totals), so each provider adapts
its response into this one shape and everything downstream works identically.

Carrying per-segment duration rather than a single average speed is what makes
the ETAs honest. A route that spends 40 miles crawling through Chicago and then
400 miles at highway speed cannot be sampled correctly by dividing total time
by total distance -- the truck reaches the 50-mile checkpoint far later than a
linear model predicts, and it is the *arrival time* that decides which hour of
the forecast applies.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

METERS_PER_MILE = 1609.344
EARTH_RADIUS_MILES = 3958.7613

#: A coordinate in GeoJSON order: (longitude, latitude).
Coord = tuple[float, float]


def haversine_miles(a: Coord, b: Coord) -> float:
    """Great-circle distance between two (lon, lat) points, in miles."""
    lon1, lat1 = math.radians(a[0]), math.radians(a[1])
    lon2, lat2 = math.radians(b[0]), math.radians(b[1])
    dlon, dlat = lon2 - lon1, lat2 - lat1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(min(1.0, h)))


def initial_bearing_degrees(a: Coord, b: Coord) -> float:
    """Forward azimuth from `a` to `b`, in degrees clockwise from north."""
    lon1, lat1 = math.radians(a[0]), math.radians(a[1])
    lon2, lat2 = math.radians(b[0]), math.radians(b[1])
    dlon = lon2 - lon1
    y = math.sin(dlon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def destination_point(origin: Coord, bearing_degrees: float, distance_miles: float) -> Coord:
    """Point reached by travelling `distance_miles` from `origin` on a bearing."""
    angular = distance_miles / EARTH_RADIUS_MILES
    bearing = math.radians(bearing_degrees)
    lon1, lat1 = math.radians(origin[0]), math.radians(origin[1])
    lat2 = math.asin(
        math.sin(lat1) * math.cos(angular) + math.cos(lat1) * math.sin(angular) * math.cos(bearing)
    )
    lon2 = lon1 + math.atan2(
        math.sin(bearing) * math.sin(angular) * math.cos(lat1),
        math.cos(angular) - math.sin(lat1) * math.sin(lat2),
    )
    return (((math.degrees(lon2) + 540.0) % 360.0) - 180.0, math.degrees(lat2))


def interpolate(a: Coord, b: Coord, fraction: float) -> Coord:
    """Linear interpolation between two nearby points.

    Over the sub-mile spacing between consecutive route vertices the error
    versus proper great-circle interpolation is centimetres, which is far below
    the resolution of any weather model.
    """
    f = min(1.0, max(0.0, fraction))
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)


@dataclass(frozen=True)
class SampledPoint:
    """One checkpoint along a route."""

    coord: Coord
    #: Distance from the route origin, in miles.
    distance_miles: float
    #: Driving time from the route origin, in seconds.
    elapsed_seconds: float
    #: Length of road this checkpoint is responsible for, in miles. Each
    #: checkpoint owns the stretch from itself to the next one, so these sum to
    #: the full route length and let point samples be converted into
    #: "miles at Severe risk".
    segment_miles: float


@dataclass
class RoutePath:
    """A polyline with per-segment distance and duration.

    `segment_distances_m[i]` and `segment_durations_s[i]` describe travel from
    `coords[i]` to `coords[i + 1]`, so both lists are one shorter than `coords`.
    """

    coords: list[Coord]
    segment_distances_m: list[float]
    segment_durations_s: list[float]
    _cum_miles: list[float] = field(default_factory=list, repr=False)
    _cum_seconds: list[float] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        if len(self.coords) < 2:
            raise ValueError("A route needs at least two coordinates.")
        expected = len(self.coords) - 1
        if len(self.segment_distances_m) != expected:
            raise ValueError(
                f"Expected {expected} segment distances, got {len(self.segment_distances_m)}."
            )
        if len(self.segment_durations_s) != expected:
            raise ValueError(
                f"Expected {expected} segment durations, got {len(self.segment_durations_s)}."
            )

        cum_miles, cum_seconds = [0.0], [0.0]
        for dist_m, dur_s in zip(self.segment_distances_m, self.segment_durations_s):
            cum_miles.append(cum_miles[-1] + max(0.0, dist_m) / METERS_PER_MILE)
            cum_seconds.append(cum_seconds[-1] + max(0.0, dur_s))
        self._cum_miles = cum_miles
        self._cum_seconds = cum_seconds

    @property
    def total_miles(self) -> float:
        return self._cum_miles[-1]

    @property
    def total_seconds(self) -> float:
        return self._cum_seconds[-1]

    @classmethod
    def from_coords_with_total_duration(
        cls, coords: Sequence[Coord], total_seconds: float
    ) -> RoutePath:
        """Build a path when only a route total duration is known.

        Fallback for providers that give no per-segment timing: time is spread
        in proportion to distance, i.e. a constant-speed assumption. Used only
        when better data is unavailable.
        """
        pts = [(float(c[0]), float(c[1])) for c in coords]
        distances = [haversine_miles(pts[i], pts[i + 1]) * METERS_PER_MILE for i in range(len(pts) - 1)]
        total_m = sum(distances) or 1.0
        durations = [total_seconds * (d / total_m) for d in distances]
        return cls(coords=pts, segment_distances_m=distances, segment_durations_s=durations)

    def _locate(self, target_miles: float) -> tuple[Coord, float]:
        """Interpolate the position and elapsed time at a distance along the route."""
        if target_miles <= 0:
            return self.coords[0], 0.0
        if target_miles >= self.total_miles:
            return self.coords[-1], self.total_seconds

        # Binary search for the segment containing the target distance.
        lo, hi = 0, len(self._cum_miles) - 1
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if self._cum_miles[mid] <= target_miles:
                lo = mid
            else:
                hi = mid

        span_miles = self._cum_miles[lo + 1] - self._cum_miles[lo]
        fraction = (target_miles - self._cum_miles[lo]) / span_miles if span_miles > 0 else 0.0
        coord = interpolate(self.coords[lo], self.coords[lo + 1], fraction)
        span_seconds = self._cum_seconds[lo + 1] - self._cum_seconds[lo]
        return coord, self._cum_seconds[lo] + span_seconds * fraction

    def sample_checkpoints(
        self, interval_miles: float, *, max_points: int = 150
    ) -> tuple[list[SampledPoint], float]:
        """Place a checkpoint every `interval_miles`, plus origin and destination.

        Returns the checkpoints and the interval actually used. A 2,000-mile
        trip at 10-mile spacing would need 200 forecast points and 200 map
        markers; rather than refuse or silently truncate the route, the spacing
        is widened just enough to fit `max_points` and the effective value is
        returned so the UI can say so plainly.
        """
        if interval_miles <= 0:
            raise ValueError("interval_miles must be positive.")

        total = self.total_miles
        effective = float(interval_miles)
        # +1 because the origin occupies a slot.
        if total / effective + 1 > max_points:
            effective = math.ceil(total / (max_points - 1) * 10) / 10

        marks: list[float] = []
        distance = 0.0
        while distance < total:
            marks.append(distance)
            distance += effective
        # Always finish at the destination so the arrival forecast is included.
        if not marks or abs(marks[-1] - total) > 1e-6:
            marks.append(total)

        points: list[SampledPoint] = []
        for index, mark in enumerate(marks):
            coord, elapsed = self._locate(mark)
            next_mark = marks[index + 1] if index + 1 < len(marks) else total
            points.append(
                SampledPoint(
                    coord=coord,
                    distance_miles=mark,
                    elapsed_seconds=elapsed,
                    segment_miles=max(0.0, next_mark - mark),
                )
            )
        return points, effective


def simplify(coords: Sequence[Coord], tolerance_miles: float = 0.35) -> list[Coord]:
    """Ramer-Douglas-Peucker simplification for map display.

    A 1,000-mile OSRM route arrives as ~9,000 coordinates. Rendering that for
    three routes at once is wasteful when the viewport cannot resolve it, so the
    browser gets a simplified line while all distance and ETA maths stays on the
    full-resolution path server-side.

    Implemented with an explicit stack: recursion on 10,000 points risks
    blowing the interpreter's limit.
    """
    n = len(coords)
    if n <= 2 or tolerance_miles <= 0:
        return [tuple(c) for c in coords]

    keep = [False] * n
    keep[0] = keep[n - 1] = True
    stack: list[tuple[int, int]] = [(0, n - 1)]

    while stack:
        start, end = stack.pop()
        if end <= start + 1:
            continue
        farthest_index, farthest_distance = -1, 0.0
        for i in range(start + 1, end):
            d = _perpendicular_distance_miles(coords[i], coords[start], coords[end])
            if d > farthest_distance:
                farthest_index, farthest_distance = i, d
        if farthest_distance > tolerance_miles and farthest_index != -1:
            keep[farthest_index] = True
            stack.append((start, farthest_index))
            stack.append((farthest_index, end))

    return [tuple(coords[i]) for i in range(n) if keep[i]]


def _perpendicular_distance_miles(point: Coord, start: Coord, end: Coord) -> float:
    """Distance from `point` to the segment start-end, in miles.

    Longitude degrees are scaled by cos(latitude) so the planar approximation
    holds at any latitude.
    """
    lat_scale = math.cos(math.radians(point[1])) or 1e-9
    miles_per_degree = EARTH_RADIUS_MILES * math.pi / 180.0

    px = point[0] * lat_scale * miles_per_degree
    py = point[1] * miles_per_degree
    ax = start[0] * lat_scale * miles_per_degree
    ay = start[1] * miles_per_degree
    bx = end[0] * lat_scale * miles_per_degree
    by = end[1] * miles_per_degree

    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def corridor_points(
    coords: Sequence[Coord],
    *,
    along_spacing_miles: float = 30.0,
    half_width_miles: float = 45.0,
    lateral_steps: int = 2,
    max_points: int = 300,
) -> list[Coord]:
    """Build a grid of sample points covering the corridor around a route.

    The heatmap is a property of the *corridor*, not of the route line: a
    driver needs to see the storm sitting 30 miles north of the highway, since
    that is what will be on top of them in three hours. Points are therefore
    laid out along the route and offset perpendicular to the direction of
    travel, `lateral_steps` to each side.
    """
    path = [(float(c[0]), float(c[1])) for c in coords]
    if len(path) < 2:
        return path

    spine = _points_every(path, along_spacing_miles, max_points=max_points // (2 * lateral_steps + 1))
    offsets = [
        half_width_miles * step / lateral_steps
        for step in range(-lateral_steps, lateral_steps + 1)
    ]

    grid: list[Coord] = []
    for index, point in enumerate(spine):
        ahead = spine[min(index + 1, len(spine) - 1)]
        behind = spine[max(index - 1, 0)]
        bearing = initial_bearing_degrees(behind, ahead) if behind != ahead else 0.0
        for offset in offsets:
            if offset == 0:
                grid.append(point)
            else:
                perpendicular = (bearing + (90.0 if offset > 0 else -90.0)) % 360.0
                grid.append(destination_point(point, perpendicular, abs(offset)))
    return grid[:max_points]


def _points_every(path: Sequence[Coord], spacing_miles: float, *, max_points: int) -> list[Coord]:
    """Walk a polyline, emitting a point every `spacing_miles`."""
    cumulative = [0.0]
    for i in range(len(path) - 1):
        cumulative.append(cumulative[-1] + haversine_miles(path[i], path[i + 1]))
    total = cumulative[-1]
    if total <= 0:
        return [path[0]]

    spacing = max(spacing_miles, total / max(1, max_points - 1))
    out: list[Coord] = []
    target, seg = 0.0, 0
    while target <= total and len(out) < max_points:
        while seg < len(cumulative) - 2 and cumulative[seg + 1] < target:
            seg += 1
        span = cumulative[seg + 1] - cumulative[seg]
        fraction = (target - cumulative[seg]) / span if span > 0 else 0.0
        out.append(interpolate(path[seg], path[seg + 1], fraction))
        target += spacing
    if out and haversine_miles(out[-1], path[-1]) > spacing / 2:
        out.append(tuple(path[-1]))
    return out
