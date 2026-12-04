"""Domain errors and a single, predictable error shape for the API.

Every failure the client can encounter is funnelled into one JSON envelope:

    {"error": {"code": "geocoding_failed", "message": "...", "detail": {...}}}

This matters more than usual here because the app depends on three free
third-party services, any of which can rate-limit or time out mid-request. The
frontend needs to tell "you typed a town that doesn't exist" apart from "the
public OSRM server is busy, try again" -- the former is the user's problem to
fix, the latter is not.
"""

from __future__ import annotations

import logging

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)


class TruckRoutingError(Exception):
    """Base class for every expected, explainable failure."""

    code = "error"
    http_status = status.HTTP_400_BAD_REQUEST
    message = "Something went wrong."

    def __init__(self, message: str | None = None, *, detail: dict | None = None):
        self.message = message or self.message
        self.detail = detail or {}
        super().__init__(self.message)

    def to_payload(self) -> dict:
        payload: dict = {"code": self.code, "message": self.message}
        if self.detail:
            payload["detail"] = self.detail
        return {"error": payload}


class GeocodingError(TruckRoutingError):
    code = "geocoding_failed"
    http_status = status.HTTP_422_UNPROCESSABLE_ENTITY
    message = "Could not find that location."


class RoutingError(TruckRoutingError):
    code = "routing_failed"
    http_status = status.HTTP_422_UNPROCESSABLE_ENTITY
    message = "Could not build a driving route between those points."


class WeatherError(TruckRoutingError):
    code = "weather_failed"
    http_status = status.HTTP_502_BAD_GATEWAY
    message = "Could not retrieve the weather forecast."


class UpstreamUnavailable(TruckRoutingError):
    """A third-party service timed out, rate-limited us, or returned 5xx."""

    code = "upstream_unavailable"
    http_status = status.HTTP_503_SERVICE_UNAVAILABLE
    message = "A map or weather service is temporarily unavailable. Please retry."


class ForecastHorizonExceeded(TruckRoutingError):
    code = "forecast_horizon_exceeded"
    http_status = status.HTTP_422_UNPROCESSABLE_ENTITY
    message = (
        "That departure time is beyond the available forecast horizon. "
        "Choose a departure within the next 14 days."
    )


def api_exception_handler(exc, context):
    """DRF exception handler that renders `TruckRoutingError` consistently."""
    if isinstance(exc, TruckRoutingError):
        logger.warning("%s: %s detail=%s", exc.code, exc.message, exc.detail)
        return Response(exc.to_payload(), status=exc.http_status)

    response = drf_exception_handler(exc, context)
    if response is not None:
        # Wrap DRF's own validation/404 payloads in the same envelope so the
        # client only ever parses one shape.
        return Response(
            {
                "error": {
                    "code": "invalid_request",
                    "message": "The request could not be processed.",
                    "detail": response.data,
                }
            },
            status=response.status_code,
        )

    logger.exception("Unhandled error in %s", context.get("view"))
    return Response(
        {
            "error": {
                "code": "internal_error",
                "message": "An unexpected server error occurred.",
            }
        },
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
