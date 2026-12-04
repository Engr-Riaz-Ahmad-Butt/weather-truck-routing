"""HTTP layer. Thin on purpose: validate, delegate to services, serialise."""

from __future__ import annotations

import logging
import time

from django.conf import settings
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from routing.serializers import MAX_LOAD_LB, TripPlanRequestSerializer
from routing.services.planner import plan_trip
from routing.services.simulation import available_scenarios

logger = logging.getLogger(__name__)


class HealthView(APIView):
    """Liveness probe that also reports how the service is configured.

    On a free hosting tier the first request after a cold start takes most of a
    minute. The frontend polls this to tell "the server is waking up" apart
    from "the app is broken", which is the difference between a reviewer
    waiting and a reviewer closing the tab.
    """

    def get(self, request) -> Response:
        return Response(
            {
                "status": "ok",
                "routing_provider": settings.ROUTING_PROVIDER,
                "ors_key_configured": bool(settings.ORS_API_KEY),
                "sample_intervals_miles": list(settings.ALLOWED_SAMPLE_INTERVALS_MILES),
                "forecast_horizon_hours": settings.FORECAST_HORIZON_HOURS,
                "max_load_lb": MAX_LOAD_LB,
                "max_checkpoints_per_route": settings.MAX_CHECKPOINTS_PER_ROUTE,
            },
            status=status.HTTP_200_OK,
        )


class ScenariosView(APIView):
    """The simulated weather scenarios the planner accepts."""

    def get(self, request) -> Response:
        return Response({"scenarios": available_scenarios()}, status=status.HTTP_200_OK)


class PlanTripView(APIView):
    """Plan a trip: three scored routes, a recommendation, and a heatmap cube.

    Errors are not handled here. Every expected failure raises a
    `TruckRoutingError` subclass which the project's exception handler renders
    into one consistent envelope, so this method only describes the happy path.
    """

    def post(self, request) -> Response:
        serializer = TripPlanRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        started = time.monotonic()
        plan = plan_trip(
            origin_query=data["origin"],
            destination_query=data["destination"],
            departure=data["departure"],
            load_lb=data["load_lb"],
            interval_miles=float(data["interval_miles"]),
            route_count=data["route_count"],
            include_heatmap=data["include_heatmap"],
            simulate=data.get("simulate"),
        )
        elapsed_ms = (time.monotonic() - started) * 1000

        payload = plan.to_dict()
        payload["meta"] = {
            "elapsed_ms": round(elapsed_ms),
            "route_count": len(plan.routes),
            "checkpoint_count": sum(len(r.checkpoints) for r in plan.routes),
            "routing_provider": settings.ROUTING_PROVIDER,
        }
        logger.info(
            "Plan %s -> %s in %.0fms (%d routes)",
            data["origin"], data["destination"], elapsed_ms, len(plan.routes),
        )
        return Response(payload, status=status.HTTP_200_OK)
