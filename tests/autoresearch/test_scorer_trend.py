"""Hand-computed Kendall τ-b trends and flat-adjusted summaries."""

import pytest

from autoresearch.scorer.trend import series_trend
from autoresearch.scorer.trend import summarize


def test_rising_and_falling_series_have_unit_tau() -> None:
    """Rising and falling series have τ of +1 and -1."""
    assert series_trend((0.1, 0.2, 0.3)).tau == pytest.approx(1.0)
    assert series_trend((0.3, 0.2, 0.1)).tau == pytest.approx(-1.0)


def test_constant_series_is_flat_and_contributes_zero() -> None:
    """Constant series is flat and contributes zero."""
    trend = series_trend((0.2, 0.2, 0.2))

    assert trend.tau is None
    assert trend.flat
    assert trend.contribution == 0.0


def test_single_observation_is_too_short_and_excluded() -> None:
    """Single observation is too short and excluded."""
    trend = series_trend((None, 0.4, None))

    assert trend.too_short
    assert not trend.flat
    assert trend.contribution is None


def test_gaps_are_omitted_before_ranking() -> None:
    """Gaps are omitted before ranking."""
    # Observed (0.1, 0.3, 0.2): concordant 2, discordant 1 of 3 pairs.
    assert series_trend((0.1, None, 0.3, 0.2)).tau == pytest.approx(1 / 3)


def test_ties_use_tau_b() -> None:
    """Tied values use τ-b."""
    # Observed (0.1, 0.1, 0.2): 2 concordant, 0 discordant, one tie in y.
    # τ-b = 2 / sqrt(3 * 2).
    assert series_trend((0.1, 0.1, 0.2)).tau == pytest.approx(2 / 6**0.5)


def test_mixed_summary_has_known_flat_adjusted_mean() -> None:
    """Mixed summary has known flat adjusted mean."""
    trends = [
        series_trend((0.1, 0.2, 0.3)),  # +1
        series_trend((0.3, 0.2, 0.1)),  # -1
        series_trend((0.1, None, 0.3, 0.2)),  # +1/3
        series_trend((0.2, 0.2)),  # flat
        series_trend((0.5,)),  # too short
        series_trend((None, None)),  # no observations
    ]

    summary = summarize(trends)

    assert summary.series == 6
    assert summary.contributors == 3
    assert summary.mean == pytest.approx(1 / 9)
    assert summary.flat_adjusted_contributors == 4
    assert summary.flat_adjusted_mean == pytest.approx(1 / 12)
    assert summary.flat_adjusted_median == pytest.approx(1 / 6)


def test_summary_without_contributors_has_no_mean() -> None:
    """Summary without contributors has no mean."""
    summary = summarize([series_trend((0.5,))])

    assert summary.mean is None
    assert summary.flat_adjusted_mean is None
