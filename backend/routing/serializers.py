"""Request validation for the planning API.

Validation lives here rather than in the view so the error messages stay in one
place and read like advice. A driver who types a departure time in the past
should be told that, not handed a stack trace or a silently clamped forecast.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from django.conf import settings
from rest_framework import serializers

from routing.services.simulation import SCENARIOS

#: Heaviest plausible gross vehicle weight. The US interstate limit is 80,000 lb
#: and oversize permits go higher, so the cap is generous rather than strict --
#: its job is to reject typos like a load entered in kilograms or with an extra
#: digit, not to enforce transport law.
MAX_LOAD_LB = 250_000

#: How far in the past a departure may be. A small window is allowed because a
#: driver planning "leaving now" can easily submit a timestamp a few minutes
#: stale, and rejecting that would be obtuse.
PAST_DEPARTURE_GRACE = timedelta(hours=1)

MAX_DEPARTURE_DAYS_AHEAD = 14


class TripPlanRequestSerializer(serializers.Serializer):
    """The planning form."""

    origin = serializers.CharField(
        max_length=200,
        trim_whitespace=True,
        error_messages={"blank": "Enter a starting location."},
    )
    destination = serializers.CharField(
        max_length=200,
        trim_whitespace=True,
        error_messages={"blank": "Enter a destination."},
    )
    departure = serializers.DateTimeField(
        error_messages={
            "invalid": "Enter a valid departure date and time.",
            "required": "Enter a departure date and time.",
        }
    )
    load_lb = serializers.FloatField(
        min_value=0,
        max_value=MAX_LOAD_LB,
        error_messages={
            "max_value": f"A load above {MAX_LOAD_LB:,} lb looks like a typo. "
                         f"Enter the weight in pounds.",
            "min_value": "Load weight cannot be negative.",
            "required": "Enter the load weight in pounds.",
        },
    )
    interval_miles = serializers.ChoiceField(
        choices=[(value, f"{value} miles") for value in settings.ALLOWED_SAMPLE_INTERVALS_MILES],
        default=settings.ALLOWED_SAMPLE_INTERVALS_MILES[1],
        error_messages={
            "invalid_choice": "Checkpoint spacing must be "
            + " or ".join(str(v) for v in settings.ALLOWED_SAMPLE_INTERVALS_MILES)
            + " miles.",
        },
    )
    route_count = serializers.IntegerField(default=3, min_value=1, max_value=4)
    include_heatmap = serializers.BooleanField(default=True)
    simulate = serializers.ChoiceField(
        choices=[(key, key) for key in SCENARIOS] + [("none", "none")],
        required=False,
        allow_null=True,
        allow_blank=True,
        error_messages={
            "invalid_choice": "Unknown weather scenario. "
            "Call /api/scenarios/ for the available options.",
        },
    )

    def validate_origin(self, value: str) -> str:
        return self._require_meaningful(value, "starting location")

    def validate_destination(self, value: str) -> str:
        return self._require_meaningful(value, "destination")

    @staticmethod
    def _require_meaningful(value: str, label: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise serializers.ValidationError(
                f"That {label} is too short to look up. Try a city and state, "
                f"for example 'Omaha, NE'."
            )
        return cleaned

    def validate_departure(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)

        if value < now - PAST_DEPARTURE_GRACE:
            raise serializers.ValidationError(
                "That departure time has already passed. Weather forecasts only "
                "look forward, so choose a time from now on."
            )
        if value > now + timedelta(days=MAX_DEPARTURE_DAYS_AHEAD):
            raise serializers.ValidationError(
                f"Forecasts only reach about {MAX_DEPARTURE_DAYS_AHEAD} days ahead. "
                f"Choose an earlier departure time."
            )
        return value

    def validate(self, attrs: dict) -> dict:
        if attrs["origin"].casefold() == attrs["destination"].casefold():
            raise serializers.ValidationError(
                {"destination": "The destination must differ from the starting location."}
            )
        if attrs.get("simulate") in ("", "none"):
            attrs["simulate"] = None
        return attrs
