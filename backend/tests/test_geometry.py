"""Tests for distance, checkpoint sampling, ETA interpolation and simplification."""

from __future__ import annotations

import math

import pytest

from routing.services.geometry import (
    METERS_PER_MILE,
    RoutePath,
    corridor_points,
    destination_point,
    haversine_miles,
    initial_bearing_degrees,
    simplify,
)

CHICAGO = (-87.6298, 41.8781)
DENVER = (-104.9903, 39.7392)


def _straight_path(
    segment_miles: list[float], segment_seconds: list[float], start=CHICAGO
) -> RoutePath:
    """A due-east path whose segment lengths and timings are exactly specified."""
    coords = [start]
    for miles in segment_miles:
        coords.append(destination_point(coords[-1], 90.0, miles))
    return RoutePath(
        coords=coords,
        segment_distances_m=[m * METERS_PER_MILE for m in segment_miles],
        segment_durations_s=list(segment_seconds),
    )


# --- Distance primitives ---------------------------------------------------

def test_haversine_matches_known_distance():
    """Chicago to Denver is ~918 statute miles great-circle."""
    assert haversine_miles(CHICAGO, DENVER) == pytest.approx(918.2, abs=1.5)


def test_haversine_is_symmetric_and_zero_on_identity():
    assert haversine_miles(CHICAGO, DENVER) == pytest.approx(haversine_miles(DENVER, CHICAGO))
    assert haversine_miles(CHICAGO, CHICAGO) == pytest.approx(0.0, abs=1e-9)


def test_destination_point_round_trips():
    target = destination_point(CHICAGO, 90.0, 100.0)
    assert haversine_miles(CHICAGO, target) == pytest.approx(100.0, abs=0.01)
    assert initial_bearing_degrees(CHICAGO, target) == pytest.approx(90.0, abs=0.1)


# --- RoutePath construction ------------------------------------------------

def test_route_path_rejects_mismatched_segment_arrays():
    with pytest.raises(ValueError, match="segment distances"):
        RoutePath(coords=[CHICAGO, DENVER], segment_distances_m=[1.0, 2.0], segment_durations_s=[1.0])


def test_route_path_rejects_degenerate_polyline():
    with pytest.raises(ValueError, match="at least two"):
        RoutePath(coords=[CHICAGO], segment_distances_m=[], segment_durations_s=[])


def test_totals_accumulate_from_segments():
    path = _straight_path([10.0, 10.0, 10.0], [600.0, 600.0, 600.0])
    assert path.total_miles == pytest.approx(30.0, abs=0.01)
    assert path.total_seconds == pytest.approx(1800.0)


# --- Checkpoint sampling ---------------------------------------------------

def test_checkpoints_land_on_exact_interval_multiples():
    path = _straight_path([10.0] * 4, [600.0] * 4)
    points, effective = path.sample_checkpoints(10.0)
    assert effective == pytest.approx(10.0)
    assert [round(p.distance_miles, 2) for p in points] == [0.0, 10.0, 20.0, 30.0, 40.0]


def test_origin_and_destination_are_always_sampled():
    """Departure conditions and arrival conditions both matter to the driver."""
    path = _straight_path([10.0] * 4, [600.0] * 4)
    points, _ = path.sample_checkpoints(25.0)
    assert points[0].distance_miles == pytest.approx(0.0)
    assert points[-1].distance_miles == pytest.approx(path.total_miles, abs=0.01)


def test_segment_miles_sum_to_the_full_route_length():
    """The invariant that makes 'miles at Severe risk' well defined.

    Each checkpoint owns the road from itself to the next, so no mile of the
    trip is double-counted or left unattributed.
    """
    for interval in (10.0, 25.0, 50.0, 7.0):
        path = _straight_path([12.0] * 9, [700.0] * 9)
        points, _ = path.sample_checkpoints(interval)
        assert sum(p.segment_miles for p in points) == pytest.approx(path.total_miles, abs=1e-6)


def test_final_checkpoint_owns_no_distance():
    path = _straight_path([10.0] * 4, [600.0] * 4)
    points, _ = path.sample_checkpoints(10.0)
    assert points[-1].segment_miles == pytest.approx(0.0)


