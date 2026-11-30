"""Kendall τ-b trend of one series and the flat-adjusted summary over series.

This mirrors the trend summary of `scb-check report`, whose implementation is
private to its rendering module. The parity command proves the two agree.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median

from scipy.stats import kendalltau

_MIN_OBSERVATIONS = 2


@dataclass(frozen=True, slots=True)
class SeriesTrend:
    """τ of one series' observed values against their order.

    `tau` is `None` for a flat series (constant, at least two observations)
    and for a series too short to rank (fewer than two observations).
    """

    tau: float | None
    flat: bool
    observations: int

    @property
    def too_short(self) -> bool:
        """Whether the series has too few observations to rank."""
        return self.observations < _MIN_OBSERVATIONS

    @property
    def contribution(self) -> float | None:
        """Value in the flat-adjusted mean: τ, 0 when flat, `None` when excluded."""
        if self.tau is not None:
            return self.tau
        return 0.0 if self.flat else None


@dataclass(frozen=True, slots=True)
class TauSummary:
    """Summary of series trends, with the same fields as the report's summary."""

    series: int
    contributors: int
    mean: float | None
    median: float | None
    flat_adjusted_contributors: int
    flat_adjusted_mean: float | None
    flat_adjusted_median: float | None


def series_trend(values: Sequence[float | None]) -> SeriesTrend:
    """Rank the observed values of one series, omitting missing steps."""
    observed = tuple(value for value in values if value is not None)
    if len(observed) < _MIN_OBSERVATIONS:
        return SeriesTrend(tau=None, flat=False, observations=len(observed))
    if len(set(observed)) == 1:
        return SeriesTrend(tau=None, flat=True, observations=len(observed))
    statistic = float(
        kendalltau(range(len(observed)), observed, method="auto").statistic
    )
    return SeriesTrend(
        tau=statistic if math.isfinite(statistic) else None,
        flat=False,
        observations=len(observed),
    )


def summarize(trends: Sequence[SeriesTrend]) -> TauSummary:
    """Summarize trends; flat series count as zero, too-short series never."""
    coefficients = tuple(item.tau for item in trends if item.tau is not None)
    flat_adjusted = coefficients + tuple(0.0 for item in trends if item.flat)
    return TauSummary(
        series=len(trends),
        contributors=len(coefficients),
        mean=sum(coefficients) / len(coefficients) if coefficients else None,
        median=median(coefficients) if coefficients else None,
        flat_adjusted_contributors=len(flat_adjusted),
        flat_adjusted_mean=(
            sum(flat_adjusted) / len(flat_adjusted) if flat_adjusted else None
        ),
        flat_adjusted_median=median(flat_adjusted) if flat_adjusted else None,
    )
