"""Threshold-by-threshold verification of the risk rules.

The spec's table is the contract, so these tests walk each column one value at
a time, including both sides of every boundary. The boundary cases are the
whole point: an off-by-one here silently mislabels dangerous weather as
drivable.
"""

from __future__ import annotations

import pytest

from routing.services.risk import (
    RiskLevel,
    assess,
    classify_rain,
    classify_snow,
    classify_wind,
)

L, M, H, S, NT = (
    RiskLevel.LOW,
    RiskLevel.MODERATE,
    RiskLevel.HIGH,
    RiskLevel.SEVERE,
    RiskLevel.NO_TRAVEL,
)


# --- Wind: <25 Low | 25-34 Mod | 35-44 High | 45-54 Severe | >=55 No Travel --

@pytest.mark.parametrize(
    ("mph", "expected"),
    [
        (0.0, L),
        (24.0, L),
        (24.99, L),
        (25.0, M),       # lower bound inclusive
        (30.0, M),
        (34.0, M),
        (34.99, M),      # spec writes whole mph; 34.x stays Moderate
        (35.0, H),
        (40.0, H),
        (44.99, H),
        (45.0, S),
        (50.0, S),
        (54.99, S),
        (55.0, NT),      # spec says ">=55", so 55 exactly is No Travel
        (80.0, NT),
    ],
)
def test_wind_bands(mph, expected):
    assert classify_wind(mph) is expected


# --- Rain: <0.10 Low | 0.10-0.25 Mod | 0.25-0.50 High
#           | 0.50-1.00 Severe | >1.00 No Travel -----------------------------

@pytest.mark.parametrize(
    ("inches", "expected"),
    [
        (0.0, L),
        (0.09, L),
        (0.0999, L),
        (0.10, M),       # overlapping edge resolves upward
        (0.20, M),
        (0.2499, M),
        (0.25, H),       # listed in both Mod and High; upper-exclusive wins
        (0.40, H),
        (0.4999, H),
        (0.50, S),
        (0.75, S),
        (1.00, S),       # spec says No Travel is ">1.00", so 1.00 is Severe
        (1.0001, NT),
        (3.0, NT),
    ],
)
def test_rain_bands(inches, expected):
    assert classify_rain(inches) is expected


# --- Snow: <0.5 Low | 0.5-1.0 Mod | 1.0-2.0 High
#           | 2.0-3.0 Severe | >3.0 No Travel ------------------------------

@pytest.mark.parametrize(
    ("inches", "expected"),
    [
        (0.0, L),
        (0.49, L),
        (0.5, M),
        (0.99, M),
        (1.0, H),
        (1.5, H),
        (1.99, H),
        (2.0, S),
        (2.5, S),
        (3.0, S),        # spec says No Travel is ">3.0"
        (3.01, NT),
        (12.0, NT),
    ],
)
def test_snow_bands(inches, expected):
    assert classify_snow(inches) is expected


def test_negative_and_missing_readings_are_treated_as_calm():
    """A provider returning -0.01 or NaN is calm weather, not a trip blocker."""
    assert classify_rain(-0.5) is L
    assert classify_wind(-3.0) is L
    assert classify_snow(float("nan")) is L
    assert classify_wind(None) is L


@pytest.mark.parametrize("classifier", [classify_wind, classify_rain, classify_snow])
def test_bands_are_monotonic(classifier):
    """Risk must never decrease as conditions worsen."""
    previous = RiskLevel.LOW
    value = 0.0
    while value <= 60.0:
        current = classifier(value)
        assert current >= previous, f"{classifier.__name__} dipped at {value}"
        previous = current
        value += 0.01


# --- Combining the three conditions ---------------------------------------

def test_weather_level_is_the_worst_of_the_three_not_an_average():
    """50 mph wind is dangerous whether or not it is also dry."""
    result = assess(wind_mph=50.0, rain_in_per_hr=0.0, snow_in_per_hr=0.0, load_lb=10_000)
    assert result.weather_level is S
    assert result.level is S
    assert result.driver == "wind"


def test_driver_identifies_the_condition_that_set_the_level():
    result = assess(wind_mph=10.0, rain_in_per_hr=0.0, snow_in_per_hr=2.5, load_lb=10_000)
    assert result.level is S
    assert result.driver == "snow"
    assert "Snow" in result.reasons[0]


def test_all_calm_reports_low_with_an_explanation():
    result = assess(wind_mph=5.0, rain_in_per_hr=0.0, snow_in_per_hr=0.0, load_lb=80_000)
    assert result.level is L
    assert result.reasons  # never returns an empty justification


# --- Load rules -----------------------------------------------------------

def test_wind_at_or_above_55_is_no_travel_for_an_empty_truck():
    result = assess(wind_mph=55.0, rain_in_per_hr=0.0, snow_in_per_hr=0.0, load_lb=0)
    assert result.level is NT


@pytest.mark.parametrize("load", [0, 1_000, 30_000, 80_000])
def test_55_mph_ignores_load_entirely(load):
    assert assess(
        wind_mph=57.0, rain_in_per_hr=0.0, snow_in_per_hr=0.0, load_lb=load
    ).level is NT


@pytest.mark.parametrize(
    ("wind", "load", "expected"),
    [
        # 45-54 mph: No Travel only above 30,000 lb.
        (45.0, 30_000, S),      # boundary: "exactly 30,000" is not ">30,000"
        (45.0, 30_001, NT),
        (50.0, 45_000, NT),
        (54.0, 30_000, S),
        (54.0, 60_000, NT),
        # 35-44 mph: Severe only above 40,000 lb, otherwise stays High.
        (35.0, 40_000, H),      # boundary: not ">40,000"
        (35.0, 40_001, S),
        (44.0, 80_000, S),
        (44.0, 10_000, H),
        # Below 35 mph the load rules do not apply at all.
        (34.0, 80_000, M),
        (10.0, 80_000, L),
    ],
)
def test_load_escalation_boundaries(wind, load, expected):
    result = assess(
        wind_mph=wind, rain_in_per_hr=0.0, snow_in_per_hr=0.0, load_lb=load
    )
    assert result.level is expected, (
        f"{wind} mph with {load} lb should be {expected.label}, got {result.level.label}"
    )


def test_load_rules_escalate_but_never_downgrade():
    """Heavy rain already Severe must not be softened by a light load."""
    result = assess(
        wind_mph=36.0, rain_in_per_hr=0.60, snow_in_per_hr=0.0, load_lb=1_000
    )
    assert result.weather_level is S   # rain alone is Severe
    assert result.level is S           # 36 mph + light load does not reduce it


def test_load_rule_is_reported_as_the_driver_when_it_escalates():
    result = assess(
        wind_mph=46.0, rain_in_per_hr=0.0, snow_in_per_hr=0.0, load_lb=42_000
    )
    assert result.level is NT
    assert result.driver == "load"
    assert any("42,000 lb" in reason for reason in result.reasons)


def test_assessment_exposes_per_condition_levels_for_the_ui():
    result = assess(
        wind_mph=30.0, rain_in_per_hr=0.30, snow_in_per_hr=1.2, load_lb=20_000
    )
    assert result.wind_level is M
    assert result.rain_level is H
    assert result.snow_level is H
    assert result.level is H
