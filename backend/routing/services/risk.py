"""
Weather risk classification for truck routing.

This module is the single source of truth for the risk rules in the spec.
It is intentionally free of I/O, Django and HTTP concerns so that every
threshold can be unit-tested directly.

Boundary convention
-------------------
The spec's table has overlapping edges (e.g. 0.25 in/hr appears in both the
"Moderate" and "High" rain columns). We resolve every band as
**lower-bound inclusive, upper-bound exclusive**, so 0.25 in/hr classifies as
High. The two exceptions are the "No Travel" cutoffs for rain (">1.00") and
snow (">3.0"), which the spec writes as *strictly* greater-than -- so exactly
1.00 in/hr of rain is Severe, not No Travel. Wind's No Travel cutoff is
written as ">=55", so exactly 55 mph is No Travel.

Each band therefore carries an explicit `upper_inclusive` flag rather than
relying on a single global rule, because the spec genuinely mixes the two.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum
from typing import Iterable, Sequence


class RiskLevel(IntEnum):
    """Ordered severity. IntEnum so `max()` and comparisons are meaningful."""

    LOW = 0
    MODERATE = 1
    HIGH = 2
    SEVERE = 3
    NO_TRAVEL = 4

    @property
    def label(self) -> str:
        return {
            RiskLevel.LOW: "Low",
            RiskLevel.MODERATE: "Moderate",
            RiskLevel.HIGH: "High",
            RiskLevel.SEVERE: "Severe",
            RiskLevel.NO_TRAVEL: "No Travel",
        }[self]

    @property
    def slug(self) -> str:
        return self.name.lower()


@dataclass(frozen=True)
class Band:
    """One row of a threshold column.

    A value belongs to this band when it is below `upper`, or equal to `upper`
    when `upper_inclusive` is set.
    """

    level: RiskLevel
    upper: float
    upper_inclusive: bool = False

    def contains(self, value: float) -> bool:
        if value < self.upper:
            return True
        return self.upper_inclusive and value == self.upper


# --- Threshold tables, transcribed directly from the spec -------------------

# Wind (mph): <25 Low | 25-34 Moderate | 35-44 High | 45-54 Severe | >=55 No Travel
WIND_BANDS: Sequence[Band] = (
    Band(RiskLevel.LOW, 25.0),
    Band(RiskLevel.MODERATE, 35.0),
    Band(RiskLevel.HIGH, 45.0),
    Band(RiskLevel.SEVERE, 55.0),
    Band(RiskLevel.NO_TRAVEL, math.inf, upper_inclusive=True),
)

# Rain (in/hr): <0.10 Low | 0.10-0.25 Moderate | 0.25-0.50 High
#               | 0.50-1.00 Severe | >1.00 No Travel
RAIN_BANDS: Sequence[Band] = (
    Band(RiskLevel.LOW, 0.10),
    Band(RiskLevel.MODERATE, 0.25),
    Band(RiskLevel.HIGH, 0.50),
    Band(RiskLevel.SEVERE, 1.00, upper_inclusive=True),
    Band(RiskLevel.NO_TRAVEL, math.inf, upper_inclusive=True),
)

# Snow (in/hr): <0.5 Low | 0.5-1.0 Moderate | 1.0-2.0 High
#               | 2.0-3.0 Severe | >3.0 No Travel
SNOW_BANDS: Sequence[Band] = (
    Band(RiskLevel.LOW, 0.5),
    Band(RiskLevel.MODERATE, 1.0),
    Band(RiskLevel.HIGH, 2.0),
    Band(RiskLevel.SEVERE, 3.0, upper_inclusive=True),
    Band(RiskLevel.NO_TRAVEL, math.inf, upper_inclusive=True),
)

# --- Load rules ------------------------------------------------------------

#: Wind at or above this is No Travel regardless of what the truck is hauling.
WIND_ABSOLUTE_NO_TRAVEL_MPH = 55.0
#: 45-54 mph wind becomes No Travel above this load.
WIND_45_54_NO_TRAVEL_ABOVE_LB = 30_000.0
#: 35-44 mph wind becomes Severe above this load.
WIND_35_44_SEVERE_ABOVE_LB = 40_000.0


def classify(value: float, bands: Iterable[Band]) -> RiskLevel:
    """Return the risk level for `value` against a threshold column.

    Negative or missing readings are treated as zero: a sensor returning -0.01
    in/hr of rain is calm weather, not an error worth failing a trip over.
    """
    if value is None or math.isnan(value):
        value = 0.0
    value = max(0.0, float(value))
    for band in bands:
        if band.contains(value):
            return band.level
    return RiskLevel.NO_TRAVEL  # unreachable: last band is unbounded


def classify_wind(mph: float) -> RiskLevel:
    return classify(mph, WIND_BANDS)


def classify_rain(in_per_hr: float) -> RiskLevel:
    return classify(in_per_hr, RAIN_BANDS)


def classify_snow(in_per_hr: float) -> RiskLevel:
    return classify(in_per_hr, SNOW_BANDS)


@dataclass(frozen=True)
class RiskAssessment:
    """The full, explainable result of scoring one checkpoint."""

    level: RiskLevel
    wind_level: RiskLevel
    rain_level: RiskLevel
    snow_level: RiskLevel
    #: Level from the weather table alone, before load rules.
    weather_level: RiskLevel
    #: Which input drove the final level: "wind", "rain", "snow" or "load".
    driver: str
    #: Human-readable justification, suitable for display in the UI.
    reasons: tuple[str, ...]

    @property
    def is_no_travel(self) -> bool:
        return self.level is RiskLevel.NO_TRAVEL


def assess(
    *,
    wind_mph: float,
    rain_in_per_hr: float,
    snow_in_per_hr: float,
    load_lb: float,
) -> RiskAssessment:
    """Score one checkpoint.

    The weather level is the **worst** of the three conditions (they compound
    rather than average -- 50 mph wind is dangerous whether or not it is also
    raining). Load rules are then applied as escalations on top, and can only
    raise the level, never lower it.
    """
    wind_level = classify_wind(wind_mph)
    rain_level = classify_rain(rain_in_per_hr)
    snow_level = classify_snow(snow_in_per_hr)

    weather_level = max(wind_level, rain_level, snow_level)
    level = weather_level
    reasons: list[str] = []
    driver_candidates = {
        "wind": wind_level,
        "rain": rain_level,
        "snow": snow_level,
    }
    driver = max(driver_candidates, key=lambda k: driver_candidates[k])

    wind = max(0.0, float(wind_mph or 0.0))
    load = max(0.0, float(load_lb or 0.0))

    # Load rule 1: >=55 mph is No Travel for any load.
    if wind >= WIND_ABSOLUTE_NO_TRAVEL_MPH:
        if RiskLevel.NO_TRAVEL > level:
            driver = "load"
        level = max(level, RiskLevel.NO_TRAVEL)
        reasons.append(
            f"Wind {wind:.0f} mph is at or above the {WIND_ABSOLUTE_NO_TRAVEL_MPH:.0f} mph "
            f"No Travel limit, which applies to any load."
        )
    # Load rule 2: 45-54 mph with more than 30,000 lb is No Travel.
    elif wind >= 45.0 and load > WIND_45_54_NO_TRAVEL_ABOVE_LB:
        if RiskLevel.NO_TRAVEL > level:
            driver = "load"
        level = max(level, RiskLevel.NO_TRAVEL)
        reasons.append(
            f"Wind {wind:.0f} mph with a {load:,.0f} lb load exceeds the "
            f"{WIND_45_54_NO_TRAVEL_ABOVE_LB:,.0f} lb limit for 45-54 mph winds -> No Travel."
        )
    # Load rule 3: 35-44 mph with more than 40,000 lb is Severe.
    elif wind >= 35.0 and load > WIND_35_44_SEVERE_ABOVE_LB:
        if RiskLevel.SEVERE > level:
            driver = "load"
        level = max(level, RiskLevel.SEVERE)
        reasons.append(
            f"Wind {wind:.0f} mph with a {load:,.0f} lb load exceeds the "
            f"{WIND_35_44_SEVERE_ABOVE_LB:,.0f} lb limit for 35-44 mph winds -> Severe."
        )

    # Describe whichever weather condition set the baseline.
    if weather_level > RiskLevel.LOW:
        descriptions = {
            "wind": f"Wind {wind:.0f} mph",
            "rain": f"Rain {max(0.0, float(rain_in_per_hr or 0.0)):.2f} in/hr",
            "snow": f"Snow {max(0.0, float(snow_in_per_hr or 0.0)):.2f} in/hr",
        }
        worst_weather = max(driver_candidates, key=lambda k: driver_candidates[k])
        reasons.insert(
            0,
            f"{descriptions[worst_weather]} classifies as "
            f"{driver_candidates[worst_weather].label}.",
        )
    elif not reasons:
        reasons.append("All conditions within Low thresholds.")

    return RiskAssessment(
        level=level,
        wind_level=wind_level,
        rain_level=rain_level,
        snow_level=snow_level,
        weather_level=weather_level,
        driver=driver,
        reasons=tuple(reasons),
    )
