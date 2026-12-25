"""Shared immutable models for analysis and reporting."""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from scb_check.metrics.units import Unit
from scb_check.tree_walking.models import Language
from scb_check.tree_walking.models import ProjectIR
from scb_check.tree_walking.models import RuleFinding
from scb_check.tree_walking.models import SymbolIR

type AstGrepSeverity = Literal["info", "warning", "critical"]
type ReportValue = int | float | None
type MetricResult = Mapping[str, ReportValue]
type Report = Mapping[str, MetricResult]
type SourceLines = Mapping[Path, tuple[str, ...]]
# One tree's ordered SLOC line texts per path relative to its root (churn input).
type SlocTexts = Mapping[Path, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class TrendSeries:
    """Raw values and adjacent differences for one fully qualified metric field."""

    metric: str
    unit: Unit
    values: tuple[ReportValue, ...]
    differences: tuple[ReportValue, ...]


@dataclass(frozen=True, slots=True)
class SnapshotSeries:
    """Named source directories aligned to shared steps; `None` means omitted."""

    name: str
    paths: tuple[Path | None, ...]


@dataclass(frozen=True, slots=True)
class ReportProvenance:
    """What produced an HTML report's snapshots; reuse requires an exact match."""

    scb_check_version: str
    include_all: bool
    disable_sg: bool
    config_sha256: str


@dataclass(frozen=True, slots=True)
class Trend:
    """Ordered numerical snapshots and context, without analysis IR or chart options.

    `comparisons[i]` and `churn[i]` relate step `i` to step `i - 1` of the
    same series; both are `None` for the first step and next to a gap.
    """

    paths: tuple[Path | None, ...]
    series: tuple[TrendSeries, ...]
    snapshots: tuple[Report | None, ...]
    comparisons: tuple[Report | None, ...]
    churn: tuple[MetricResult | None, ...]
    name: str = ""


@dataclass(frozen=True, slots=True)
class AlignedTrend:
    """Independent named trends on one ordered categorical axis."""

    steps: tuple[str, ...]
    trends: tuple[Trend, ...]


@dataclass(frozen=True, slots=True)
class CloneBlock:
    """A duplicated syntax block found in one file."""

    file: Path
    start_line: int
    end_line: int
    group_hash: str
    instance_count: int
    other_instances: tuple[tuple[Path, int], ...]
    first_lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AstGrepHit:
    """An ast-grep rule match with source location and message."""

    file: Path
    line: int
    end_line: int
    col: int
    end_col: int
    rule_id: str
    matched_text: str
    message: str = ""
    severity: AstGrepSeverity = "warning"


@dataclass(frozen=True, slots=True)
class FileLineSet:
    """A file path paired with immutable 1-indexed line numbers."""

    file: Path
    lines: frozenset[int]

    @classmethod
    def from_parts(cls, file: Path, lines: Iterable[int]) -> FileLineSet:
        """Build a `FileLineSet` from line numbers."""
        return cls(file=file, lines=frozenset(lines))


@dataclass(frozen=True, slots=True)
class FindingGroups:
    """Analysis findings grouped by source."""

    clones: tuple[CloneBlock, ...] = ()
    ast_grep_hits: tuple[AstGrepHit, ...] = ()
    structural_findings: tuple[RuleFinding, ...] = ()
    high_cc_functions: tuple[SymbolIR, ...] = ()
    high_cog_functions: tuple[SymbolIR, ...] = ()
    all_functions: tuple[SymbolIR, ...] = ()


@dataclass(frozen=True, slots=True)
class LineGroups:
    """SLOC line sets used for scoring."""

    total_loc_by_file: tuple[tuple[Path, int], ...] = ()
    clone_sloc_lines_by_file: tuple[FileLineSet, ...] = ()
    ast_sloc_lines_by_file: tuple[FileLineSet, ...] = ()
    structural_sloc_lines_by_file: tuple[FileLineSet, ...] = ()


@dataclass(frozen=True, slots=True)
class FileChurn:
    """SLOC changes for one file path paired across an earlier and a later tree.

    `path` is relative to its tree root, or absolute for a file outside it.
    `total_loc` is the file's SLOC in the later tree, or `None` when the file
    exists only in the earlier tree. A line is added (new, replacing
    nothing), changed (an existing line rewritten) or deleted (an existing
    line removed): a block of `a` old lines replaced by `b` new lines is
    `min(a, b)` changed plus `b - a` added or `a - b` deleted lines.
    """

    path: Path
    total_loc: int | None
    added_loc: int
    changed_loc: int
    deleted_loc: int


@dataclass(frozen=True, slots=True)
class LanguageSyntaxSummary:
    """Syntax tree and node counts for one source language."""

    language: Language
    tree_count: int
    node_count: int


@dataclass(frozen=True, slots=True)
class Flags:
    """Sorted analysis findings and line sets used for reporting."""

    findings: FindingGroups = field(default_factory=FindingGroups)
    lines: LineGroups = field(default_factory=LineGroups)
    syntax_by_language: tuple[LanguageSyntaxSummary, ...] = ()


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    """Extracted analysis facts and source lines for reporting."""

    flags: Flags
    source_lines_by_file: SourceLines
    project: ProjectIR

    def __post_init__(self) -> None:
        """Copy `source_lines_by_file` into a read-only mapping."""
        object.__setattr__(
            self,
            "source_lines_by_file",
            MappingProxyType(dict(self.source_lines_by_file)),
        )
