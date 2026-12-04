"""Shared fixtures.

The cache is cleared around every test because caching is deliberately
load-bearing in this app: without this, a cached route from one test would
silently satisfy the next and hide a real failure.
"""

from __future__ import annotations

import pytest
from django.core.cache import cache

from routing.services import planner as planner_module
from tests import fakes


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def stub_providers(monkeypatch):
    """Replace geocoding, routing and weather with deterministic fakes.

    Returns the weather stub so a test can assert how often it was called or
    swap in different conditions.
    """
    weather = fakes.FakeWeather()
    monkeypatch.setattr(planner_module, "geocode", fakes.fake_geocode)
    monkeypatch.setattr(planner_module, "fetch_route_candidates", fakes.fake_routes)
    monkeypatch.setattr(planner_module, "fetch_forecasts", weather)
    return weather
