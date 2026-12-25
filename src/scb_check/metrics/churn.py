"""Relative code churn: SLOC changed between an earlier and a later tree.

Churn is a pairwise measure of two snapshots, not a snapshot metric. It is
reported by `scb-check diff` and plotted by `scb-check report` (each step
against the previous step of its series), but it is not part of check JSON or
of any snapshot `Report`.
"""

from types import MappingProxyType
from typing import ClassVar

from scb_check.metrics.base import Metric
from scb_check.metrics.units import Unit
from scb_check.models import FileChurn
from scb_check.models import MetricResult


class Churn(Metric[[tuple[FileChurn, ...]]]):
    """Report the rework share of a step plus relative churn M1, M2, M3 and M7.

    Every SLOC line a step touches is exactly one of:

    - added: a new line that replaces nothing;
    - changed: an existing line that was rewritten;
    - deleted: an existing line that was removed.

    Headline field, this tool's own ratio of those three counts:

    - `rework_share` =
      `(changed_loc + deleted_loc) / (added_loc + changed_loc + deleted_loc)`

    It is the share of touched lines that rewrote or removed existing code
    rather than adding new code: 0 for a step that only appends, 1 for a step
    that only rewrites or removes. In the paper's terms, churned LOC is
    `added_loc + changed_loc` and the denominator is its "lines worked on"
    (churned LOC plus deleted LOC), so `rework_share` is one minus the added
    share of the lines worked on. It does not depend on the size of the tree.

    Supporting fields M1, M2, M3 and M7 of Nagappan & Ball:

    - `churned_loc_share` (M1) = `churned_loc / total_loc`
    - `deleted_loc_share` (M2) = `deleted_loc / total_loc`
    - `files_churned_share` (M3) = `files_churned / file_count`
    - `churned_to_deleted_ratio` (M7) = `churned_loc / deleted_loc`

    They are not headlines because the paper compares many binaries at one
    release; along one growing tree M1 falls as the tree grows and mostly
    restates growth.

    The paper measures a binary: total LOC and file count describe the files
    of its new version, churned LOC is "the sum of the added and changed
    lines", and deleted LOC the lines deleted from the baseline, both found by
    a file comparison utility like `diff`. Where the paper leaves the
    counting open, this tool chooses:

    - The whole later tree is the binary and the earlier tree its baseline,
      so the measures are not symmetric in their two trees.
    - A line of code is a parser SLOC line, as in verbosity. `total_loc` and
      `file_count` therefore equal the later tree's `verbosity.total_loc` and
      `verbosity.files_scanned`. Blank and comment lines never count.
    - A changed line counts once, as changed, never also as deleted; deleted
      lines are only the surplus of old over new lines in a changed block
      (the `diffstat -m` reading). Pairing and line comparison are defined in
      `scb_check.analysis.tree_diff`.
    - A file only in the earlier tree adds deleted LOC but is in neither
      `file_count` nor `files_churned`. `files_churned` counts later-tree
      files with any added, changed or deleted SLOC, so M3 is within [0, 1].
    - Undefined ratios are `None`: `rework_share` when no line was added,
      changed or deleted, M1 and M2 without later-tree SLOC, M3 without
      later-tree files, and M7 without deleted SLOC. Counts are always
      integers.

    Limitations: files pair by relative path with no rename or move
    detection, so a moved file counts as deleted plus added and raises
    `rework_share`; a file that failed to parse on one side looks added or
    removed. M4, M5, M6 and M8 are not reported because they need churn
    counts and weeks of change history that two snapshots do not carry.

    Nagappan & Ball (2005), "Use of relative code churn measures to predict
    system defect density", ICSE '05, pp. 284-292, section 3, printed p. 286 /
    PDF p. 3: https://doi.org/10.1145/1062455.1062514
    """

    units: ClassVar[dict[str, Unit]] = {
        "rework_share": "fraction",
        "churned_loc_share": "fraction",
        "deleted_loc_share": "fraction",
        "files_churned_share": "fraction",
        "churned_to_deleted_ratio": "ratio",
        "total_loc": "lines",
        "churned_loc": "lines",
        "added_loc": "lines",
        "changed_loc": "lines",
        "deleted_loc": "lines",
        "file_count": "files",
        "files_churned": "files",
    }
    headline_fields: ClassVar[tuple[str, ...]] = ("rework_share",)

    def compute(self, changes: tuple[FileChurn, ...]) -> MetricResult:
        """Sum paired file facts and divide, leaving zero denominators unavailable."""
        later_files = [change for change in changes if change.total_loc is not None]
        total_loc = sum(change.total_loc or 0 for change in later_files)
        added_loc = sum(change.added_loc for change in changes)
        changed_loc = sum(change.changed_loc for change in changes)
        deleted_loc = sum(change.deleted_loc for change in changes)
        churned_loc = added_loc + changed_loc
        file_count = len(later_files)
        files_churned = sum(
            1
            for change in later_files
            if change.added_loc or change.changed_loc or change.deleted_loc
        )
        return MappingProxyType(
            {
                "rework_share": _ratio(
                    changed_loc + deleted_loc, added_loc + changed_loc + deleted_loc
                ),
                "churned_loc_share": _ratio(churned_loc, total_loc),
                "deleted_loc_share": _ratio(deleted_loc, total_loc),
                "files_churned_share": _ratio(files_churned, file_count),
                "churned_to_deleted_ratio": _ratio(churned_loc, deleted_loc),
                "total_loc": total_loc,
                "churned_loc": churned_loc,
                "added_loc": added_loc,
                "changed_loc": changed_loc,
                "deleted_loc": deleted_loc,
                "file_count": file_count,
                "files_churned": files_churned,
            }
        )


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None
