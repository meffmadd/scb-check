"""Render library-neutral trend data with packaged visualization assets."""

import json
import math
import re
from dataclasses import asdict
from dataclasses import dataclass
from dataclasses import replace
from importlib import resources
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any, cast

from jinja2 import Environment
from jinja2 import PackageLoader
from jinja2 import StrictUndefined
from markupsafe import Markup
from scipy.stats import kendalltau

from scb_check.metrics.churn import Churn
from scb_check.models import AlignedTrend
from scb_check.models import MetricResult
from scb_check.models import Report
from scb_check.models import ReportProvenance
from scb_check.models import Trend
from scb_check.models import TrendSeries
from scb_check.reporting.comparison import validate_churn
from scb_check.reporting.score import REPORT_HEADLINES
from scb_check.reporting.score import REPORT_UNITS
from scb_check.reporting.score import serialize_report
from scb_check.reporting.score import validate_report

_SCRIPT_END = re.compile(r"</script", flags=re.IGNORECASE)
# `tojson` escapes `<`, so the embedded payload itself never contains `</script`.
_REPORT_DATA = re.compile(
    r'<script id="report-data" type="application/json">(.*?)</script>',
    flags=re.DOTALL,
)


@dataclass(frozen=True, slots=True)
class _SeriesTrend:
    tau: float | None
    flat: bool


@dataclass(frozen=True, slots=True)
class _TauSummary:
    series: int
    contributors: int
    mean: float | None
    median: float | None
    flat_adjusted_contributors: int
    flat_adjusted_mean: float | None
    flat_adjusted_median: float | None


@dataclass(frozen=True, slots=True)
class _Section:
    metric: str
    plot_id: str
    unit: str
    all_unavailable: bool
    summary: str
    headline: bool


@dataclass(frozen=True, slots=True)
class _Group:
    name: str
    sections: tuple[_Section, ...]


def render_trend_html(
    trend: Trend | AlignedTrend,
    *,
    full: bool = False,
    provenance: ReportProvenance | None = None,
) -> str:
    """Produce self-contained HTML; user data is escaped in markup and JSON.

    By default only metric-declared headline fields are plotted, churn's
    after the snapshot metrics'; `full` plots every field. Embedded
    snapshots, comparisons and churn stay complete either way.
    `provenance` is embedded as-is (`null` when omitted) for `read_report_data`.
    """
    environment = Environment(
        loader=PackageLoader("scb_check.reporting", "templates"),
        autoescape=True,
        undefined=StrictUndefined,
    )
    if isinstance(trend, Trend):
        labels = tuple(
            f"{index + 1}: {path.name if path is not None else 'missing'}"
            for index, path in enumerate(trend.paths)
        )
        trend = AlignedTrend(labels, (trend,))
    if not full:
        trend = _headlines(trend)
    series_trends = tuple(
        tuple(_series_trend(series) for series in run.series)
        for run in trend.trends
    )
    summaries = tuple(
        _summarize(tuple(row[index] for row in series_trends))
        for index in range(len(trend.trends[0].series))
    )
    payload = _payload(trend, series_trends, summaries)
    payload["provenance"] = None if provenance is None else asdict(provenance)
    groups = _groups(trend, summaries)
    return environment.get_template("report.html.jinja").render(
        title="Snapshot metrics",
        groups=groups,
        full=full,
        metric_count=len(trend.trends[0].series),
        payload=payload,
        plotly_js=_bundled_script("vendor/plotly-basic.min.js"),
        report_js=_bundled_script("plot.js"),
        plotly_license=resources.files("scb_check.reporting")
        .joinpath("static/vendor/LICENSE.plotly.txt")
        .read_text("utf-8"),
    )


type ChurnPair = tuple[tuple[Path, Path], MetricResult]


def read_report_data(
    html: str,
) -> tuple[
    ReportProvenance, tuple[tuple[Path, Report], ...], tuple[ChurnPair, ...]
]:
    """Recover provenance, snapshots and churn embedded by `render_trend_html`.

    Snapshots are returned per path, validated like freshly computed reports.
    Churn is returned per adjacent `(before_path, after_path)` pair that has
    it; a run without churn data contributes none. Missing, malformed, or
    provenance-free data raises `ValueError`.
    """
    match = _REPORT_DATA.search(html)
    if match is None:
        raise ValueError("no embedded report data")
    try:
        payload = json.loads(match[1])
    except json.JSONDecodeError as exc:
        raise _malformed(str(exc)) from exc
    if not isinstance(payload, dict):
        raise _malformed("expected an object")
    provenance = _read_provenance(payload.get("provenance"))
    runs = payload.get("runs")
    if not isinstance(runs, list):
        raise _malformed("runs must be a list")
    return (
        provenance,
        tuple(pair for run in runs for pair in _read_run(run)),
        tuple(pair for run in runs for pair in _read_churn(run)),
    )


