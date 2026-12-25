from collections.abc import MutableMapping
from pathlib import Path
from typing import cast

import pytest

from scb_check.metrics.churn import Churn
from scb_check.models import AnalysisResult
from scb_check.models import FileChurn
from scb_check.models import Flags
from scb_check.models import MetricResult
from scb_check.models import Report
from scb_check.models import ReportValue
from scb_check.models import SnapshotSeries
from scb_check.reporting.comparison import compare_reports
from scb_check.reporting.score import REPORT_UNITS
from scb_check.reporting.score import compute_report
from scb_check.reporting.score import serialize_report
from scb_check.reporting.trend import build_aligned_trend
from scb_check.reporting.trend import build_trend
from scb_check.tree_walking.models import ProjectIR


def test_ordered_values_and_adjacent_changes_cover_complete_reports() -> None:
    """Input positions, including repeats, retain all fields and comparator semantics."""
    reports = []
    for score in (0.2, 0.15, 0.15):
        report = serialize_report(
            compute_report(AnalysisResult(Flags(), {}, ProjectIR()))
        )
        report["verbosity"]["score"] = score
        reports.append(report)
    reports[2]["syntax"].update({"rust.node_count": 7, "rust.tree_count": 1})
    paths = (Path("last"), Path("first"), Path("first"))
    inputs = iter(reports)
    trend = build_trend(paths, lambda _path: next(inputs))
    series = {series.metric: series for series in trend.series}

    assert trend.paths == paths
    assert series["verbosity.score"].values == (0.2, 0.15, 0.15)
    assert series["verbosity.score"].differences[0] is None
    assert series["verbosity.score"].differences[1:] == pytest.approx(
        (-0.05, 0)
    )
    assert series["syntax.rust.node_count"].values == (None, None, 7)
    assert series["syntax.rust.node_count"].differences == (None, None, 7)
    assert series["syntax.rust.node_count"].unit == "nodes"
    assert series["ric.mean"].unit == "ratio"
    assert series["cbo.sum"].differences == (None, None, None)
    assert len(series) == len(trend.series)
    assert set(series) == {
        *(
            f"{group}.{field}"
            for group, fields in REPORT_UNITS.items()
            for field in fields
        ),
        "syntax.rust.node_count",
        "syntax.rust.tree_count",
        *(f"churn.{field}" for field in Churn.units),
    }
    assert trend.snapshots == tuple(reports)
    assert trend.comparisons == (
        None,
        compare_reports(reports[0], reports[1]),
        compare_reports(reports[1], reports[2]),
    )
    assert "rust.node_count" not in reports[0]["syntax"]
    for index, snapshot in enumerate(reports[1:], 1):
        comparison = compare_reports(reports[index - 1], snapshot)
        for item in trend.series:
            group, _, field = item.metric.partition(".")
            # Churn is no report group, so its differences stay unavailable.
            assert item.differences[index] == comparison.get(group, {}).get(field)
    assert (
        build_trend(paths, lambda _path: reports[0]).series[0].metric
        == "verbosity.score"
    )


def test_aligned_series_preserve_gaps_and_adjacent_deltas() -> None:
    """Unequal coverage cannot change alignment or bridge missing snapshots."""
    reports = {}
    for name, score, loc in (
        ("a", 0.2, 10),
        ("b", 0.4, 1000),
        ("c", 0.8, 20),
        ("d", 0.9, 30),
    ):
        report = serialize_report(
            compute_report(AnalysisResult(Flags(), {}, ProjectIR()))
        )
        report["verbosity"].update(score=score, total_loc=loc)
        reports[Path(name)] = report
    trend = build_aligned_trend(
        ("third", "first", "last", "empty"),
        (
            SnapshotSeries("problem-a", (Path("a"), None, Path("c"), None)),
            SnapshotSeries("problem-b", (Path("b"), Path("d"), None, None)),
        ),
        reports.__getitem__,
    )
    a, b = trend.trends
    score_a = next(s for s in a.series if s.metric == "verbosity.score")
    score_b = next(s for s in b.series if s.metric == "verbosity.score")
    assert score_a.values == (0.2, None, 0.8, None)
    assert score_a.differences == (None, None, None, None)
    assert score_b.values == (0.4, 0.9, None, None)
    assert score_b.differences == (None, 0.5, None, None)
    assert a.snapshots[1] is None
    assert trend.steps == ("third", "first", "last", "empty")
    assert (a.name, b.name) == ("problem-a", "problem-b")
    unavailable = next(
        s for s in b.series if s.metric == "rfc.sum"
    )
    assert unavailable.values == (None,) * 4
    assert unavailable.differences == (None,) * 4


