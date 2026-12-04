"""Weather fallback: MET Norway when Open-Meteo is unavailable."""

from datetime import datetime, timedelta, timezone

import pytest
from django.core.cache import cache

from routing.exceptions import UpstreamUnavailable
from routing.services import weather

T0 = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


def _entry(when, temp_c, wind_ms, precip_mm, *, six_hour=False, gust_ms=None):
    details = {"air_temperature": temp_c, "wind_speed": wind_ms}
    if gust_ms is not None:
        details["wind_speed_of_gust"] = gust_ms
    window = "next_6_hours" if six_hour else "next_1_hours"
    return {
        "time": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data": {"instant": {"details": details}, window: {"details": {"precipitation_amount": precip_mm}}},
    }


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def test_met_record_resamples_to_hourly_and_splits_rain_and_snow():
    series = [
        _entry(T0, 5.0, 10.0, 2.54, gust_ms=20.0),
        _entry(T0 + timedelta(hours=1), -2.0, 4.0, 1.0),
        _entry(T0 + timedelta(hours=2), -1.0, 3.0, 6.0, six_hour=True),
        _entry(T0 + timedelta(hours=8), 1.0, 2.0, 0.0, six_hour=True),
    ]
    record = weather.met_to_record(series)

    assert len(record["times"]) == 9  # hourly from T0 to T0+8h
    assert record["rain_in"][0] == pytest.approx(0.1)
    assert record["snow_in"][0] == 0.0
    assert record["gust_mph"][0] == pytest.approx(44.74, abs=0.01)
    # Below freezing: snow, no rain. Missing gust falls back to mean wind.
    assert record["rain_in"][1] == 0.0
    assert record["snow_in"][1] == pytest.approx(0.2756, abs=1e-3)
    assert record["gust_mph"][1] == record["wind_mph"][1]
    # A 6-hour block is held for each hour with its precipitation spread evenly.
    assert record["snow_in"][2] == record["snow_in"][7] == pytest.approx(0.2756, abs=1e-3)
    assert record["temperature_f"][8] == pytest.approx(33.8)


def test_fetch_forecasts_falls_back_to_met_norway(monkeypatch, settings):
    urls = []

    def fake_request_json(method, url, **kwargs):
        urls.append(url)
        if url == settings.OPEN_METEO_BASE_URL:
            raise UpstreamUnavailable("quota", detail={"reason": "rate_limited"})
        return {"properties": {"timeseries": [_entry(T0, -3.0, 15.0, 2.0)]}}

    monkeypatch.setattr(weather, "request_json", fake_request_json)
    coords = [(-104.98, 39.74), (-104.97, 39.75), (-100.0, 40.0)]
    grid = weather.fetch_forecasts(coords, start=T0, end=T0 + timedelta(hours=6))

    # Two nearby points share one 0.25-degree cell, so only two MET calls.
    assert urls.count(settings.MET_NORWAY_BASE_URL) == 2
    sample = grid.for_coord(coords[0]).sample_at(T0)
    assert sample.snow_in_per_hr > 0 and sample.rain_in_per_hr == 0
    assert sample.wind_mph == pytest.approx(33.55, abs=0.01)
