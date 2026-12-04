"""HTTP layer. Thin on purpose: parse, delegate to services, serialise."""

from __future__ import annotations

from django.conf import settings
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView


class HealthView(APIView):
    """Liveness probe that also reports which providers are configured.

    Useful on a free hosting tier where the first request after a cold start is
    slow: the frontend pings this to know when the server is awake.
    """

    def get(self, request) -> Response:
        return Response(
            {
                "status": "ok",
                "routing_provider": settings.ROUTING_PROVIDER,
                "ors_key_configured": bool(settings.ORS_API_KEY),
                "sample_intervals_miles": list(settings.ALLOWED_SAMPLE_INTERVALS_MILES),
                "forecast_horizon_hours": settings.FORECAST_HORIZON_HOURS,
            },
            status=status.HTTP_200_OK,
        )