def test_language_fields_align_across_series_without_inventing_observations() -> (
    None
):
    """A language observed in one series remains unavailable in its peers."""
    reports = {
        Path(name): serialize_report(
            compute_report(AnalysisResult(Flags(), {}, ProjectIR()))
        )
        for name in ("a", "b", "c")
    }
    reports[Path("c")]["syntax"].update(
        {"rust.node_count": 7, "rust.tree_count": 1}
    )
    trend = build_aligned_trend(
        ("1", "2", "3"),
        (
            SnapshotSeries("python", (Path("a"),) * 3),
            SnapshotSeries("mixed", (None, Path("b"), Path("c"))),
        ),
        reports.__getitem__,
    )
    python, mixed = (
        next(s for s in run.series if s.metric == "syntax.rust.node_count")
        for run in trend.trends
    )
    assert python.values == (None, None, None)
    assert python.differences == (None, None, None)
    assert mixed.values == (None, None, 7)
    assert mixed.differences == (None, None, 7)


@pytest.mark.parametrize("paths", [(), (Path("only"),)])
def test_too_few_paths_rejected_before_loading(paths: tuple[Path, ...]) -> None:
    """An invalid series cannot invoke source loading."""

    def load(_path: Path) -> Report:
        pytest.fail("must not load a short path list")

    with pytest.raises(ValueError, match="at least two"):
        build_trend(paths, load)


def test_missing_required_fields_are_not_unavailable_measurements() -> None:
    """A malformed report fails instead of inventing a null data point."""
    report = serialize_report(
        compute_report(AnalysisResult(Flags(), {}, ProjectIR()))
    )
    del report["verbosity"]["score"]
    with pytest.raises(ValueError, match="missing required fields"):
        build_trend((Path("a"), Path("b")), lambda _path: report)


def test_retained_context_is_read_only_and_independent_of_loader() -> None:
    """Mutable loader outputs cannot change an already built trend."""
    report = serialize_report(
        compute_report(AnalysisResult(Flags(), {}, ProjectIR()))
    )
    trend = build_trend((Path("a"), Path("b")), lambda _path: report)
    report["verbosity"]["score"] = 9
    assert trend.snapshots[0] is not None
    assert trend.snapshots[0]["verbosity"]["score"] == 0
    with pytest.raises(TypeError):
        cast(
            "MutableMapping[str, ReportValue]", trend.snapshots[0]["verbosity"]
        )["score"] = 7


def _empty_report() -> dict[str, dict[str, ReportValue]]:
    return serialize_report(compute_report(AnalysisResult(Flags(), {}, ProjectIR())))


def _churn(churned: int) -> dict[str, ReportValue]:
    changes = (FileChurn(Path("m.py"), 10, 0, churned, 0),)
    return dict(Churn().compute(changes))


def test_churn_relates_each_step_to_its_previous_step() -> None:
    """The first step has no churn; later steps carry what the loader measured."""
    paths = (Path("a"), Path("b"), Path("b"))
    measured = {
        (Path("a"), Path("b")): _churn(4),
        (Path("b"), Path("b")): _churn(0),
    }
    trend = build_trend(
        paths, lambda _path: _empty_report(), lambda *pair: measured[pair]
    )
    series = {item.metric: item for item in trend.series}

    assert trend.churn == (None, measured[paths[0], paths[1]], measured[paths[1], paths[2]])
    assert series["churn.churned_loc"].values == (None, 4, 0)
    assert series["churn.churned_loc_share"].values == (None, 0.4, 0.0)
    assert series["churn.rework_share"].values == (None, 1.0, None)
    assert series["churn.churned_to_deleted_ratio"].values == (None, None, None)