def _read_provenance(value: Any) -> ReportProvenance:  # noqa: ANN401 - decoded JSON
    if value is None:
        raise ValueError(
            "no provenance recorded (written by an older scb-check); "
            "regenerate it without reuse"
        )
    if not (
        isinstance(value, dict)
        and isinstance(value.get("scb_check_version"), str)
        and isinstance(value.get("include_all"), bool)
        and isinstance(value.get("disable_sg"), bool)
        and isinstance(value.get("config_sha256"), str)
    ):
        raise _malformed("invalid provenance")
    return ReportProvenance(
        scb_check_version=value["scb_check_version"],
        include_all=value["include_all"],
        disable_sg=value["disable_sg"],
        config_sha256=value["config_sha256"],
    )


def _read_run(run: Any) -> tuple[tuple[Path, Report], ...]:  # noqa: ANN401 - decoded JSON
    if not (
        isinstance(run, dict)
        and isinstance(paths := run.get("paths"), list)
        and isinstance(snapshots := run.get("snapshots"), list)
        and len(paths) == len(snapshots)
    ):
        raise _malformed("runs need aligned paths and snapshots")
    return tuple(
        _read_entry(path, snapshot)
        for path, snapshot in zip(paths, snapshots, strict=True)
        if path is not None or snapshot is not None
    )


def _read_churn(run: dict[str, Any]) -> tuple[ChurnPair, ...]:
    # `_read_run` has already checked the run and its paths.
    if "churn" not in run:
        return ()
    paths, churn = run["paths"], run["churn"]
    if not isinstance(churn, list) or len(churn) != len(paths):
        raise _malformed("churn must align with paths")
    if churn and churn[0] is not None:
        raise _malformed("the first step cannot have churn")
    return tuple(
        _read_churn_pair(before, after, value)
        for (before, after), value in zip(pairwise(paths), churn[1:], strict=True)
        if value is not None
    )


def _read_churn_pair(before: Any, after: Any, value: Any) -> ChurnPair:  # noqa: ANN401 - decoded JSON
    if before is None or after is None:
        raise _malformed("churn needs a snapshot at both adjacent steps")
    if not isinstance(value, dict):
        raise _malformed(f"{after}: churn must be a flat mapping")
    try:
        # Decoded JSON objects always have string keys.
        result = validate_churn(cast("dict[str, object]", value))
    except ValueError as exc:
        raise _malformed(f"{after}: {exc}") from exc
    return (Path(before), Path(after)), result


def _read_entry(path: Any, snapshot: Any) -> tuple[Path, Report]:  # noqa: ANN401 - decoded JSON
    if not isinstance(path, str) or not isinstance(snapshot, dict):
        raise _malformed("each path needs one snapshot")
    for group, result in snapshot.items():
        if not isinstance(result, dict):
            raise _malformed(f"{path}: metric {group!r} must be a flat mapping")
    report = cast("Report", snapshot)
    validate_report(report)
    return Path(path), report


def _malformed(reason: str) -> ValueError:
    return ValueError(f"malformed embedded report data: {reason}")


def _headlines(trend: AlignedTrend) -> AlignedTrend:
    """Select declared headline series in metric order, keeping complete reports."""
    metrics = _headline_metrics()
    runs = []
    for run in trend.trends:
        series = {item.metric: item for item in run.series}
        # Indexing, not filtering: a missing headline is an error, never omitted.
        runs.append(replace(run, series=tuple(series[metric] for metric in metrics)))
    return AlignedTrend(trend.steps, tuple(runs))


def _headline_metrics() -> tuple[str, ...]:
    return (
        *(
            f"{group}.{field}"
            for group, fields in REPORT_HEADLINES.items()
            for field in fields
        ),
        *(f"churn.{field}" for field in Churn.headline_fields),
    )


def _payload(
    trend: AlignedTrend,
    series_trends: tuple[tuple[_SeriesTrend, ...], ...],
    summaries: tuple[_TauSummary, ...],
) -> dict[str, object]:
    return {
        "labels": trend.steps,
        "runs": tuple(
            _run_payload(run, run_trends)
            for run, run_trends in zip(trend.trends, series_trends, strict=True)
        ),
        "summaries": {
            series.metric: asdict(summary)
            for series, summary in zip(
                trend.trends[0].series, summaries, strict=True
            )
        },
        "units": {
            **{group: dict(fields) for group, fields in REPORT_UNITS.items()},
            "churn": dict(Churn.units),
        },
    }


