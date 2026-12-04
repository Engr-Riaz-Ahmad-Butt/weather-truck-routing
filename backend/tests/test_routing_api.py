"""Tests for provider adaptation, duplicate rejection and detour synthesis.

The HTTP boundary is mocked so these run offline and deterministically. What
is under test is the adaptation logic -- the part that would silently corrupt
every downstream ETA if it got segment alignment wrong.
"""

from __future__ import annotations

import pytest

from routing.exceptions import RoutingError
from routing.services import routing_api
from routing.services.geometry import METERS_PER_MILE, destination_point, haversine_miles
from routing.services.routing_api import (
    RouteCandidate,
    _build_path,
    _is_distinct,
    _ors_segment_timings,
    fetch_route_candidates,
)

CHICAGO = (-87.6298, 41.8781)
DENVER = (-104.9903, 39.7392)


def _line(start, bearing, count, step_miles):
    coords = [start]
    for _ in range(count - 1):
        coords.append(destination_point(coords[-1], bearing, step_miles))
    return coords


def _osrm_route(coords, *, seconds_per_segment=600.0, roads=("I 80",)):
    n = len(coords) - 1
    distances = [haversine_miles(coords[i], coords[i + 1]) * METERS_PER_MILE for i in range(n)]
    return {
        "geometry": {"coordinates": [list(c) for c in coords]},
        "distance": sum(distances),
        "duration": seconds_per_segment * n,
        "legs": [
            {
                "annotation": {
                    "distance": distances,
                    "duration": [seconds_per_segment] * n,
                },
                "steps": [
                    {"ref": road, "name": road, "distance": sum(distances) / len(roads)}
                    for road in roads
                ],
            }
        ],
    }


# --- Provider adaptation ---------------------------------------------------

def test_build_path_uses_per_segment_data_when_aligned():
    coords = _line(CHICAGO, 90.0, 5, 10.0)
    distances = [10.0 * METERS_PER_MILE] * 4
    durations = [600.0, 1200.0, 600.0, 600.0]
    path = _build_path(coords, distances, durations, total_duration=3000.0)
    assert path.segment_durations_s == durations
    assert path.total_seconds == pytest.approx(3000.0)


def test_build_path_falls_back_when_provider_data_is_misaligned():
    """A truncated annotation array must not corrupt every ETA silently."""
    coords = _line(CHICAGO, 90.0, 5, 10.0)
    path = _build_path(coords, [1.0, 2.0], [3.0], total_duration=3600.0)
    assert path.total_seconds == pytest.approx(3600.0)
    assert len(path.segment_durations_s) == len(coords) - 1


def test_ors_step_expansion_preserves_speed_differences():
    """A slow city step and a fast motorway step must not be averaged together."""
    coords = _line(CHICAGO, 90.0, 5, 10.0)
    properties = {
        "summary": {"duration": 5400.0, "distance": 40.0},
        "segments": [
            {
                "steps": [
                    # First 20 miles take an hour; the next 20 take 30 minutes.
                    {"duration": 3600.0, "distance": 20.0, "way_points": [0, 2], "name": "Main St"},
                    {"duration": 1800.0, "distance": 20.0, "way_points": [2, 4], "name": "I 80"},
                ]
            }
        ],
    }
    distances, durations = _ors_segment_timings(coords, properties)
    assert len(durations) == 4
    assert sum(durations) == pytest.approx(5400.0, rel=1e-6)
    assert sum(durations[:2]) == pytest.approx(3600.0, rel=1e-6)
    assert sum(durations[2:]) == pytest.approx(1800.0, rel=1e-6)


def test_ors_expansion_assigns_leftover_time_to_unclaimed_segments():
    coords = _line(CHICAGO, 90.0, 5, 10.0)
    properties = {
        "summary": {"duration": 4000.0},
        "segments": [{"steps": [{"duration": 3000.0, "distance": 30.0, "way_points": [0, 3]}]}],
    }
    _, durations = _ors_segment_timings(coords, properties)
    assert sum(durations) == pytest.approx(4000.0, rel=1e-6)
    assert durations[3] == pytest.approx(1000.0, rel=1e-6)


def test_major_road_extraction_splits_concurrent_route_refs():
    """OSRM reports concurrent designations as 'I 80; I 90'."""
    route = _osrm_route(_line(CHICAGO, 90.0, 3, 10.0), roads=("I 80; I 90",))
    assert routing_api._major_roads_from_osrm(route) == ["I 80"]


# --- Duplicate rejection ---------------------------------------------------

def test_near_identical_routes_are_rejected_as_duplicates():
    coords = _line(CHICAGO, 90.0, 60, 5.0)
    first = RouteCandidate(path=_candidate_path(coords), provider="osrm")
    # Same corridor, nudged by ~100m: one interchange apart, not an option.
    nudged = [(lon + 0.001, lat) for lon, lat in coords]
    second = RouteCandidate(path=_candidate_path(nudged), provider="osrm")
    assert _is_distinct(first, []) is True
    assert _is_distinct(second, [first]) is False


