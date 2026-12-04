"""Turn per-checkpoint risk into a route-level verdict and a ranking.

The spec's preference order is:

    1. Fewest Severe miles
    2. Fewest High miles
    3. Lowest average risk
    4. Shortest travel times

This is implemented as a strict lexicographic comparison, not a weighted
score. That distinction matters: a weighted blend would let a large time
saving buy off some Severe mileage, which is the opposite of what a safety
tool should do. Criterion 2 is only consulted when criterion 1 ties.

One gap in the spec, resolved explicitly
----------------------------------------
The order above does not say where **No Travel** sits. We place No Travel
mileage *ahead* of Severe mileage, because a route carrying a No Travel
segment cannot lawfully be driven as planned -- comparing its Severe mileage
first would be incoherent. Such routes are still returned and still ranked, so
the driver can see them and try a different departure time, but they can never
be recommended over a drivable route.

Ties are broken deterministically by route index so the same inputs always
produce the same recommendation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from routing.services.risk import RiskLevel


def _format_duration(seconds: float) -> str:
    total_minutes = int(round(seconds / 60.0))
    hours, minutes = divmod(total_minutes, 60)
    if hours and minutes:
        return f"{hours}h {minutes}m"
    if hours:
        return f"{hours}h"
    return f"{minutes}m"


def _format_miles(miles: float) -> str:
    return f"{miles:,.0f} mi" if miles >= 1 else f"{miles:.1f} mi"


def _join_clauses(clauses: list[str]) -> str:
    """Join with commas and a final 'and', so the sentence reads naturally."""
    if not clauses:
        return ""
    if len(clauses) == 1:
        return clauses[0]
    return ", ".join(clauses[:-1]) + " and " + clauses[-1]


@dataclass(frozen=True)
class RouteRiskSummary:
    """Distance-weighted risk profile of a whole route."""

    #: Miles spent at each level, keyed by level. Sums to the route length.
    miles_by_level: dict[RiskLevel, float]
    total_miles: float
    #: Distance-weighted mean of the numeric levels, 0 (Low) to 4 (No Travel).
    average_risk: float
    worst_level: RiskLevel
    checkpoint_count: int

    @property
    def no_travel_miles(self) -> float:
        return self.miles_by_level.get(RiskLevel.NO_TRAVEL, 0.0)

    @property
    def severe_miles(self) -> float:
        return self.miles_by_level.get(RiskLevel.SEVERE, 0.0)

    @property
    def high_miles(self) -> float:
        return self.miles_by_level.get(RiskLevel.HIGH, 0.0)

    @property
    def moderate_miles(self) -> float:
        return self.miles_by_level.get(RiskLevel.MODERATE, 0.0)

    @property
    def low_miles(self) -> float:
        return self.miles_by_level.get(RiskLevel.LOW, 0.0)

    @property
    def is_drivable(self) -> bool:
        return self.no_travel_miles <= 0.0

    def to_dict(self) -> dict:
        return {
            "total_miles": round(self.total_miles, 1),
            "average_risk": round(self.average_risk, 3),
            "worst_level": self.worst_level.slug,
            "worst_level_label": self.worst_level.label,
            "checkpoint_count": self.checkpoint_count,
            "is_drivable": self.is_drivable,
            "miles_by_level": {
                level.slug: round(self.miles_by_level.get(level, 0.0), 1)
                for level in RiskLevel
            },
        }


def summarise(samples: Iterable[tuple[RiskLevel, float]]) -> RouteRiskSummary:
    """Aggregate (risk level, miles covered) pairs into a route summary.

    Takes plain tuples rather than a checkpoint object so the aggregation can
    be tested without constructing routes or forecasts.

    Average risk is weighted by distance, not by checkpoint count. Otherwise
    sampling density would distort it: the same storm would score differently
    at 10-mile spacing than at 50-mile spacing, which would make the
    recommendation depend on a UI setting rather than on the weather.
    """
    miles_by_level: dict[RiskLevel, float] = {level: 0.0 for level in RiskLevel}
    total_miles = 0.0
    weighted_risk = 0.0
    worst = RiskLevel.LOW
    count = 0

    for level, miles in samples:
        count += 1
        worst = max(worst, level)
        span = max(0.0, float(miles))
        miles_by_level[level] = miles_by_level.get(level, 0.0) + span
        total_miles += span
        weighted_risk += int(level) * span

    average_risk = (weighted_risk / total_miles) if total_miles > 0 else float(int(worst))
    return RouteRiskSummary(
        miles_by_level=miles_by_level,
        total_miles=total_miles,
        average_risk=average_risk,
        worst_level=worst,
        checkpoint_count=count,
    )


@dataclass
class RankableRoute:
    """The minimum a route must expose to be ranked."""

    index: int
    summary: RouteRiskSummary
    duration_seconds: float
    distance_miles: float


def ranking_key(route: RankableRoute) -> tuple:
    """The spec's preference order, as a sortable tuple.

    Rounding guards against floating-point noise deciding a ranking: two
    routes whose Severe mileage differs by 0.0001 mi are tied on that
    criterion and should fall through to the next one.
    """
    return (
        round(route.summary.no_travel_miles, 2),   # drivability first
        round(route.summary.severe_miles, 2),      # 1. fewest Severe miles
        round(route.summary.high_miles, 2),        # 2. fewest High miles
        round(route.summary.average_risk, 4),      # 3. lowest average risk
        round(route.duration_seconds, 0),          # 4. shortest travel time
        route.index,                               # deterministic tiebreak
    )


def rank(routes: Sequence[RankableRoute]) -> list[RankableRoute]:
    """Return the routes best-first under the spec's preference order."""
    return sorted(routes, key=ranking_key)


