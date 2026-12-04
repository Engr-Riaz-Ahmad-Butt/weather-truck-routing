"""Turn a typed place name into coordinates, using Nominatim (no API key)."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

from routing.exceptions import GeocodingError
from routing.services.http_client import RateLimiter, cache_key, request_json

logger = logging.getLogger(__name__)

#: Nominatim asks for <= 1 request/second.
_limiter = RateLimiter(min_interval_seconds=1.05)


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

    _limiter.wait()
    payload = request_json(
        "GET",
        settings.NOMINATIM_BASE_URL,
        params={
            "q": cleaned,
            "format": "jsonv2",
            "limit": 1,
            "addressdetails": 0,
        },
        headers={"User-Agent": settings.GEOCODER_USER_AGENT},
        service="geocoding service",
    )

    if not isinstance(payload, list) or not payload:
        raise GeocodingError(
            f"No location found for '{cleaned}'. Try adding a state or country, "
            f"for example 'Springfield, IL'.",
            detail={"query": cleaned},
        )

    best = payload[0]
    try:
        place = Place(
            query=cleaned,
            name=best.get("display_name") or cleaned,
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
