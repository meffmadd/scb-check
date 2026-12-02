"""The scoring gates a well-formed candidate passes through, in order.

1. `locality` (levels `function` and `line` only; see `locality.py`): the
   rule's validation matches survive when their fragment is scanned alone,
   and the fragments of every file add almost no new matches. At level
   `file` it is neither measured nor listed.
2. `novelty`: over the validation block's distinct contents, at least
   `novelty_share` of the rule's flagged lines are flagged neither by a
   native rule nor by an already accepted auto rule. A rule that flags
   nothing passes vacuously (and fails `support`).
3. `clean-ratio`: the rule's validation rate is at least `clean_ratio` times
   its rate on the gate clean projects; a clean rate of zero passes.
4. `support`: the rule flags a line in at least `min_series` validation
   series.
5. `trend`: over the validation series where it fires, the rule's own
   flat-adjusted mean τ is positive in at least `trend_share` of problem
   resamples. A resample without any defined τ counts as not positive.

`format` (see `submissions.py`) comes before all of them. Every gate is
measured for the ledger; the verdict is the first gate that fails.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autoresearch.scorer.bootstrap import difference_interval
from autoresearch.scorer.bootstrap import resample_weights
from autoresearch.scorer.locality import measure_locality
from autoresearch.scorer.rates import LineMap
from autoresearch.scorer.rates import clean_mean_rate
from autoresearch.scorer.rates import clean_rates
from autoresearch.scorer.rates import line_count
from autoresearch.scorer.rates import mean_rate
from autoresearch.scorer.rates import passes_ratio
from autoresearch.scorer.rates import ratio
from autoresearch.scorer.rates import rule_lines
from autoresearch.scorer.scoring import RuleSet
from autoresearch.scorer.scoring import evaluate
from autoresearch.scorer.settings import Settings
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.trend import summarize

FORMAT = "format"
LOCALITY = "locality"
SCORED_GATES = (LOCALITY, "novelty", "clean-ratio", "support", "trend")


@dataclass(frozen=True, slots=True)
class OwnTrend:
    """A rule set's own trend over the series of a store where it fires."""

    series_fired: int
    mean_tau: float | None
    share_positive: float
    resamples: int
    interval_low: float | None
    interval_high: float | None
    confidence: float

    def record(self) -> dict[str, Any]:
        """JSON-ready values."""
        return {
            "series_fired": self.series_fired,
            "mean_tau": self.mean_tau,
            "share_positive": self.share_positive,
            "resamples": self.resamples,
            "interval_low": self.interval_low,
            "interval_high": self.interval_high,
            "interval_confidence": self.confidence,
        }


def own_trend(
    corpus: Corpus,
    rule_files: tuple[Path, ...],
    settings: Settings,
    *,
    confidence: float | None = None,
) -> OwnTrend:
    """Flat-adjusted mean τ over the firing series, and its problem bootstrap.

    The share of positive resamples is taken over all `settings.resamples`;
    resamples without any defined τ count as not positive.
    """
    confidence = settings.final_confidence if confidence is None else confidence
    evaluation = evaluate(corpus, RuleSet(candidates=rule_files), corpus.series)
    firing = [result for result in evaluation.series if result.fires]
    mean = summarize([result.trend for result in firing]).flat_adjusted_mean
    contributions = [result.trend.contribution for result in firing]
    if not firing:
        return OwnTrend(
            0, None, 0.0, settings.resamples, None, None, confidence
        )
    weights = resample_weights(
        [result.series.name for result in firing],
        resamples=settings.resamples,
        seed=settings.seed,
    )
    interval = difference_interval(
        weights,
        contributions,
        [None if value is None else 0.0 for value in contributions],
        seed=settings.seed,
        confidence=confidence,
    )
    positive = (interval.share_positive or 0.0) * interval.resamples
    return OwnTrend(
        series_fired=len(firing),
        mean_tau=mean,
        share_positive=positive / settings.resamples,
        resamples=settings.resamples,
        interval_low=interval.low,
        interval_high=interval.high,
        confidence=confidence,
    )


def measure(  # noqa: PLR0913 - the gates' inputs
    *,
    validation: Corpus,
    gate: Corpus,
    rule_file: Path,
    lines: LineMap,
    covered: LineMap,
    trend: OwnTrend,
    settings: Settings,
    locality: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Every scored gate's values and outcome for one rule.

    `lines` are the rule's validation lines, `covered` the validation lines
    of native rules and accepted auto rules, `trend` its own validation trend.
    `locality` is measured only when the settings restrict the level;
    a value measured before (see `rounds._merge`) is used as given.
    """
    flagged = line_count(lines)
    novel = sum(
        len(found - covered.get(cid, frozenset()))
        for cid, found in lines.items()
    )
    bench = mean_rate(validation, lines)
    clean_lines = rule_lines(gate, rule_file)
    clean = clean_mean_rate(gate, clean_lines)
    if settings.locality is not None and locality is None:
        locality = measure_locality(validation, rule_file, settings.locality)
    return {
        **({} if locality is None else {LOCALITY: dict(locality)}),
        "novelty": {
            "flagged_lines": flagged,
            "novel_lines": novel,
            "share": novel / flagged if flagged else None,
            "pass": novel >= settings.novelty_share * flagged,
        },
        "clean-ratio": {
            "validation_rate": bench,
            "clean_rate": clean,
            "ratio": ratio(bench, clean),
            "clean_lines": line_count(clean_lines),
            "clean_rates": clean_rates(gate, clean_lines),
            "pass": passes_ratio(bench, clean, settings.clean_ratio),
        },
        "support": {
            "series_fired": trend.series_fired,
            "pass": trend.series_fired >= settings.min_series,
        },
        "trend": {
            **trend.record(),
            "pass": trend.share_positive >= settings.trend_share,
        },
    }


def failed_gates(measures: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Every measured gate that failed, in gate order.

    Every gate is measured whatever failed before it: novelty against the
    native rules and the rules accepted so far, support and trend on the
    series where the rule fires (a rule that flags nothing fails both).
    """
    return [
        gate
        for gate in SCORED_GATES
        if gate in measures and not measures[gate]["pass"]
    ]


def verdict(measures: Mapping[str, Mapping[str, Any]]) -> str:
    """The first measured gate that failed, or `accepted`."""
    return next(
        (
            gate
            for gate in SCORED_GATES
            if gate in measures and not measures[gate]["pass"]
        ),
        "accepted",
    )
