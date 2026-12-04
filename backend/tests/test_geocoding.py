"""Geocoder fallback: Nominatim first, Photon when Nominatim is unavailable."""

import pytest
from django.core.cache import cache

from routing.exceptions import UpstreamUnavailable
from routing.services import geocoding

PHOTON_DENVER = {
    "type": "FeatureCollection",
    "features": [
        {
            "properties": {"name": "Denver International Airport", "osm_key": "aeroway",
                           "osm_value": "aerodrome", "state": "Colorado", "country": "United States"},
            "geometry": {"type": "Point", "coordinates": [-104.67, 39.85]},
        },
        {
            "properties": {"name": "Denver", "osm_key": "place", "osm_value": "city",
                           "state": "Colorado", "country": "United States"},
            "geometry": {"type": "Point", "coordinates": [-104.98, 39.74]},
        },
    ],
}


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def test_falls_back_to_photon_when_nominatim_is_unavailable(monkeypatch, settings):
    calls = []

    def fake_request_json(method, url, **kwargs):
        calls.append(url)
        if url == settings.NOMINATIM_BASE_URL:
            raise UpstreamUnavailable("blocked", detail={"status": 629})
        return PHOTON_DENVER

    monkeypatch.setattr(geocoding, "request_json", fake_request_json)
    monkeypatch.setattr(geocoding._limiter, "wait", lambda: None)

    place = geocoding.geocode("Denver, CO")

    assert calls == [settings.NOMINATIM_BASE_URL, settings.PHOTON_BASE_URL]
    assert place.name == "Denver, Colorado, United States"
    assert place.coord == (-104.98, 39.74)


def test_photon_failure_still_surfaces_as_upstream_error(monkeypatch):
    def always_down(method, url, **kwargs):
        raise UpstreamUnavailable("down")

    monkeypatch.setattr(geocoding, "request_json", always_down)
    monkeypatch.setattr(geocoding._limiter, "wait", lambda: None)

    with pytest.raises(UpstreamUnavailable):
        geocoding.geocode("Denver, CO")
