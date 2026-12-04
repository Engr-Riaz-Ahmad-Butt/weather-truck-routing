"""Tests for route-level aggregation and the recommendation ordering."""

from __future__ import annotations

import pytest

from routing.services.recommendation import (
    RankableRoute,
    explain_choice,
    rank,
    ranking_key,
    summarise,
)
from routing.services.risk import RiskLevel

L, M, H, S, NT = (
    RiskLevel.LOW,
    RiskLevel.MODERATE,
    RiskLevel.HIGH,
    RiskLevel.SEVERE,
    RiskLevel.NO_TRAVEL,
)


def _route(index, *, severe=0.0, high=0.0, moderate=0.0, low=100.0,
           no_travel=0.0, hours=10.0, distance=600.0) -> RankableRoute:
    samples = []
    for level, miles in ((L, low), (M, moderate), (H, high), (S, severe), (NT, no_travel)):
        if miles:
            samples.append((level, miles))
    return RankableRoute(
        index=index,
        summary=summarise(samples),
        duration_seconds=hours * 3600.0,
        distance_miles=distance,
    )


# --- Aggregation -----------------------------------------------------------

def test_miles_are_bucketed_by_level_and_sum_to_the_route_length():
    summary = summarise([(L, 100.0), (M, 50.0), (H, 25.0), (S, 10.0)])
    assert summary.low_miles == 100.0
    assert summary.moderate_miles == 50.0
    assert summary.high_miles == 25.0
    assert summary.severe_miles == 10.0
    assert summary.total_miles == pytest.approx(185.0)
    assert summary.worst_level is S


def test_average_risk_is_distance_weighted():
    # 90 miles Low (0) and 10 miles Severe (3) -> (0*90 + 3*10)/100 = 0.3
    summary = summarise([(L, 90.0), (S, 10.0)])
    assert summary.average_risk == pytest.approx(0.3)


def test_average_risk_does_not_change_with_sampling_density():
    """Otherwise the recommendation would depend on a UI setting, not weather.

    The same 100-mile stretch -- 80 Low, 20 High -- sampled coarsely and finely
    must score identically.
    """
    coarse = summarise([(L, 80.0), (H, 20.0)])
    fine = summarise([(L, 10.0)] * 8 + [(H, 2.0)] * 10)
    assert coarse.average_risk == pytest.approx(fine.average_risk)
    assert coarse.high_miles == pytest.approx(fine.high_miles)


def test_zero_length_route_falls_back_to_the_worst_level():
    summary = summarise([(H, 0.0)])
    assert summary.average_risk == pytest.approx(2.0)
    assert summary.worst_level is H


def test_drivability_flag_tracks_no_travel_mileage():
    assert summarise([(L, 100.0)]).is_drivable is True
    assert summarise([(L, 100.0), (NT, 5.0)]).is_drivable is False


def test_empty_sample_set_is_low_risk_not_a_crash():
    summary = summarise([])
    assert summary.total_miles == 0.0
    assert summary.worst_level is L
    assert summary.checkpoint_count == 0


# --- Ranking: the spec's four criteria, in order --------------------------

def test_criterion_1_fewest_severe_miles_wins():
    worse = _route(0, severe=50.0, low=550.0, hours=9.0)
    better = _route(1, severe=10.0, low=590.0, hours=12.0)
    assert rank([worse, better])[0] is better


def test_criterion_2_fewest_high_miles_breaks_a_severe_tie():
    a = _route(0, severe=10.0, high=80.0, low=510.0, hours=9.0)
    b = _route(1, severe=10.0, high=20.0, low=570.0, hours=11.0)
    assert rank([a, b])[0] is b


def test_criterion_3_average_risk_breaks_a_severe_and_high_tie():
    # Same Severe and High mileage; a carries far more Moderate.
    a = _route(0, severe=5.0, high=10.0, moderate=400.0, low=185.0, hours=9.0)
    b = _route(1, severe=5.0, high=10.0, moderate=50.0, low=535.0, hours=9.5)
    ranked = rank([a, b])
    assert ranked[0] is b
    assert b.summary.average_risk < a.summary.average_risk