def _run_payload(
    run: Trend, run_trends: tuple[_SeriesTrend, ...]
) -> dict[str, object]:
    return {
        "name": run.name,
        "paths": tuple(
            None if path is None else str(path) for path in run.paths
        ),
        "series": tuple(
            {
                "metric": series.metric,
                "unit": series.unit,
                "values": series.values,
                "differences": series.differences,
                "tau": series_trend.tau,
            }
            for series, series_trend in zip(run.series, run_trends, strict=True)
        ),
        "snapshots": tuple(
            None if report is None else serialize_report(report)
            for report in run.snapshots
        ),
        "comparisons": tuple(
            None if report is None else serialize_report(report)
            for report in run.comparisons
        ),
        "churn": tuple(
            None if result is None else dict(result) for result in run.churn
        ),
    }


def _groups(
    trend: AlignedTrend, summaries: tuple[_TauSummary, ...]
) -> tuple[_Group, ...]:
    headlines = frozenset(_headline_metrics())
    sections_by_group: dict[str, list[_Section]] = {}
    for index, series in enumerate(trend.trends[0].series):
        sections_by_group.setdefault(
            series.metric.partition(".")[0], []
        ).append(
            _Section(
                metric=series.metric,
                plot_id=f"plot-{index}",
                unit="percent" if series.unit == "fraction" else series.unit,
                all_unavailable=all(
                    value is None
                    for run in trend.trends
                    for value in run.series[index].values
                ),
                summary=_summary_text(summaries[index]),
                headline=series.metric in headlines,
            )
        )
    return tuple(
        _Group(name, tuple(sections))
        for name, sections in sections_by_group.items()
    )


def _series_trend(series: TrendSeries) -> _SeriesTrend:
    observed = tuple(value for value in series.values if value is not None)
    if len(observed) < 2:  # noqa: PLR2004 - correlation requires two observations
        return _SeriesTrend(tau=None, flat=False)
    if len(set(observed)) == 1:
        return _SeriesTrend(tau=None, flat=True)
    # Kendall τ depends only on order, so positions among the observed values
    # stand in for the declared steps that remain after omitting gaps.
    statistic = float(
        kendalltau(range(len(observed)), observed, method="auto").statistic
    )
    return _SeriesTrend(
        tau=statistic if math.isfinite(statistic) else None, flat=False
    )


def _summarize(series_trends: tuple[_SeriesTrend, ...]) -> _TauSummary:
    coefficients = tuple(
        item.tau for item in series_trends if item.tau is not None
    )
    # Flat series count as zero trend here; series too short to rank never do.
    flat_adjusted = coefficients + tuple(
        0.0 for item in series_trends if item.flat
    )
    return _TauSummary(
        series=len(series_trends),
        contributors=len(coefficients),
        mean=sum(coefficients) / len(coefficients) if coefficients else None,
        median=median(coefficients) if coefficients else None,
        flat_adjusted_contributors=len(flat_adjusted),
        flat_adjusted_mean=(
            sum(flat_adjusted) / len(flat_adjusted) if flat_adjusted else None
        ),
        flat_adjusted_median=median(flat_adjusted) if flat_adjusted else None,
    )


def _summary_text(summary: _TauSummary) -> str:
    def shown(coefficient: float | None) -> str:
        return "N/A" if coefficient is None else f"{coefficient:.2f}"

    if summary.series == 1:
        return f"τ: {shown(summary.mean)}"
    return (
        f"τ ({summary.contributors}/{summary.series} series): "
        f"mean {shown(summary.mean)}, median {shown(summary.median)} · "
        f"flat-adjusted ({summary.flat_adjusted_contributors}/{summary.series} series): "
        f"mean {shown(summary.flat_adjusted_mean)}, "
        f"median {shown(summary.flat_adjusted_median)}"
    )


def _bundled_script(relative_path: str) -> Markup:
    source = (
        resources.files("scb_check.reporting")
        .joinpath("static", relative_path)
        .read_text("utf-8")
    )
    # Only fixed packaged scripts are trusted. HTML's script parser ignores JS string boundaries.
    return Markup(  # noqa: S704 - fixed packaged assets only
        _SCRIPT_END.sub(lambda match: r"<\/" + match.group()[2:], source)
    )
