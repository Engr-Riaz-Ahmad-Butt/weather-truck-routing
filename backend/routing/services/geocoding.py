"""Turn a typed place name into coordinates, using Nominatim (no API key).

Nominatim throttles or blocks some shared cloud IP ranges (Render's included),
so when it is unavailable the lookup falls back to Photon, a keyless geocoder
built on the same OpenStreetMap data. Photon results are reshaped into
Nominatim's format so ranking and naming stay in one place.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

from routing.exceptions import GeocodingError, UpstreamUnavailable
from routing.services.http_client import RateLimiter, cache_key, request_json

logger = logging.getLogger(__name__)

#: Nominatim asks for <= 1 request/second.
_limiter = RateLimiter(min_interval_seconds=1.05)

#: Address fields to try, most specific first, when naming a place.
_LOCALITY_FIELDS = (
    "city",
    "town",
    "village",
    "hamlet",
    "municipality",
    "suburb",
    "county",
)


@dataclass(frozen=True)
class Place:
    """A resolved location."""

    query: str
    name: str
    longitude: float
    latitude: float

    @property
    def coord(self) -> tuple[float, float]:
        """GeoJSON order: (lon, lat)."""
        return (self.longitude, self.latitude)

    def to_dict(self) -> dict:
        return {
            "query": self.query,
            "name": self.name,
            "longitude": self.longitude,
            "latitude": self.latitude,
        }


def _short_name(result: dict, fallback: str) -> str:
    """Compose a clean "City, State, Country" label.

    Nominatim's `display_name` is a full postal hierarchy -- "Chicago, South
    Chicago Township, Cook County, Illinois, United States" -- which is too
    noisy for a route card. The structured address fields give a label a driver
    would actually recognise.
    """
    address = result.get("address") or {}
    parts: list[str] = []

    primary = (result.get("name") or "").strip()
    if primary:
        parts.append(primary)
    else:
        for field in _LOCALITY_FIELDS:
            value = (address.get(field) or "").strip()
            if value:
                parts.append(value)
                break

    state = (address.get("state") or address.get("province") or "").strip()
    if state and state not in parts:
        parts.append(state)

    country = (address.get("country") or "").strip()
    if country and country not in parts:
        parts.append(country)

    if parts:
        return ", ".join(parts)
    display = (result.get("display_name") or "").strip()
    return display or fallback


def geocode(query: str) -> Place:
    """Resolve a free-text place name to a single best match.

    Results are cached for a day: place names do not move, and the cache is
    what keeps repeat planning well inside Nominatim's rate limit.
    """
    cleaned = (query or "").strip()
    if not cleaned:
        raise GeocodingError("Please enter a location.")
    if len(cleaned) < 2:
        raise GeocodingError(
            f"'{cleaned}' is too short to look up.", detail={"query": cleaned}
        )

    key = cache_key("geocode", cleaned.lower())
    cached = cache.get(key)
    if cached is not None:
        return Place(**cached)

    try:
        payload = _search_nominatim(cleaned)
    except UpstreamUnavailable as exc:
        logger.warning("Nominatim unavailable (%s); falling back to Photon", exc.message)
        payload = _search_photon(cleaned)

    if not isinstance(payload, list) or not payload:
        raise GeocodingError(
            f"No location found for '{cleaned}'. Try adding a state or country, "
            f"for example 'Springfield, IL'.",
            detail={"query": cleaned},
        )

    best = _best_result(payload)
    try:
        place = Place(
            query=cleaned,
            name=_short_name(best, cleaned),
            longitude=float(best["lon"]),
            latitude=float(best["lat"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise GeocodingError(
            f"The geocoding service returned an unusable result for '{cleaned}'.",
            detail={"query": cleaned},
        ) from exc

    cache.set(key, place.__dict__, settings.GEOCODE_CACHE_SECONDS)
    return place


def _search_nominatim(query: str) -> list:
    _limiter.wait()
    return request_json(
        "GET",
        settings.NOMINATIM_BASE_URL,
        params={
            "q": query,
            "format": "jsonv2",
            "limit": 5,
            "addressdetails": 1,
        },
        headers={"User-Agent": settings.GEOCODER_USER_AGENT},
        service="geocoding service",
    )


def _search_photon(query: str) -> list:
    """Query Photon and return its hits in Nominatim's result shape."""
    payload = request_json(
        "GET",
        settings.PHOTON_BASE_URL,
        params={"q": query, "limit": 5, "lang": "en"},
        headers={"User-Agent": settings.GEOCODER_USER_AGENT},
        service="geocoding service",
    )
    features = payload.get("features") if isinstance(payload, dict) else None
    results: list[dict] = []
    for index, feature in enumerate(features or []):
        props = feature.get("properties") or {}
        coords = (feature.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            continue
        results.append({
            "name": props.get("name") or "",
            "lon": coords[0],
            "lat": coords[1],
            "category": props.get("osm_key") or "",
            "type": props.get("osm_value") or "",
            # Photon lists hits best-first but has no score; keep its order.
            "importance": 1.0 - index * 0.01,
            "address": {
                "city": props.get("city") or "",
                "state": props.get("state") or "",
                "country": props.get("country") or "",
            },
        })
    return results


def _best_result(results: list[dict]) -> dict:
    """Prefer a populated place over a road, building or administrative area.

    Searching "Denver, CO" can return a highway junction or a county boundary
    above the city itself. For trip planning the settlement is almost always
    what the driver meant, so settlements are ranked first and Nominatim's own
    importance score breaks ties within a rank.
    """
    preferred_classes = {"place", "boundary"}
    preferred_types = {
        "city", "town", "village", "hamlet", "municipality",
        "administrative", "suburb",
    }

    def score(result: dict) -> tuple:
        category = (result.get("category") or result.get("class") or "").lower()
        place_type = (result.get("type") or "").lower()
        rank = 0
        if category == "place" and place_type in preferred_types:
            rank = 2
        elif category in preferred_classes or place_type in preferred_types:
            rank = 1
        try:
            importance = float(result.get("importance") or 0.0)
        except (TypeError, ValueError):
            importance = 0.0
        return (rank, importance)

    return max(results, key=score)