def test_gaps_interrupt_churn_on_both_sides_without_bridging() -> None:
    """A missing snapshot leaves its neighbours without churn; earlier steps are not paired."""
    asked: list[tuple[Path, Path]] = []

    def load_churn(before: Path, after: Path) -> MetricResult:
        asked.append((before, after))
        return _churn(1)

    trend = build_aligned_trend(
        ("1", "2", "3", "4", "5"),
        (SnapshotSeries("gap", (Path("a"), Path("b"), None, Path("d"), Path("e"))),),
        lambda _path: _empty_report(),
        load_churn,
    )
    (run,) = trend.trends
    assert sorted(asked) == [(Path("a"), Path("b")), (Path("d"), Path("e"))]
    assert [result is not None for result in run.churn] == [False, True, False, False, True]
    churned = next(item for item in run.series if item.metric == "churn.churned_loc")
    assert churned.values == (None, 1, None, None, 1)


def test_without_churn_loader_every_churn_value_is_unavailable() -> None:
    """Library callers without a churn source still get aligned, empty churn series."""
    trend = build_trend((Path("a"), Path("b")), lambda _path: _empty_report())
    assert trend.churn == (None, None)
    churn_series = [item for item in trend.series if item.metric.startswith("churn.")]
    assert len(churn_series) == len(Churn.units)
    assert all(item.values == (None, None) for item in churn_series)


def test_churn_series_follow_snapshot_series_with_units_and_no_differences() -> None:
    """Churn is already a between-step measure, so it is never subtracted again."""
    trend = build_trend(
        (Path("a"), Path("b"), Path("c")),
        lambda _path: _empty_report(),
        lambda _before, after: _churn(3 if after == Path("b") else 7),
    )
    metrics = [item.metric for item in trend.series]
    first_churn = metrics.index("churn.rework_share")
    assert all(not metric.startswith("churn.") for metric in metrics[:first_churn])
    churn_series = trend.series[first_churn:]
    assert [item.metric for item in churn_series] == [f"churn.{field}" for field in Churn.units]
    assert [item.unit for item in churn_series] == list(Churn.units.values())
    assert all(item.differences == (None, None, None) for item in churn_series)
    assert churn_series[6].metric == "churn.churned_loc"
    assert churn_series[6].values == (None, 3, 7)


def test_churn_leaves_snapshot_series_and_comparisons_unchanged() -> None:
    """Adding churn changes only churn: snapshots, comparisons and their series stay equal."""
    reports = {}
    for name, score in (("a", 0.1), ("b", 0.3)):
        report = _empty_report()
        report["verbosity"]["score"] = score
        reports[Path(name)] = report
    paths = (Path("a"), Path("b"))
    without = build_trend(paths, reports.__getitem__)
    with_churn = build_trend(paths, reports.__getitem__, lambda *_pair: _churn(2))

    assert with_churn.snapshots == without.snapshots
    assert with_churn.comparisons == without.comparisons
    assert with_churn.paths == without.paths
    assert with_churn.series[: -len(Churn.units)] == without.series[: -len(Churn.units)]
    assert all("churn" not in snapshot for snapshot in with_churn.snapshots if snapshot)


def _with(**changes: object) -> dict[str, object]:
    return {**_churn(1), **changes}


@pytest.mark.parametrize(
    ("result", "diagnostic"),
    [
        ({key: value for key, value in _churn(1).items() if key != "total_loc"}, "total_loc"),
        (_with(extra=1), "extra"),
        (_with(churned_loc=True), "churn.churned_loc"),
        (_with(churned_loc_share=float("nan")), "churn.churned_loc_share"),
        (_with(deleted_loc_share=float("inf")), "churn.deleted_loc_share"),
        (_with(total_loc="10"), "churn.total_loc"),
    ],
)
def test_invalid_churn_results_are_rejected(
    result: dict[str, object], diagnostic: str
) -> None:
    """Loader output must be exactly the declared churn fields with finite numbers."""
    with pytest.raises(ValueError, match=diagnostic):
        build_trend(
            (Path("a"), Path("b")),
            lambda _path: _empty_report(),
            lambda *_pair: cast("MetricResult", result),
        )


def test_retained_churn_is_read_only_and_independent_of_loader() -> None:
    """A mutable churn result cannot change an already built trend."""
    result = _churn(2)
    trend = build_trend(
        (Path("a"), Path("b")), lambda _path: _empty_report(), lambda *_pair: result
    )
    result["churned_loc"] = 99
    retained = trend.churn[1]
    assert retained is not None
    assert retained["churned_loc"] == 2
    with pytest.raises(TypeError):
        cast("MutableMapping[str, ReportValue]", retained)["churned_loc"] = 7