def explain_choice(
    winner: RankableRoute, others: Sequence[RankableRoute]
) -> tuple[str, list[str]]:
    """Explain the recommendation in the driver's terms.

    Returns a one-line verdict plus supporting points. A safety tool that just
    highlights a route in green without saying why is hard to trust and
    impossible to override intelligently.
    """
    bullets: list[str] = []
    summary = winner.summary

    if not summary.is_drivable:
        headline = (
            f"No route avoids No Travel conditions. Route {winner.index + 1} is the "
            f"least exposed, but it still has {_format_miles(summary.no_travel_miles)} "
            f"where travel is not permitted at this departure time."
        )
        bullets.append("Consider delaying departure or splitting the trip.")
    elif summary.worst_level <= RiskLevel.LOW:
        headline = (
            f"Route {winner.index + 1} is clear: no checkpoint exceeds Low risk "
            f"across all {_format_miles(summary.total_miles)}."
        )
    elif summary.severe_miles > 0:
        headline = (
            f"Route {winner.index + 1} is the safest available, though it still "
            f"carries {_format_miles(summary.severe_miles)} of Severe conditions."
        )
    else:
        headline = (
            f"Route {winner.index + 1} is recommended: no Severe conditions anywhere "
            f"along its {_format_miles(summary.total_miles)}."
        )

    rivals = [r for r in others if r.index != winner.index]
    fastest = min(rivals, key=lambda r: r.duration_seconds) if rivals else None

    if fastest and fastest.duration_seconds < winner.duration_seconds:
        # The recommendation costs time. Say so, and say what it buys.
        extra = winner.duration_seconds - fastest.duration_seconds
        avoided_severe = fastest.summary.severe_miles - summary.severe_miles
        avoided_high = fastest.summary.high_miles - summary.high_miles
        avoided_blocked = fastest.summary.no_travel_miles - summary.no_travel_miles

        gains: list[str] = []
        if avoided_blocked > 0.5:
            gains.append(f"{_format_miles(avoided_blocked)} of No Travel conditions")
        if avoided_severe > 0.5:
            gains.append(f"{_format_miles(avoided_severe)} of Severe conditions")
        if avoided_high > 0.5:
            gains.append(f"{_format_miles(avoided_high)} of High conditions")

        if gains:
            bullets.append(
                f"Costs {_format_duration(extra)} more than the fastest route "
                f"(Route {fastest.index + 1}) but avoids {_join_clauses(gains)}."
            )
        else:
            bullets.append(
                f"Takes {_format_duration(extra)} longer than Route "
                f"{fastest.index + 1}, which has a similar risk profile but a "
                f"higher average risk."
            )
    elif rivals:
        bullets.append(
            f"It is also the fastest option at {_format_duration(winner.duration_seconds)}."
        )

    if summary.high_miles > 0 and summary.severe_miles == 0 and summary.is_drivable:
        bullets.append(
            f"{_format_miles(summary.high_miles)} at High risk -- reduce speed and "
            f"check conditions before those checkpoints."
        )

    bullets.append(
        f"Average risk {summary.average_risk:.2f} of 4.00, "
        f"worst checkpoint {summary.worst_level.label}."
    )
    return headline, bullets