def test_genuinely_different_corridors_are_kept():
    north = _line(CHICAGO, 270.0, 60, 5.0)
    south = _line(destination_point(CHICAGO, 180.0, 90.0), 270.0, 60, 5.0)
    a = RouteCandidate(path=_candidate_path(north), provider="osrm")
    b = RouteCandidate(path=_candidate_path(south), provider="osrm")
    assert _is_distinct(b, [a]) is True


def _candidate_path(coords):
    n = len(coords) - 1
    distances = [haversine_miles(coords[i], coords[i + 1]) * METERS_PER_MILE for i in range(n)]
    return routing_api.RoutePath(
        coords=coords, segment_distances_m=distances, segment_durations_s=[600.0] * n
    )


# --- End-to-end through a mocked provider ---------------------------------

def test_candidates_are_returned_fastest_first_and_capped(monkeypatch):
    slow = _osrm_route(_line(CHICAGO, 270.0, 40, 10.0), seconds_per_segment=1200.0)
    fast = _osrm_route(_line(destination_point(CHICAGO, 180.0, 120.0), 270.0, 40, 10.0),
                       seconds_per_segment=400.0)
    monkeypatch.setattr(
        routing_api, "request_json", lambda *a, **k: {"code": "Ok", "routes": [slow, fast]}
    )
    candidates = fetch_route_candidates(CHICAGO, DENVER, want=3)
    assert [round(c.duration_seconds) for c in candidates] == sorted(
        round(c.duration_seconds) for c in candidates
    )
    assert candidates[0].duration_seconds < candidates[1].duration_seconds


def test_detours_are_synthesised_when_the_provider_offers_too_few(monkeypatch):
    """The reason this layer exists: OSRM returns 2 routes for many trips."""
    calls: list[dict] = []

    def fake_request(method, url, *, params=None, **kwargs):
        calls.append({"params": params or {}})
        # The first call asks for alternatives; later calls are via-point detours.
        if (params or {}).get("alternatives") != "false":
            return {"code": "Ok", "routes": [_osrm_route(_line(CHICAGO, 270.0, 40, 10.0))]}
        index = len(calls)
        bearing = 265.0 if index == 2 else 275.0
        start = destination_point(CHICAGO, 180.0 if index == 2 else 0.0, 110.0)
        return {"code": "Ok", "routes": [_osrm_route(_line(start, bearing, 40, 10.0))]}

    monkeypatch.setattr(routing_api, "request_json", fake_request)
    candidates = fetch_route_candidates(CHICAGO, DENVER, want=3)

    assert len(candidates) == 3
    assert any(c.synthetic for c in candidates)
    assert sum(1 for c in calls if c["params"].get("alternatives") == "false") >= 1


def test_unroutable_detour_is_skipped_not_fatal(monkeypatch):
    """A via-point can land in a lake. That must not fail the whole request."""
    def fake_request(method, url, *, params=None, **kwargs):
        if (params or {}).get("alternatives") == "false":
            return {"code": "NoSegment"}
        return {"code": "Ok", "routes": [_osrm_route(_line(CHICAGO, 270.0, 40, 10.0))]}

    monkeypatch.setattr(routing_api, "request_json", fake_request)
    candidates = fetch_route_candidates(CHICAGO, DENVER, want=3)
    assert len(candidates) == 1  # the real route survives


def test_no_route_surfaces_an_actionable_message(monkeypatch):
    monkeypatch.setattr(routing_api, "request_json", lambda *a, **k: {"code": "NoRoute"})
    with pytest.raises(RoutingError, match="No road route exists"):
        fetch_route_candidates(CHICAGO, DENVER, want=3)


def test_identical_origin_and_destination_is_rejected_before_any_http_call(monkeypatch):
    def explode(*args, **kwargs):  # pragma: no cover
        raise AssertionError("should not call the routing provider")

    monkeypatch.setattr(routing_api, "request_json", explode)
    with pytest.raises(RoutingError, match="same place"):
        fetch_route_candidates(CHICAGO, CHICAGO, want=3)


def test_results_are_cached_so_a_repeat_plan_makes_no_http_call(monkeypatch):
    route = _osrm_route(_line(CHICAGO, 270.0, 40, 10.0))
    call_count = {"n": 0}

    def counting(*args, **kwargs):
        call_count["n"] += 1
        return {"code": "Ok", "routes": [route]}

    monkeypatch.setattr(routing_api, "request_json", counting)
    fetch_route_candidates(CHICAGO, DENVER, want=1)
    first = call_count["n"]
    fetch_route_candidates(CHICAGO, DENVER, want=1)
    assert call_count["n"] == first