def test_criterion_4_travel_time_only_decides_a_full_risk_tie():
    a = _route(0, low=600.0, hours=12.0)
    b = _route(1, low=600.0, hours=9.0)
    assert rank([a, b])[0] is b


def test_ordering_is_lexicographic_not_a_weighted_tradeoff():
    """A large time saving must never buy off Severe mileage.

    A weighted score would prefer the route that is 8 hours faster. A safety
    tool must not.
    """
    fast_and_dangerous = _route(0, severe=120.0, low=480.0, hours=9.0)
    slow_and_safe = _route(1, severe=0.0, high=40.0, low=560.0, hours=17.0)
    assert rank([fast_and_dangerous, slow_and_safe])[0] is slow_and_safe


def test_no_travel_outranks_every_other_criterion():
    """A route you cannot legally drive is never the recommendation."""
    blocked_but_otherwise_perfect = _route(0, no_travel=5.0, low=595.0, hours=8.0)
    drivable_but_rough = _route(1, severe=60.0, high=100.0, low=440.0, hours=16.0)
    assert rank([blocked_but_otherwise_perfect, drivable_but_rough])[0] is drivable_but_rough


def test_blocked_routes_are_still_returned_and_ordered_among_themselves():
    a = _route(0, no_travel=40.0, low=560.0)
    b = _route(1, no_travel=10.0, low=590.0)
    ranked = rank([a, b])
    assert [r.index for r in ranked] == [1, 0]


def test_ties_resolve_deterministically_by_route_index():
    a = _route(2, low=600.0, hours=10.0)
    b = _route(0, low=600.0, hours=10.0)
    c = _route(1, low=600.0, hours=10.0)
    assert [r.index for r in rank([a, b, c])] == [0, 1, 2]
    # And the same inputs in a different order give the same answer.
    assert [r.index for r in rank([c, a, b])] == [0, 1, 2]


def test_floating_point_noise_does_not_decide_a_ranking():
    a = _route(0, severe=10.0, low=590.0, hours=12.0)
    b = _route(1, severe=10.000001, low=589.999999, hours=9.0)
    # The Severe mileage is effectively tied, so travel time should decide.
    assert rank([a, b])[0] is b


def test_ranking_key_exposes_the_criteria_in_spec_order():
    route = _route(0, no_travel=1.0, severe=2.0, high=3.0, low=94.0, hours=5.0)
    key = ranking_key(route)
    assert key[0] == pytest.approx(1.0)   # No Travel miles
    assert key[1] == pytest.approx(2.0)   # Severe miles
    assert key[2] == pytest.approx(3.0)   # High miles
    assert key[4] == pytest.approx(18000) # duration seconds


# --- Explanation ----------------------------------------------------------

def test_explanation_states_the_time_cost_and_what_it_buys():
    winner = _route(1, high=40.0, low=560.0, hours=17.0)
    fastest = _route(0, severe=120.0, low=480.0, hours=9.0)
    headline, bullets = explain_choice(winner, [winner, fastest])
    joined = " ".join(bullets)
    assert "no Severe conditions" in headline
    assert "8h" in joined
    assert "120 mi" in joined and "Severe" in joined


def test_explanation_flags_an_entirely_clear_route():
    winner = _route(0, low=600.0, hours=10.0)
    headline, _ = explain_choice(winner, [winner])
    assert "clear" in headline.lower()


def test_explanation_warns_when_no_route_is_drivable():
    winner = _route(0, no_travel=5.0, low=595.0, hours=10.0)
    headline, bullets = explain_choice(winner, [winner])
    assert "No Travel" in headline
    assert any("delaying departure" in b for b in bullets)


def test_explanation_notes_when_the_safest_route_is_also_fastest():
    winner = _route(0, low=600.0, hours=8.0)
    slower = _route(1, low=600.0, hours=12.0)
    _, bullets = explain_choice(winner, [winner, slower])
    assert any("also the fastest" in b for b in bullets)


def test_explanation_always_reports_the_numeric_average_risk():
    winner = _route(0, high=100.0, low=500.0, hours=10.0)
    _, bullets = explain_choice(winner, [winner])
    assert any("Average risk" in b and "of 4.00" in b for b in bullets)
