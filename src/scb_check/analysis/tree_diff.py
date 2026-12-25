"""Pair two analyses' files by relative path and count changed SLOC lines.

Only facts both analyses already retain are used: each module's parser SLOC
line numbers and the file's retained source lines. Nothing is read or parsed
again.

## Pairing

Files pair by their path relative to their own tree root, with no rename or
move detection: a moved file is one removed file plus one added file. A file
that is not under its root (possible only for library callers, since the
walker resolves the root and skips symlinks) keeps its absolute path, so it
still counts and pairs only with the same physical path in the other tree.
A file that failed to read or parse on one side is absent from that side's
analysis, so it looks added or removed.

## Line changes

Within a paired file, the ordered SLOC line texts of both versions are
compared with `difflib.SequenceMatcher(..., autojunk=False)`. Text is
compared exactly, indentation and trailing comments included, without the
line terminator. Blank, comment, and docstring lines are not SLOC and never
participate, so an edit confined to them is no change. Opcodes count as:

- `insert`: every new line is added;
- `delete`: every old line is deleted;
- `replace` of `a` old lines by `b` new lines: `min(a, b)` changed, plus
  `b - a` added or `a - b` deleted, so a changed line counts once.

Churned lines are added plus changed lines. A file only in the later tree
has all its SLOC added; a file only in the earlier tree has all its SLOC
deleted.

SLOC line numbers and the retained source lines both number lines as
`str.splitlines()` does, so form feeds and other Unicode line boundaries do
not misalign them. A SLOC number without retained text, which current
parsers never produce, compares unequal to every line and so counts as
changed rather than failing or matching.

## Projections

`sloc_texts` projects one analysis to those ordered texts per relative path
and `pair_sloc_texts` pairs two projections, so a caller comparing many
snapshots can keep projections instead of whole analyses.
`pair_sloc_changes` is exactly their composition.
"""

from difflib import SequenceMatcher
from itertools import count
from pathlib import Path
from types import MappingProxyType

from scb_check.models import AnalysisResult
from scb_check.models import FileChurn
from scb_check.models import SlocTexts

# Retained lines come from `str.splitlines()` and so never contain a line
# break; numbering keeps every missing text distinct from every other one.
_MISSING_TEXT = count()


def pair_sloc_changes(
    before: AnalysisResult,
    after: AnalysisResult,
    before_root: Path,
    after_root: Path,
) -> tuple[FileChurn, ...]:
    """Return churn facts for every file in either tree, sorted by path.

    `before` is the baseline analysis of `before_root` and `after` the new
    version analysed from `after_root`; both roots must be resolved, as
    analysed file paths are.
    """
    return pair_sloc_texts(
        sloc_texts(before, before_root), sloc_texts(after, after_root)
    )


def sloc_texts(analysis: AnalysisResult, root: Path) -> SlocTexts:
    """Project one analysis to the ordered SLOC line texts of each file.

    Keys are paths relative to the resolved `root`, or absolute for a file
    outside it. The projection is all that churn needs from an analysis, so
    callers can retain it without the analysis itself.
    """
    # Each parsed physical file contributes exactly one module.
    texts: dict[Path, tuple[str, ...]] = {}
    for module in analysis.project.modules:
        lines = analysis.source_lines_by_file.get(module.file, ())
        path = (
            module.file.relative_to(root)
            if module.file.is_relative_to(root)
            else module.file
        )
        texts[path] = tuple(
            lines[number - 1]
            if number <= len(lines)
            else f"\n{next(_MISSING_TEXT)}"
            for number in sorted(module.sloc_lines)
        )
    return MappingProxyType(texts)


def pair_sloc_texts(
    earlier: SlocTexts, later: SlocTexts
) -> tuple[FileChurn, ...]:
    """Return churn facts of `later` against the `earlier` baseline, sorted by path."""
    changes: list[FileChurn] = []
    for path in sorted(earlier.keys() | later.keys(), key=lambda path: path.as_posix()):
        old, new = earlier.get(path), later.get(path)
        added, changed, deleted = _count_changes(old or (), new or ())
        changes.append(
            FileChurn(
                path=path,
                total_loc=None if new is None else len(new),
                added_loc=added,
                changed_loc=changed,
                deleted_loc=deleted,
            )
        )
    return tuple(changes)


def _count_changes(
    old: tuple[str, ...], new: tuple[str, ...]
) -> tuple[int, int, int]:
    """Return added, changed and deleted line counts of `new` against `old`."""
    if old == new:
        # Most files are unchanged between snapshots; skip the quadratic matcher.
        return 0, 0, 0
    added = changed = deleted = 0
    matcher = SequenceMatcher(a=old, b=new, autojunk=False)
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag != "equal":
            old_lines, new_lines = old_end - old_start, new_end - new_start
            changed += min(old_lines, new_lines)
            added += max(0, new_lines - old_lines)
            deleted += max(0, old_lines - new_lines)
    return added, changed, deleted
