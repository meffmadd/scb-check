"""Score rule sets: per-snapshot `ast_grep_score`, per-series τ and summaries.

A rule set is any combination of native rule ids and candidate rule files. Its
flagged lines per file are the union of its rules' lines, intersected with the
file's SLOC lines; a snapshot's score is flagged lines over its total SLOC
(0 when it has none), exactly as `verbosity.ast_grep_score` with `--include-all`.
"""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from autoresearch.scorer.candidates import candidate_lines
from autoresearch.scorer.manifests import Series
from autoresearch.scorer.store import ContentRecord
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.trend import SeriesTrend
from autoresearch.scorer.trend import TauSummary
from autoresearch.scorer.trend import series_trend
from autoresearch.scorer.trend import summarize

_CANDIDATE_SUFFIXES = (".yml", ".yaml")


@dataclass(frozen=True, slots=True)
class RuleSet:
    """Native rule ids and candidate rule files scored together."""

    native: frozenset[str] = frozenset()
    candidates: tuple[Path, ...] = ()
    label: str = ""


@dataclass(frozen=True, slots=True)
class SnapshotValue:
    """Total and flagged SLOC of one snapshot under one rule set."""

    total_loc: int
    flagged_loc: int

    @property
    def score(self) -> float:
        """`ast_grep_score`: flagged over total SLOC, 0 without SLOC."""
        return self.flagged_loc / self.total_loc if self.total_loc else 0.0


@dataclass(frozen=True, slots=True)
class SeriesResult:
    """Values per declared step (`None` for gaps) and the trend of one series."""

    series: Series
    values: tuple[float | None, ...]
    flagged_loc: int
    trend: SeriesTrend

    @property
    def fires(self) -> bool:
        """Whether the rule set flags at least one line in this series."""
        return self.flagged_loc > 0


@dataclass(frozen=True, slots=True)
class Evaluation:
    """A rule set scored over selected series."""

    rule_set: RuleSet
    series: tuple[SeriesResult, ...]
    snapshots: Mapping[Path, SnapshotValue]

    @property
    def summary(self) -> TauSummary:
        """Summary over every selected series."""
        return summarize([result.trend for result in self.series])

    def manifest_summaries(self) -> dict[str, TauSummary]:
        """Summary per manifest over its selected series, in declared order."""
        names = dict.fromkeys(result.series.manifest for result in self.series)
        return {
            name: summarize(
                [r.trend for r in self.series if r.series.manifest == name]
            )
            for name in names
        }

    @property
    def contributions(self) -> tuple[float | None, ...]:
        """Per-series value in the flat-adjusted mean, `None` when excluded."""
        return tuple(result.trend.contribution for result in self.series)


def parse_rule_set(spec: str, native_ids: Sequence[str]) -> RuleSet:
    """Parse a comma-separated rule-set spec, applied left to right.

    Tokens: `native` (every native rule), a native rule id, `-ID` (remove a
    native rule), a path to a candidate rule file (`.yml` / `.yaml`, or any
    item containing `/`), and `none` or nothing for the empty set.
    """
    known = frozenset(native_ids)
    native: set[str] = set()
    candidates: list[Path] = []
    for item in (part.strip() for part in spec.split(",")):
        _apply_item(item, known, native, candidates)
    return RuleSet(frozenset(native), tuple(dict.fromkeys(candidates)), spec)


def _apply_item(
    item: str, known: frozenset[str], native: set[str], candidates: list[Path]
) -> None:
    removed = item.removeprefix("-")
    match item:
        case "" | "none":
            pass
        case "native":
            native.update(known)
        case _ if item.startswith("-") and removed in known:
            native.discard(removed)
        case _ if item.endswith(_CANDIDATE_SUFFIXES) or "/" in item:
            candidates.append(_candidate_path(item))
        case _ if item in known:
            native.add(item)
        case _:
            raise ValueError(
                f"unknown native rule id or candidate file: {item!r}"
            )


def _candidate_path(item: str) -> Path:
    path = Path(item).resolve()
    if not path.is_file():
        raise ValueError(f"candidate rule file does not exist: {path}")
    return path


def select_series(
    corpus: Corpus, selectors: Sequence[str] = ()
) -> tuple[Series, ...]:
    """Every series, or those named `manifest:series`, in declared order."""
    if not selectors:
        return corpus.series
    known = {series.key: series for series in corpus.series}
    if unknown := sorted(set(selectors) - known.keys()):
        raise ValueError(f"unknown series (use manifest:series): {unknown!r}")
    chosen = set(selectors)
    return tuple(series for series in corpus.series if series.key in chosen)


def evaluate(
    corpus: Corpus, rule_set: RuleSet, series: Sequence[Series]
) -> Evaluation:
    """Score `rule_set` on every snapshot of `series` and rank each series."""
    paths = tuple(
        dict.fromkeys(
            path for item in series for path in item.paths if path is not None
        )
    )
    content_ids = {
        cid for path in paths for _, cid in corpus.snapshots[path].files
    }
    candidate_maps = tuple(
        candidate_lines(corpus, rule_file, content_ids)
        for rule_file in rule_set.candidates
    )
    flagged = {
        cid: _flagged_count(
            corpus.contents[cid],
            rule_set.native,
            tuple(found.get(cid, frozenset()) for found in candidate_maps),
        )
        for cid in content_ids
    }
    snapshots = {
        path: SnapshotValue(
            total_loc=corpus.snapshots[path].total_loc,
            flagged_loc=sum(
                flagged[cid] for _, cid in corpus.snapshots[path].files
            ),
        )
        for path in paths
    }
    return Evaluation(
        rule_set,
        tuple(_series_result(item, snapshots) for item in series),
        snapshots,
    )


def _series_result(
    series: Series, snapshots: Mapping[Path, SnapshotValue]
) -> SeriesResult:
    observed = [snapshots[path] for path in series.paths if path is not None]
    values = tuple(
        None if path is None else snapshots[path].score for path in series.paths
    )
    return SeriesResult(
        series=series,
        values=values,
        flagged_loc=sum(snapshot.flagged_loc for snapshot in observed),
        trend=series_trend(values),
    )


def _flagged_count(
    content: ContentRecord,
    native: frozenset[str],
    candidate_lines: tuple[frozenset[int], ...],
) -> int:
    lines: set[int] = set()
    for rule, covered in content.rules.items():
        if rule in native:
            lines |= covered
    for covered in candidate_lines:
        lines |= covered
    return len(lines)
