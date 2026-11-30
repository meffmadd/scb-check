"""Verbosity reports the full flagged union and an ast-grep-only share."""

from pathlib import Path

from scb_check.metrics.verbosity import Verbosity
from scb_check.models import FileLineSet
from scb_check.models import LineGroups

A, B = Path("a.py"), Path("b.py")


def _lines(*entries: tuple[Path, set[int]]) -> tuple[FileLineSet, ...]:
    return tuple(FileLineSet.from_parts(file, lines) for file, lines in entries)


def test_ast_grep_share_excludes_clone_and_structural_lines() -> None:
    """Only ast-grep lines raise the ast-grep share; the score keeps the union."""
    result = Verbosity().compute(
        LineGroups(
            total_loc_by_file=((A, 10), (B, 10)),
            clone_sloc_lines_by_file=_lines((A, {1, 2, 3, 4}), (B, {1})),
            ast_sloc_lines_by_file=_lines((A, {4, 5}), (B, {1, 2})),
            structural_sloc_lines_by_file=_lines((A, {5, 6}), (B, {2, 3})),
        ),
        (),
    )

    assert result["ast_grep_score"] == 4 / 20
    assert result["score"] == 9 / 20


def test_clone_only_codebase_has_zero_ast_grep_share() -> None:
    """A codebase flagged only by clones measures zero ast-grep share."""
    result = Verbosity().compute(
        LineGroups(
            total_loc_by_file=((A, 4),),
            clone_sloc_lines_by_file=_lines((A, {1, 2})),
        ),
        (),
    )

    assert result["score"] == 0.5
    assert result["ast_grep_score"] == 0.0


def test_zero_sloc_zeroes_ast_grep_share() -> None:
    """Zero SLOC zeroes the share instead of dividing by zero."""
    result = Verbosity().compute(
        LineGroups(
            total_loc_by_file=((A, 0),),
            ast_sloc_lines_by_file=_lines((A, {1})),
        ),
        (),
    )

    assert result["ast_grep_score"] == 0.0


def test_ast_grep_share_is_a_headline_after_score() -> None:
    """Both shares are headlines, with the full union first."""
    assert Verbosity.headline_fields == ("score", "ast_grep_score")