def test_eta_follows_actual_segment_timing_not_average_speed():
    """The reason per-segment duration is carried through the whole pipeline.

    Two slow 10-mile segments (1 hour each) then two fast ones (10 min each).
    Halfway by distance is 86% of the way through by time. A constant-speed
    model would put the 20-mile checkpoint at 3,500s and read the wrong hour
    out of the forecast.
    """
    path = _straight_path([10.0] * 4, [3600.0, 3600.0, 600.0, 600.0])
    points, _ = path.sample_checkpoints(10.0)
    elapsed = [round(p.elapsed_seconds) for p in points]
    assert elapsed == [0, 3600, 7200, 7800, 8400]

    naive_midpoint = path.total_seconds / 2
    assert points[2].elapsed_seconds > naive_midpoint * 1.7


def test_eta_interpolates_within_a_segment():
    path = _straight_path([10.0, 10.0], [3600.0, 600.0])
    points, _ = path.sample_checkpoints(5.0)
    by_distance = {round(p.distance_miles): p.elapsed_seconds for p in points}
    assert by_distance[5] == pytest.approx(1800.0, abs=1.0)   # mid slow segment
    assert by_distance[15] == pytest.approx(3900.0, abs=1.0)  # mid fast segment


def test_spacing_widens_rather_than_truncating_a_long_route():
    """A 2,000-mile trip at 10-mile spacing must not request 200 forecasts."""
    path = _straight_path([20.0] * 100, [1200.0] * 100)
    points, effective = path.sample_checkpoints(10.0, max_points=50)
    assert len(points) <= 50
    assert effective > 10.0
    # The route is still covered end to end despite the widened spacing.
    assert points[-1].distance_miles == pytest.approx(path.total_miles, abs=0.01)
    assert sum(p.segment_miles for p in points) == pytest.approx(path.total_miles, abs=1e-6)


def test_interval_must_be_positive():
    path = _straight_path([10.0], [600.0])
    with pytest.raises(ValueError, match="must be positive"):
        path.sample_checkpoints(0.0)


def test_constant_speed_fallback_builds_a_usable_path():
    coords = [CHICAGO, destination_point(CHICAGO, 90.0, 60.0)]
    path = RoutePath.from_coords_with_total_duration(coords, 3600.0)
    assert path.total_miles == pytest.approx(60.0, abs=0.1)
    assert path.total_seconds == pytest.approx(3600.0)


# --- Simplification --------------------------------------------------------

def test_simplify_preserves_endpoints_and_reduces_vertices():
    # A gently noisy straight line: most vertices carry no shape information.
    coords = []
    for i in range(400):
        base = destination_point(CHICAGO, 90.0, i * 0.5)
        jitter = 0.0005 * math.sin(i / 3.0)
        coords.append((base[0], base[1] + jitter))

    reduced = simplify(coords, tolerance_miles=0.35)
    assert len(reduced) < len(coords) / 4
    assert reduced[0] == coords[0]
    assert reduced[-1] == coords[-1]


def test_simplify_keeps_genuine_corners():
    """A right-angle dogleg must survive simplification."""
    corner = destination_point(CHICAGO, 90.0, 50.0)
    far = destination_point(corner, 0.0, 50.0)
    coords = [CHICAGO, corner, far]
    assert simplify(coords, tolerance_miles=0.35) == coords


def test_simplify_is_a_noop_for_short_inputs():
    assert simplify([CHICAGO, DENVER]) == [CHICAGO, DENVER]


# --- Heatmap corridor ------------------------------------------------------

def test_corridor_points_spread_laterally_around_the_route():
    coords = [destination_point(CHICAGO, 90.0, i * 10.0) for i in range(30)]
    grid = corridor_points(
        coords, along_spacing_miles=50.0, half_width_miles=40.0, lateral_steps=2
    )
    assert len(grid) > 0
    # The widest points sit roughly a corridor half-width off the line.
    worst = max(min(haversine_miles(p, c) for c in coords) for p in grid)
    assert 30.0 <= worst <= 50.0


def test_corridor_points_respect_the_point_budget():
    coords = [destination_point(CHICAGO, 90.0, i * 5.0) for i in range(400)]
    grid = corridor_points(coords, along_spacing_miles=5.0, max_points=120)
    assert len(grid) <= 120
