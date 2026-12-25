"""Compose and present comparisons without source access or analysis execution."""

from collections.abc import Mapping
from types import MappingProxyType

from scb_check.metrics.churn import Churn
from scb_check.models import AnalysisResult
from scb_check.models import FileChurn
from scb_check.models import MetricResult
from scb_check.models import Report
from scb_check.models import ReportValue
from scb_check.reporting.formatting import format_measurement
from scb_check.reporting.score import REPORT_UNITS
from scb_check.reporting.score import compute_report
from scb_check.reporting.score import report_unit
from scb_check.reporting.score import validate_report
from scb_check.reporting.score import validate_report_value


def compute_diff_report(
    before: AnalysisResult, after: AnalysisResult
) -> dict[str, Report]:
    """Compose snapshots and their signed later-minus-earlier differences."""
    earlier, later = compute_report(before), compute_report(after)
    return {
        "before": earlier,
        "after": later,
        "diff": compare_reports(earlier, later),
    }


def compare_reports(before: Report, after: Report) -> Report:
    """Subtract corresponding flat results, zero-filling only absent language counts."""
    validate_report(before)
    validate_report(after)
    if before.keys() != after.keys():
        raise ValueError("missing corresponding metric groups")
    difference: dict[str, MetricResult] = {}
    for group, earlier in before.items():
        later = after[group]
        all_fields = earlier.keys() | later.keys()
        language_fields = {
            field
            for field in all_fields
            if group == "syntax"
            and field.partition(".")[0]
            and field.partition(".")[2] in REPORT_UNITS["syntax"]
        }
        if (earlier.keys() ^ later.keys()) - language_fields:
            raise ValueError(f"missing corresponding fields in {group!r}")
        fields = [
            *(field for field in earlier if field not in language_fields),
            *sorted(
                language_fields,
                key=lambda field: (
                    field.partition(".")[0],
                    tuple(REPORT_UNITS["syntax"]).index(field.partition(".")[2]),
                ),
            ),
        ]
        values: dict[str, ReportValue] = {}
        for field in fields:
            # Only language fields can be missing after contract validation.
            first, second = earlier.get(field, 0), later.get(field, 0)
            values[field] = (
                None if first is None or second is None else second - first
            )
        difference[group] = MappingProxyType(values)
    validate_report(difference)
    return MappingProxyType(difference)


def render_comparison(before: Report, after: Report, diff: Report) -> str:
    """Format units supplied by metrics, keeping unknowns and zero differences visible."""
    rows = ["metric | before | after | diff (after - before)"]
    for group, result in diff.items():
        for field, difference in result.items():
            unit = report_unit(group, field)
            earlier, later = before[group].get(field), after[group].get(field)
            rows.append(
                f"{group}.{field} | {format_measurement(earlier, unit, precision=2)} | {format_measurement(later, unit, precision=2)} | {format_measurement(difference, unit, difference=True, precision=2)}"
            )
    return "\n".join(rows)


def compute_churn(changes: tuple[FileChurn, ...]) -> MetricResult:
    """Compute relative churn of the later tree against the earlier baseline."""
    return Churn().compute(changes)


def validate_churn(result: Mapping[str, object]) -> MetricResult:
    """Return a read-only copy of a churn result after checking its contract.

    It must hold exactly the fields of `Churn.units`, each a finite number or
    `None`; anything else raises `ValueError`.
    """
    if missing := Churn.units.keys() - result.keys():
        raise ValueError(f"missing churn fields: {sorted(missing)!r}")
    if extra := result.keys() - Churn.units.keys():
        raise ValueError(f"unknown churn fields: {sorted(extra, key=str)!r}")
    return MappingProxyType(
        {
            field: validate_report_value(f"churn.{field}", result[field])
            for field in Churn.units
        }
    )


def render_churn(result: MetricResult) -> str:
    """Format churn values with units declared by `Churn`."""
    rows = ["metric | churn (after against before)"]
    rows.extend(
        f"churn.{field} | {format_measurement(value, Churn.units[field], precision=2)}"
        for field, value in result.items()
    )
    return "\n".join(rows)
