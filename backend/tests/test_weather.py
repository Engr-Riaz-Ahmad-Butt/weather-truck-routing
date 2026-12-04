"""Tests for forecast batching, hour selection and defensive parsing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from routing.exceptions import WeatherError
from routing.services import weather as weather_module
from routing.services.weather import (
    HourlyForecast,
    fetch_forecasts,
    forecast_days_needed,
)


def _forecast(start: datetime, hours: int = 72, **overrides) -> HourlyForecast:
    times = [start + timedelta(hours=h) for h in range(hours)]
    base = {
        "wind_mph": [10.0] * hours,
        "gust_mph": [15.0] * hours,
        "rain_in": [0.0] * hours,
        "snow_in": [0.0] * hours,
        "temperature_f": [40.0] * hours,
        "weather_code": [0] * hours,
    }
    base.update(overrides)
    return HourlyForecast(coord=(-87.63, 41.88), times=times, **base)


DAY_START = datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc)


# --- Hour selection --------------------------------------------------------

def test_sample_selects_the_nearest_hour():
    winds = [float(h) for h in range(72)]
    forecast = _forecast(DAY_START, wind_mph=winds)
    # 05:29 is nearer to 05:00; 05:31 is nearer to 06:00.
    assert forecast.sample_at(DAY_START + timedelta(hours=5, minutes=29)).wind_mph == 5.0
    assert forecast.sample_at(DAY_START + timedelta(hours=5, minutes=31)).wind_mph == 6.0
    assert forecast.sample_at(DAY_START + timedelta(hours=5, minutes=30)).wind_mph == 6.0


def test_sample_reports_when_it_had_to_clamp_outside_the_forecast():
    """Silently returning hour 0 for a request a week out would be a lie."""
    forecast = _forecast(DAY_START, hours=24)
    inside = forecast.sample_at(DAY_START + timedelta(hours=10))
    beyond = forecast.sample_at(DAY_START + timedelta(hours=400))
    before = forecast.sample_at(DAY_START - timedelta(hours=10))

    assert inside.clamped is False
    assert beyond.clamped is True
    assert beyond.valid_at == forecast.times[-1]
    assert before.clamped is True
    assert before.valid_at == forecast.times[0]


def test_naive_datetimes_are_treated_as_utc():
    forecast = _forecast(DAY_START)
    naive = datetime(2026, 12, 4, 6, 0)
    assert forecast.sample_at(naive).valid_at == DAY_START + timedelta(hours=6)


def test_series_from_produces_one_sample_per_hour():
    forecast = _forecast(DAY_START)
    series = forecast.series_from(DAY_START + timedelta(hours=2), 48)
    assert len(series) == 48
    assert series[0].valid_at == DAY_START + timedelta(hours=2)
    assert series[-1].valid_at == DAY_START + timedelta(hours=49)


def test_empty_time_series_is_an_error_not_a_crash():
    forecast = HourlyForecast(
        coord=(0.0, 0.0), times=[], wind_mph=[], gust_mph=[], rain_in=[],
        snow_in=[], temperature_f=[], weather_code=[],
    )
    with pytest.raises(WeatherError, match="no hours"):
        forecast.sample_at(DAY_START)


# --- Defensive parsing -----------------------------------------------------

def test_null_and_short_series_read_as_calm_rather_than_crashing():
    """Open-Meteo sends null for hours a model did not produce."""
    forecast = _forecast(DAY_START, wind_mph=[None, 12.0], rain_in=[])
    assert forecast.sample_at(DAY_START).wind_mph == 0.0
    assert forecast.sample_at(DAY_START + timedelta(hours=1)).wind_mph == 12.0
    assert forecast.sample_at(DAY_START + timedelta(hours=5)).wind_mph == 0.0
    assert forecast.sample_at(DAY_START).rain_in_per_hr == 0.0


# --- Forecast window sizing ------------------------------------------------

def test_forecast_days_covers_the_whole_trip():
    now = datetime.now(timezone.utc)
    assert forecast_days_needed(now, now + timedelta(hours=6)) >= 2
    assert forecast_days_needed(now + timedelta(days=4), now + timedelta(days=6)) >= 7


def test_forecast_days_is_capped_at_the_providers_limit():
    now = datetime.now(timezone.utc)
    assert forecast_days_needed(now, now + timedelta(days=90)) == 16


# --- Batching and deduplication -------------------------------------------

def _fake_payload(batch_size: int, hours: int = 72) -> list[dict]:
    times = [(DAY_START + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(hours)]
    return [
        {
            "hourly": {
                "time": times,
                "wind_speed_10m": [10.0] * hours,
                "wind_gusts_10m": [15.0] * hours,
                "rain": [0.0] * hours,
                "snowfall": [0.0] * hours,
                "temperature_2m": [40.0] * hours,
                "weather_code": [0] * hours,
            }
        }
        for _ in range(batch_size)
    ]


def test_nearby_coordinates_collapse_into_one_lookup(monkeypatch):
    """Weather models run at ~11 km, so sub-kilometre points are the same cell.

    This is what stops three overlapping route options paying three times for
    their shared leading miles.
    """
    requested: list[int] = []

    def fake_request(method, url, *, params=None, **kwargs):
        count = len(params["latitude"].split(","))
        requested.append(count)
        return _fake_payload(count)

    monkeypatch.setattr(weather_module, "request_json", fake_request)
    coords = [(-87.6298, 41.8781), (-87.6299, 41.8782), (-87.6301, 41.87805)]
    grid = fetch_forecasts(coords, start=DAY_START, end=DAY_START + timedelta(hours=10))

    assert requested == [1]
    assert len(grid) == 1
    # Every originally requested coordinate still resolves.
    for coord in coords:
        assert grid.for_coord(coord) is not None


def test_large_point_sets_are_split_into_batches(monkeypatch, settings):
    settings.WEATHER_BATCH_SIZE = 25
    batches: list[int] = []

    def fake_request(method, url, *, params=None, **kwargs):
        count = len(params["latitude"].split(","))
        batches.append(count)
        return _fake_payload(count)

    monkeypatch.setattr(weather_module, "request_json", fake_request)
    coords = [(-87.0 + i * 0.1, 41.0 + i * 0.05) for i in range(60)]
    grid = fetch_forecasts(coords, start=DAY_START, end=DAY_START + timedelta(hours=10))

    assert batches == [25, 25, 10]
    assert len(grid) == 60


def test_units_requested_match_the_risk_rule_units(monkeypatch):
    """mph and inches, so no conversion sits between provider and thresholds."""
    captured: dict = {}

    def fake_request(method, url, *, params=None, **kwargs):
        captured.update(params)
        return _fake_payload(1)

    monkeypatch.setattr(weather_module, "request_json", fake_request)
    fetch_forecasts([(-87.63, 41.88)], start=DAY_START, end=DAY_START + timedelta(hours=5))

    assert captured["wind_speed_unit"] == "mph"
    assert captured["precipitation_unit"] == "inch"
    assert captured["timezone"] == "UTC"

    requested = captured["hourly"].split(",")
    # rain and snowfall separately, never the combined precipitation field,
    # which would double-count melted snow against the rain thresholds.
    assert "rain" in requested
    assert "snowfall" in requested
    assert "precipitation" not in requested


def test_only_variables_the_app_uses_are_requested(monkeypatch):
    """The provider charges by locations x variables x days, so an unused
    variable is paid for at every checkpoint of every route. This guards
    against one creeping back in."""
    captured: dict = {}

    def fake_request(method, url, *, params=None, **kwargs):
        captured.update(params)
        return _fake_payload(1)

    monkeypatch.setattr(weather_module, "request_json", fake_request)
    fetch_forecasts([(-87.63, 41.88)], start=DAY_START, end=DAY_START + timedelta(hours=5))

    assert set(captured["hourly"].split(",")) == {
        "wind_speed_10m",
        "wind_gusts_10m",
        "rain",
        "snowfall",
        "temperature_2m",
    }


def test_mismatched_response_length_is_rejected(monkeypatch):
    monkeypatch.setattr(
        weather_module, "request_json", lambda *a, **k: _fake_payload(1)
    )
    coords = [(-87.0, 41.0), (-95.0, 40.0)]
    with pytest.raises(WeatherError, match="different number of locations"):
        fetch_forecasts(coords, start=DAY_START, end=DAY_START + timedelta(hours=5))


def test_provider_error_payload_surfaces_its_reason(monkeypatch):
    monkeypatch.setattr(
        weather_module,
        "request_json",
        lambda *a, **k: [{"error": True, "reason": "Parameter 'hourly' is invalid"}],
    )
    with pytest.raises(WeatherError, match="hourly"):
        fetch_forecasts([(-87.0, 41.0)], start=DAY_START, end=DAY_START + timedelta(hours=5))


def test_empty_coordinate_list_is_rejected():
    with pytest.raises(WeatherError, match="No locations"):
        fetch_forecasts([], start=DAY_START, end=DAY_START + timedelta(hours=5))


def test_forecasts_are_cached_across_calls(monkeypatch):
    calls = {"n": 0}

    def counting(method, url, *, params=None, **kwargs):
        calls["n"] += 1
        return _fake_payload(len(params["latitude"].split(",")))

    monkeypatch.setattr(weather_module, "request_json", counting)
    coords = [(-87.63, 41.88)]
    window = (DAY_START, DAY_START + timedelta(hours=10))
    fetch_forecasts(coords, start=window[0], end=window[1])
    fetch_forecasts(coords, start=window[0], end=window[1])
    assert calls["n"] == 1


def test_series_are_aligned_to_the_time_axis(monkeypatch):
    """Every variable must end up the same length as `times`.

    A provider can omit a variable, and this app can stop requesting one. Both
    leave a short or empty list that reads fine through the defensive getters
    but raises IndexError the moment anything assigns into it -- which is how
    dropping `weather_code` from the request broke the scenario overlay.
    """
    hours = 12
    times = [(DAY_START + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(hours)]

    def fake_request(method, url, *, params=None, **kwargs):
        return [{
            "hourly": {
                "time": times,
                "wind_speed_10m": [10.0] * hours,
                # Deliberately short, missing and null-filled.
                "wind_gusts_10m": [15.0, 16.0],
                "rain": [],
                "snowfall": [None] * hours,
                "temperature_2m": [40.0] * hours,
            }
        }]

    monkeypatch.setattr(weather_module, "request_json", fake_request)
    grid = fetch_forecasts([(-87.63, 41.88)], start=DAY_START, end=DAY_START + timedelta(hours=10))
    forecast = grid.for_coord((-87.63, 41.88))

    for name in ("wind_mph", "gust_mph", "rain_in", "snow_in", "temperature_f", "weather_code"):
        assert len(getattr(forecast, name)) == hours, name

    # And every index is writable, which is what the scenario overlay needs.
    for index in range(hours):
        forecast.weather_code[index] = 75
