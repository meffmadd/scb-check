"""Command-level functions: score, compare and ablate rule sets over a built store.

Each returns JSON-ready data; `ablate` also writes its CSV and Markdown table.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import asdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autoresearch.scorer.bootstrap import Interval
from autoresearch.scorer.bootstrap import difference_interval
from autoresearch.scorer.bootstrap import resample_weights
from autoresearch.scorer.scoring import Evaluation
from autoresearch.scorer.scoring import RuleSet
from autoresearch.scorer.scoring import evaluate
from autoresearch.scorer.scoring import parse_rule_set
from autoresearch.scorer.scoring import select_series
from autoresearch.scorer.store import load_corpus
from autoresearch.scorer.store import write_bytes
from autoresearch.scorer.trend import summarize


@dataclass(frozen=True, slots=True)
class BootstrapSettings:
    """Explicit inputs of every bootstrap: resample count, seed, confidence."""

    resamples: int = 2000
    seed: int = 0
    confidence: float = 0.95


@dataclass(frozen=True, slots=True)
class AblationRow:
    """Contribution of one native rule, alone and by leaving it out."""

    rule_id: str
    flagged_loc: int
    series_fired: int
    solo_tau_all: float | None
    solo_tau_fires: float | None
    loo_delta: float | None
    loo_interval: Interval


def score(
    store_dir: Path, spec: str = "native", series: Sequence[str] = ()
) -> dict[str, Any]:
    """Flat-adjusted mean τ of one rule set, per manifest and per series."""
    corpus = load_corpus(store_dir)
    rule_set = parse_rule_set(spec, corpus.native_rule_ids)
    evaluation = evaluate(corpus, rule_set, select_series(corpus, series))
    return {
        **_evaluation_summary(evaluation),
        "series": [
            {
                "manifest": result.series.manifest,
                "series": result.series.name,
                "values": list(result.values),
                "total_loc": [
                    None
                    if path is None
                    else evaluation.snapshots[path].total_loc
                    for path in result.series.paths
                ],
                "flagged_loc": [
                    None
                    if path is None
                    else evaluation.snapshots[path].flagged_loc
                    for path in result.series.paths
                ],
                "tau": result.trend.tau,
                "flat": result.trend.flat,
                "too_short": result.trend.too_short,
            }
            for result in evaluation.series
        ],
    }


def compare(
    store_dir: Path,
    spec_a: str,
    spec_b: str,
    series: Sequence[str] = (),
    settings: BootstrapSettings = BootstrapSettings(),  # noqa: B008 - frozen value
) -> dict[str, Any]:
    """Paired comparison of rule sets A and B with a problem bootstrap interval."""
    corpus = load_corpus(store_dir)
    selected = select_series(corpus, series)
    a = evaluate(
        corpus, parse_rule_set(spec_a, corpus.native_rule_ids), selected
    )
    b = evaluate(
        corpus, parse_rule_set(spec_b, corpus.native_rule_ids), selected
    )
    weights = resample_weights(
        [item.name for item in selected],
        resamples=settings.resamples,
        seed=settings.seed,
    )
    return {
        "a": _evaluation_summary(a),
        "b": _evaluation_summary(b),
        "difference": _difference(a, b),
        "bootstrap": asdict(
            difference_interval(
                weights,
                a.contributions,
                b.contributions,
                seed=settings.seed,
                confidence=settings.confidence,
            )
        ),
    }


def ablate(
    store_dir: Path,
    out_dir: Path,
    series: Sequence[str] = (),
    settings: BootstrapSettings = BootstrapSettings(),  # noqa: B008 - frozen value
) -> dict[str, Any]:
    """Solo and leave-one-out contribution of every native rule; writes CSV and Markdown."""
    corpus = load_corpus(store_dir)
    selected = select_series(corpus, series)
    native = frozenset(corpus.native_rule_ids)
    full = evaluate(corpus, RuleSet(native, (), "native"), selected)
    weights = resample_weights(
        [item.name for item in selected],
        resamples=settings.resamples,
        seed=settings.seed,
    )
    rows = []
    for rule in corpus.native_rule_ids:
        solo = evaluate(corpus, RuleSet(frozenset({rule})), selected)
        without = evaluate(corpus, RuleSet(native - {rule}), selected)
        rows.append(
            AblationRow(
                rule_id=rule,
                flagged_loc=sum(
                    value.flagged_loc for value in solo.snapshots.values()
                ),
                series_fired=sum(result.fires for result in solo.series),
                solo_tau_all=solo.summary.flat_adjusted_mean,
                solo_tau_fires=summarize(
                    [result.trend for result in solo.series if result.fires]
                ).flat_adjusted_mean,
                loo_delta=_difference(full, without),
                loo_interval=difference_interval(
                    weights,
                    full.contributions,
                    without.contributions,
                    seed=settings.seed,
                    confidence=settings.confidence,
                ),
            )
        )
    rows.sort(
        key=lambda row: (
            row.loo_delta is None,
            -(row.loo_delta or 0.0),
            row.rule_id,
        )
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path, markdown_path = out_dir / "ablation.csv", out_dir / "ablation.md"
    write_bytes(csv_path, _csv(rows).encode("utf-8"))
    write_bytes(
        markdown_path,
        _markdown(rows, full, len(selected), settings).encode("utf-8"),
    )
    return {
        "native": _evaluation_summary(full),
        "rules": len(rows),
        "csv": str(csv_path),
        "markdown": str(markdown_path),
    }


def _evaluation_summary(evaluation: Evaluation) -> dict[str, Any]:
    return {
        "rule_set": evaluation.rule_set.label,
        "summary": asdict(evaluation.summary),
        "manifests": {
            name: asdict(summary)
            for name, summary in evaluation.manifest_summaries().items()
        },
    }


def _difference(a: Evaluation, b: Evaluation) -> float | None:
    mean_a = a.summary.flat_adjusted_mean
    mean_b = b.summary.flat_adjusted_mean
    return None if mean_a is None or mean_b is None else mean_a - mean_b


_CSV_FIELDS = (
    "rule_id",
    "flagged_loc",
    "series_fired",
    "solo_tau_all",
    "solo_tau_fires",
    "loo_delta",
    "loo_low",
    "loo_high",
    "loo_share_positive",
)


def _csv(rows: Sequence[AblationRow]) -> str:
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(_CSV_FIELDS)
    for row in rows:
        writer.writerow(
            (
                row.rule_id,
                row.flagged_loc,
                row.series_fired,
                _blank(row.solo_tau_all),
                _blank(row.solo_tau_fires),
                _blank(row.loo_delta),
                _blank(row.loo_interval.low),
                _blank(row.loo_interval.high),
                _blank(row.loo_interval.share_positive),
            )
        )
    return stream.getvalue()


def _blank(value: float | None) -> str:
    return "" if value is None else repr(value)


def _markdown(
    rows: Sequence[AblationRow],
    full: Evaluation,
    series_count: int,
    settings: BootstrapSettings,
) -> str:
    summary = full.summary
    percent = round(settings.confidence * 100)
    lines = [
        "# Native-rule ablation of `ast_grep_score`",
        "",
        f"Full native set ({len(rows)} rules) over {series_count} series: "
        f"flat-adjusted mean τ {_shown(summary.flat_adjusted_mean)} "
        f"({summary.flat_adjusted_contributors} contributing series, "
        f"{summary.contributors} with a defined τ).",
        "",
        f"Leave-one-out Δ = full set minus the set without the rule; {percent}% "
        f"percentile interval from {settings.resamples} problem resamples "
        f"(seed {settings.seed}). Sorted by Δ.",
        "",
        "| Rule | Lines flagged | Series fired | Solo τ (all) | Solo τ (fires) "
        f"| LOO Δ | {percent}% interval | P(Δ > 0) |",
        "|---|---:|---:|---:|---:|---:|---|---:|",
    ]
    lines.extend(
        f"| `{row.rule_id}` | {row.flagged_loc} | {row.series_fired} "
        f"| {_shown(row.solo_tau_all)} | {_shown(row.solo_tau_fires)} "
        f"| {_shown(row.loo_delta, signed=True)} "
        f"| [{_shown(row.loo_interval.low, signed=True)}, "
        f"{_shown(row.loo_interval.high, signed=True)}] "
        f"| {_shown(row.loo_interval.share_positive, digits=2)} |"
        for row in rows
    )
    return "\n".join(lines) + "\n"


def _shown(
    value: float | None, *, signed: bool = False, digits: int = 4
) -> str:
    if value is None:
        return "n/a"
    sign = "+" if signed else ""
    return f"{value:{sign}.{digits}f}"
