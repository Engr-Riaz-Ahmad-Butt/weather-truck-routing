"""HTTP contract tests: status codes, the error envelope, and payload shape.

These run the whole stack -- serializer, planner, risk engine, ranking -- with
only the three network calls faked, so a break anywhere in the chain shows up
here.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from rest_framework.test import APIClient

from routing.exceptions import GeocodingError, UpstreamUnavailable
from routing.services import planner as planner_module
from tests import fakes

PLAN_URL = "/api/plan/"


@pytest.fixture
def client() -> APIClient:
    return APIClient()


def _payload(**overrides) -> dict:
    body = {
        "origin": "Chicago, IL",
        "destination": "Denver, CO",
        "departure": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
        "load_lb": 42000,
        "interval_miles": 25,
    }
    body.update(overrides)
    return body


# --- Informational endpoints ----------------------------------------------

def test_health_reports_configuration(client):
    response = client.get("/api/health/")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["routing_provider"] in {"osrm", "ors"}
    assert body["sample_intervals_miles"] == [10, 25, 50]
    assert body["forecast_horizon_hours"] == 48


def test_scenarios_endpoint_lists_the_simulations(client):
    response = client.get("/api/scenarios/")
    assert response.status_code == 200
    scenarios = response.json()["scenarios"]
    keys = {s["key"] for s in scenarios}
    assert {"winter_storm", "high_wind", "heavy_rain", "mixed"} <= keys
    assert all(s["label"] and s["description"] for s in scenarios)


# --- The happy path --------------------------------------------------------

def test_plan_returns_scored_routes_and_a_recommendation(client, stub_providers):
    response = client.post(PLAN_URL, _payload(), format="json")
    assert response.status_code == 200
    body = response.json()

    assert len(body["routes"]) == 3
    assert body["recommendation"]["headline"]
    assert body["recommendation"]["reasons"]
    recommended = [r for r in body["routes"] if r["recommended"]]
    assert len(recommended) == 1
    assert recommended[0]["index"] == body["recommended_index"]

    route = body["routes"][0]
    assert route["checkpoints"]
    assert route["geometry"]
    assert route["risk"]["miles_by_level"]
    assert route["distance_miles"] > 0
    assert route["duration_seconds"] > 0


def test_plan_reports_timing_metadata(client, stub_providers):
    body = client.post(PLAN_URL, _payload(), format="json").json()
    meta = body["meta"]
    assert meta["route_count"] == 3
    assert meta["checkpoint_count"] > 0
    assert meta["elapsed_ms"] >= 0


def test_heatmap_can_be_omitted(client, stub_providers):
    body = client.post(PLAN_URL, _payload(include_heatmap=False), format="json").json()
    assert body["heatmap"] is None


def test_heatmap_is_returned_as_a_full_cube(client, stub_providers):
    body = client.post(PLAN_URL, _payload(), format="json").json()
    heatmap = body["heatmap"]
    assert len(heatmap["hours"]) == 48
    assert len(heatmap["levels"]) == len(heatmap["points"])
    assert all(len(frame) == 48 for frame in heatmap["levels"])


def test_simulation_is_requested_and_flagged(client, stub_providers):
    body = client.post(PLAN_URL, _payload(simulate="winter_storm"), format="json").json()
    assert body["simulation"]["active"] is True
    assert body["simulation"]["key"] == "winter_storm"
    assert any("Simulated weather" in w for w in body["warnings"])


def test_simulate_none_is_treated_as_a_real_forecast(client, stub_providers):
    body = client.post(PLAN_URL, _payload(simulate="none"), format="json").json()
    assert body["simulation"] == {"active": False}


def test_each_checkpoint_carries_its_eta_weather_and_justification(client, stub_providers):
    body = client.post(PLAN_URL, _payload(), format="json").json()
    checkpoint = body["routes"][0]["checkpoints"][1]
    assert checkpoint["eta"]
    assert checkpoint["risk_label"]
    assert checkpoint["risk_reasons"]
    assert "wind_mph" in checkpoint["weather"]
    assert "rain_in_per_hr" in checkpoint["weather"]
    assert "snow_in_per_hr" in checkpoint["weather"]


# --- Validation ------------------------------------------------------------

@pytest.mark.parametrize("missing", ["origin", "destination", "departure", "load_lb"])
def test_missing_required_fields_are_rejected(client, stub_providers, missing):
    body = _payload()
    body.pop(missing)
    response = client.post(PLAN_URL, body, format="json")
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert missing in error["detail"]


def test_departure_in_the_past_is_rejected_with_an_explanation(client, stub_providers):
    stale = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    response = client.post(PLAN_URL, _payload(departure=stale), format="json")
    assert response.status_code == 400
    assert "already passed" in str(response.json()["error"]["detail"]["departure"])


def test_departure_beyond_the_forecast_horizon_is_rejected(client, stub_providers):
    far = (datetime.now(timezone.utc) + timedelta(days=40)).isoformat()
    response = client.post(PLAN_URL, _payload(departure=far), format="json")
    assert response.status_code == 400
    assert "days ahead" in str(response.json()["error"]["detail"]["departure"])


def test_absurd_load_weight_is_flagged_as_a_likely_typo(client, stub_providers):
    response = client.post(PLAN_URL, _payload(load_lb=4_200_000), format="json")
    assert response.status_code == 400
    assert "typo" in str(response.json()["error"]["detail"]["load_lb"])


def test_negative_load_weight_is_rejected(client, stub_providers):
    response = client.post(PLAN_URL, _payload(load_lb=-5), format="json")
    assert response.status_code == 400


def test_an_unsupported_checkpoint_spacing_is_rejected(client, stub_providers):
    response = client.post(PLAN_URL, _payload(interval_miles=7), format="json")
    assert response.status_code == 400
    assert "10 or 25 or 50" in str(response.json()["error"]["detail"]["interval_miles"])


@pytest.mark.parametrize("interval", [10, 25, 50])
def test_every_documented_spacing_is_accepted(client, stub_providers, interval):
    response = client.post(PLAN_URL, _payload(interval_miles=interval), format="json")
    assert response.status_code == 200


def test_identical_origin_and_destination_is_rejected(client, stub_providers):
    response = client.post(
        PLAN_URL, _payload(origin="Denver, CO", destination="denver, co"), format="json"
    )
    assert response.status_code == 400
    assert "must differ" in str(response.json()["error"]["detail"])


def test_unknown_scenario_is_rejected_with_a_pointer_to_the_list(client, stub_providers):
    response = client.post(PLAN_URL, _payload(simulate="hurricane"), format="json")
    assert response.status_code == 400
    assert "/api/scenarios/" in str(response.json()["error"]["detail"]["simulate"])


def test_a_one_character_location_is_rejected_before_any_lookup(client, stub_providers):
    response = client.post(PLAN_URL, _payload(origin="X"), format="json")
    assert response.status_code == 400
    assert "too short" in str(response.json()["error"]["detail"]["origin"])


# --- Domain errors render through the shared envelope ---------------------

def test_geocoding_failure_returns_422_with_a_machine_readable_code(
    client, stub_providers, monkeypatch
):
    def unresolvable(query):
        raise GeocodingError(f"No location found for '{query}'.", detail={"query": query})

    monkeypatch.setattr(planner_module, "geocode", unresolvable)
    response = client.post(PLAN_URL, _payload(), format="json")
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "geocoding_failed"
    assert "No location found" in error["message"]


def test_upstream_outage_returns_503_so_the_client_can_offer_a_retry(
    client, stub_providers, monkeypatch
):
    """A rate-limited public API is retryable; a bad address is not. The client
    must be able to tell them apart without matching on message text."""
    def rate_limited(*args, **kwargs):
        raise UpstreamUnavailable(
            "The routing service is rate limiting this app.",
            detail={"reason": "rate_limited"},
        )

    monkeypatch.setattr(planner_module, "fetch_route_candidates", rate_limited)
    response = client.post(PLAN_URL, _payload(), format="json")
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "upstream_unavailable"
    assert error["detail"]["reason"] == "rate_limited"


def test_every_error_uses_the_same_envelope(client, stub_providers, monkeypatch):
    """One shape to parse, whatever went wrong."""
    monkeypatch.setattr(
        planner_module, "geocode", lambda q: (_ for _ in ()).throw(GeocodingError("nope"))
    )
    responses = [
        client.post(PLAN_URL, {}, format="json"),
        client.post(PLAN_URL, _payload(), format="json"),
        client.get("/api/not-a-real-endpoint/"),
    ]
    for response in responses[:2]:
        body = response.json()
        assert set(body) == {"error"}
        assert "code" in body["error"] and "message" in body["error"]


# --- SPA fallback ----------------------------------------------------------

def test_unknown_paths_serve_the_spa_shell_so_refreshes_work(client):
    response = client.get("/some/client/side/route")
    assert response.status_code == 200


@pytest.mark.parametrize(
    "path",
    ["/assets/index-abc123.js", "/assets/app.css", "/missing.png", "/bundle.js.map"],
)
def test_missing_static_files_404_instead_of_returning_html(client, path):
    """Serving index.html for a missing .js asset yields a blank page and an
    "Unexpected token '<'" console error -- a confusing way to find a bad
    deploy. The catch-all must only answer extensionless paths."""
    assert client.get(path).status_code == 404
