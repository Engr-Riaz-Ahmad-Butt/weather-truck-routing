"""Integration tests for the planner, with the providers stubbed out.

Geocoding, routing and weather are replaced with deterministic fakes (see
tests/fakes.py) so these tests assert the orchestration -- ETA propagation,
load handling, warnings, heatmap shape, scenario overlay -- rather than
third-party behaviour.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from routing.exceptions import ForecastHorizonExceeded
from routing.services import planner as planner_module
from routing.services.planner import plan_trip
from routing.services.risk import RiskLevel
from tests.fakes import DEPARTURE, FakeWeather


def _plan(**overrides):
    kwargs = dict(
        origin_query="Chicago, IL",
        destination_query="Denver, CO",
        departure=DEPARTURE,
        load_lb=20_000,
        interval_miles=25.0,
    )
    kwargs.update(overrides)
    return plan_trip(**kwargs)


# --- Shape and wiring ------------------------------------------------------

def test_plan_scores_every_route_and_picks_one(stub_providers):
    plan = _plan()
    assert len(plan.routes) == 3
    assert 0 <= plan.recommended_index < 3
    assert plan.headline
    assert plan.reasons
    for route in plan.routes:
        assert route.checkpoints
        assert route.summary.total_miles == pytest.approx(route.distance_miles, rel=0.01)


def test_all_routes_and_the_corridor_share_one_forecast_fetch(stub_providers):
    """The forecast call is the slow part; three routes must not cost three fetches."""
    _plan()
    assert stub_providers.calls == 1
    # Checkpoints from all three routes plus the heatmap corridor, together.
    assert stub_providers.last_point_count > 100


def test_checkpoint_etas_derive_from_cumulative_driving_time(stub_providers):
    plan = _plan()
    route = plan.routes[0]
    assert route.checkpoints[0].eta == DEPARTURE
    for checkpoint in route.checkpoints:
        expected = DEPARTURE + timedelta(seconds=checkpoint.elapsed_seconds)
        assert checkpoint.eta == expected
    etas = [c.eta for c in route.checkpoints]
    assert etas == sorted(etas)


def test_checkpoints_cover_the_route_from_origin_to_destination(stub_providers):
    plan = _plan()
    for route in plan.routes:
        assert route.checkpoints[0].distance_miles == pytest.approx(0.0)
        assert route.checkpoints[-1].distance_miles == pytest.approx(
            route.distance_miles, rel=0.01
        )
        assert sum(c.segment_miles for c in route.checkpoints) == pytest.approx(
            route.distance_miles, rel=0.01
        )


# --- Load weight actually reaches the risk engine -------------------------

def test_load_weight_changes_the_verdict_for_identical_weather(stub_providers, monkeypatch):
    """40 mph wind is High for a light truck and Severe for a heavy one."""
    monkeypatch.setattr(planner_module, "fetch_forecasts", FakeWeather(wind=40.0))

    light = _plan(load_lb=20_000)
    heavy = _plan(load_lb=45_000)

    assert light.routes[0].summary.worst_level is RiskLevel.HIGH
    assert heavy.routes[0].summary.worst_level is RiskLevel.SEVERE
    assert heavy.routes[0].summary.severe_miles > 0
    assert light.routes[0].summary.severe_miles == 0


def test_no_travel_conditions_mark_every_route_undrivable(stub_providers, monkeypatch):
    monkeypatch.setattr(planner_module, "fetch_forecasts", FakeWeather(wind=60.0))
    plan = _plan()
    assert all(not r.summary.is_drivable for r in plan.routes)
    assert "No Travel" in plan.headline


# --- Warnings --------------------------------------------------------------

def test_widened_checkpoint_spacing_is_reported_not_hidden(stub_providers, settings):
    settings.MAX_CHECKPOINTS_PER_ROUTE = 12
    plan = _plan(interval_miles=10.0)
    assert any("instead of" in w for w in plan.warnings)
    assert all(len(r.checkpoints) <= 12 for r in plan.routes)


def test_departure_beyond_the_forecast_horizon_is_rejected(stub_providers):
    far = datetime.now(timezone.utc) + timedelta(days=30)
    with pytest.raises(ForecastHorizonExceeded, match="forecast"):
        _plan(departure=far)


# --- Heatmap ---------------------------------------------------------------

def test_heatmap_is_a_full_48_hour_cube(stub_providers, settings):
    plan = _plan()
    heatmap = plan.heatmap
    assert heatmap is not None
    assert len(heatmap.hours) == settings.FORECAST_HORIZON_HOURS
    assert len(heatmap.levels) == len(heatmap.points)
    assert all(len(frame) == settings.FORECAST_HORIZON_HOURS for frame in heatmap.levels)
    assert all(len(frame) == settings.FORECAST_HORIZON_HOURS for frame in heatmap.wind)


def test_heatmap_starts_on_the_departure_hour(stub_providers):
    plan = _plan(departure=DEPARTURE + timedelta(minutes=37))
    assert plan.heatmap.hours[0] == DEPARTURE


def test_heatmap_can_be_skipped_for_a_lighter_response(stub_providers):
    plan = _plan(include_heatmap=False)
    assert plan.heatmap is None
    assert plan.to_dict()["heatmap"] is None


def test_heatmap_levels_account_for_load(stub_providers, monkeypatch):
    monkeypatch.setattr(planner_module, "fetch_forecasts", FakeWeather(wind=48.0))
    light = _plan(load_lb=10_000).heatmap
    heavy = _plan(load_lb=50_000).heatmap
    # 45-54 mph is Severe under 30,000 lb and No Travel above it.
    assert max(max(f) for f in light.levels) == int(RiskLevel.SEVERE)
    assert max(max(f) for f in heavy.levels) == int(RiskLevel.NO_TRAVEL)


# --- Simulated weather -----------------------------------------------------

def test_real_forecast_is_not_flagged_as_simulated(stub_providers):
    plan = _plan()
    assert plan.scenario is None
    assert plan.to_dict()["simulation"] == {"active": False}


def test_scenario_is_flagged_prominently_and_warned_about(stub_providers):
    plan = _plan(simulate="winter_storm")
    assert plan.scenario is not None
    payload = plan.to_dict()["simulation"]
    assert payload["active"] is True
    assert payload["key"] == "winter_storm"
    assert any("Simulated weather is active" in w for w in plan.warnings)


def test_scenario_raises_risk_above_the_calm_baseline(stub_providers):
    calm = _plan()
    storm = _plan(simulate="winter_storm")
    assert storm.routes[0].summary.average_risk > calm.routes[0].summary.average_risk
    assert storm.routes[0].summary.worst_level > calm.routes[0].summary.worst_level


def test_scenario_never_lowers_genuinely_bad_real_weather(stub_providers, monkeypatch):
    """Overlay combines with max(), so a real storm is never softened."""
    monkeypatch.setattr(planner_module, "fetch_forecasts", FakeWeather(wind=58.0))
    plan = _plan(simulate="heavy_rain")
    assert plan.routes[0].summary.worst_level is RiskLevel.NO_TRAVEL


def test_unknown_scenario_name_is_ignored_rather_than_failing(stub_providers):
    plan = _plan(simulate="not_a_scenario")
    assert plan.scenario is None


# --- Serialisation contract ----------------------------------------------

def test_payload_contains_everything_the_ui_renders(stub_providers):
    payload = _plan(simulate="mixed").to_dict()

    for key in (
        "origin", "destination", "departure", "load_lb", "recommended_index",
        "recommendation", "routes", "heatmap", "warnings", "simulation",
    ):
        assert key in payload, key

    route = payload["routes"][0]
    for key in (
        "index", "name", "tags", "recommended", "distance_miles", "duration_seconds",
        "geometry", "risk", "checkpoints", "via_roads",
    ):
        assert key in route, key

    checkpoint = route["checkpoints"][0]
    for key in (
        "latitude", "longitude", "distance_miles", "eta", "risk_level",
        "risk_label", "risk_reasons", "weather",
    ):
        assert key in checkpoint, key

    assert payload["routes"][payload["recommended_index"]]["recommended"] is True
    assert sum(1 for r in payload["routes"] if r["recommended"]) == 1


def test_geometry_is_simplified_for_transport(stub_providers):
    plan = _plan()
    route = plan.routes[0]
    sent = plan.to_dict()["routes"][0]["geometry"]
    assert len(sent) <= len(route.candidate.path.coords)
    # Endpoints must survive simplification or the line would not reach the pins.
    assert sent[0] == pytest.approx(
        [round(route.candidate.path.coords[0][0], 5), round(route.candidate.path.coords[0][1], 5)]
    )


def test_route_tags_describe_the_option_set(stub_providers):
    plan = _plan()
    all_tags = [tag for route in plan.routes for tag in route.tags]
    assert "Fastest" in all_tags
    assert "Alternate corridor" in all_tags  # the synthetic third candidate


def test_scenario_survives_variables_the_provider_did_not_return(stub_providers, monkeypatch):
    """Regression: the scenario overlay writes into every hourly series.

    When `weather_code` stopped being requested its list became empty, and the
    overlay raised IndexError on the first assignment -- a 500 on a real plan
    that no mocked test caught, because the fake populated every field.
    """
    class SparseWeather(FakeWeather):
        def __call__(self, coords, *, start, end):
            grid = super().__call__(coords, start=start, end=end)
            for key in grid.coords():
                forecast = grid.for_coord(key)
                forecast.weather_code.clear()
                del forecast.gust_mph[2:]
            return grid

    monkeypatch.setattr(planner_module, "fetch_forecasts", SparseWeather())
    plan = _plan(simulate="winter_storm")
    assert plan.scenario is not None
    assert plan.routes[0].checkpoints
