"""Compose data-only snapshot reports and serialize them to plain mappings."""

from collections.abc import Mapping
from math import isfinite
from types import MappingProxyType

from scb_check.metrics.base import Metric
from scb_check.metrics.ca import AfferentCoupling
from scb_check.metrics.callers import DistinctCallers
from scb_check.metrics.categories import category_dependencies
from scb_check.metrics.cbo import CBO
from scb_check.metrics.ce import EfferentCoupling
from scb_check.metrics.cic import CIC
from scb_check.metrics.cog_erosion import CognitiveErosion
from scb_check.metrics.dac import DAC
from scb_check.metrics.erosion import Erosion
from scb_check.metrics.module_dependencies import ModuleCallDependencies
from scb_check.metrics.mpc import MPC
from scb_check.metrics.rfc import RFC
from scb_check.metrics.ric import RIC
from scb_check.metrics.syntax import Syntax
from scb_check.metrics.units import Unit
from scb_check.metrics.verbosity import Verbosity
from scb_check.models import AnalysisResult
from scb_check.models import Report
from scb_check.models import ReportValue

# Explicit presentation/schema composition, not a metric dispatcher.
_REPORT_METRICS: Mapping[str, type[Metric[...]]] = MappingProxyType(
    {
        "verbosity": Verbosity,
        "erosion": Erosion,
        "cog_erosion": CognitiveErosion,
        "syntax": Syntax,
        "cbo": CBO,
        "rfc": RFC,
        "mpc": MPC,
        "callers": DistinctCallers,
        "dac": DAC,
        "cic": CIC,
        "ric": RIC,
        "ca": AfferentCoupling,
        "ce": EfferentCoupling,
        "module_call_dependencies": ModuleCallDependencies,
    }
)
REPORT_UNITS: Mapping[str, Mapping[str, Unit]] = MappingProxyType(
    {group: metric.units for group, metric in _REPORT_METRICS.items()}
)
# Metric-declared default presentation; every other field is supporting.
REPORT_HEADLINES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {group: metric.headline_fields for group, metric in _REPORT_METRICS.items()}
)


def report_unit(group: str, field: str) -> Unit:
    """Look up metric-owned units, including dotted per-language syntax fields."""
    return REPORT_UNITS[group][field.rsplit(".", 1)[-1] if group == "syntax" else field]


def compute_report(analysis: AnalysisResult) -> Report:
    """Calculate explicitly composed metrics from extracted facts, without IO."""
    flags = analysis.flags
    findings = flags.findings
    dependencies = category_dependencies(analysis.project)
    return MappingProxyType(
        {
            "verbosity": Verbosity().compute(
                flags.lines, findings.structural_findings
            ),
            "erosion": Erosion().compute(
                findings.all_functions, findings.high_cc_functions
            ),
            "cog_erosion": CognitiveErosion().compute(
                findings.all_functions, findings.high_cog_functions
            ),
            "syntax": Syntax().compute(flags.syntax_by_language),
            "cbo": CBO().compute(analysis.project.modules),
            "rfc": RFC().compute(analysis.project),
            "mpc": MPC().compute(analysis.project.modules),
            "callers": DistinctCallers().compute(analysis.project.modules),
            "dac": DAC().compute(analysis.project.modules),
            "cic": CIC().compute(analysis.project.modules),
            "ric": RIC().compute(analysis.project.modules),
            "ca": AfferentCoupling().compute(dependencies),
            "ce": EfferentCoupling().compute(dependencies),
            "module_call_dependencies": ModuleCallDependencies().compute(analysis.project.modules),
        }
    )


def serialize_report(report: Report) -> dict[str, dict[str, ReportValue]]:
    """Return fresh JSON-compatible dictionaries, independent of `report`."""
    validate_report(report)
    return {group: dict(result) for group, result in report.items()}


def validate_report(report: Report) -> None:
    """Reject incomplete or nonnumerical reports at public reporting boundaries."""
    if missing := REPORT_UNITS.keys() - report.keys():
        raise ValueError(f"missing required metric groups: {sorted(missing)!r}")
    for group, result in report.items():
        if not isinstance(result, Mapping):
            raise TypeError(f"metric {group!r} must be a flat mapping")
        if missing := REPORT_UNITS.get(group, {}).keys() - result.keys():
            raise ValueError(
                f"missing required fields in {group!r}: {sorted(missing)!r}"
            )
        for field, value in result.items():
            validate_report_value(f"{group}.{field}", value)


def validate_report_value(name: str, value: object) -> ReportValue:
    """Return `value` if it is `None` or a finite non-`bool` `int`/`float`."""
    if value is None or (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        # Integers are always finite; `isfinite` would overflow on huge ones.
        and (isinstance(value, int) or isfinite(value))
    ):
        return value
    raise ValueError(f"{name} must be a finite number or None, got {value!r}")
