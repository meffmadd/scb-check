"""Pair two analyses' files by relative path and count SLOC line changes."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from scb_check.analysis.tree_diff import pair_sloc_changes
from scb_check.analysis.tree_diff import pair_sloc_texts
from scb_check.analysis.tree_diff import sloc_texts
from scb_check.models import AnalysisResult
from scb_check.models import FileChurn
from scb_check.pipeline import analyze_files


def _analyze(root: Path, files: dict[str, str]) -> AnalysisResult:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return analyze_files(tuple(root / name for name in files), disable_sg=True)


def test_pairs_by_relative_path_in_sorted_order(tmp_path: Path) -> None:
    """Each relative path appears once, sorted, with later-tree SLOC or `None`."""
    before_root, after_root = tmp_path.resolve() / "a", tmp_path.resolve() / "b"
    before = _analyze(before_root, {"z.py": "x = 1\n", "pkg/m.py": "y = 1\n"})
    after = _analyze(after_root, {"z.py": "x = 2\n", "b.ts": "const b = 1;\n"})

    changes = pair_sloc_changes(before, after, before_root, after_root)

    assert changes == (
        FileChurn(Path("b.ts"), 1, added_loc=1, changed_loc=0, deleted_loc=0),
        FileChurn(Path("pkg/m.py"), None, added_loc=0, changed_loc=0, deleted_loc=1),
        FileChurn(Path("z.py"), 1, added_loc=0, changed_loc=1, deleted_loc=0),
    )


def test_file_outside_its_root_pairs_by_absolute_path(tmp_path: Path) -> None:
    """A file not under its tree root keeps its absolute path instead of failing."""
    shared = tmp_path / "shared"
    before = _analyze(shared, {"common.py": "x = 1\n"})
    after = _analyze(shared, {"common.py": "x = 1\n"})

    changes = pair_sloc_changes(
        before, after, tmp_path / "earlier", tmp_path / "later"
    )

    assert changes == (
        FileChurn(
            path=(shared / "common.py").resolve(),
            total_loc=1,
            added_loc=0,
            changed_loc=0,
            deleted_loc=0,
        ),
    )


def test_missing_line_text_never_matches_or_raises(tmp_path: Path) -> None:
    """A SLOC number beyond the retained text counts as changed rather than crashing."""
    before_root, after_root = tmp_path.resolve() / "a", tmp_path.resolve() / "b"
    before = _analyze(before_root, {"m.py": "x = 1\ny = 2\n"})
    after = _analyze(after_root, {"m.py": "x = 1\ny = 2\n"})
    truncated = replace(
        after,
        source_lines_by_file={
            file: lines[:1] for file, lines in after.source_lines_by_file.items()
        },
    )

    (change,) = pair_sloc_changes(before, truncated, before_root, after_root)

    assert change.total_loc == 2
    assert (change.added_loc, change.changed_loc, change.deleted_loc) == (0, 1, 0)


def test_pairing_projections_equals_pairing_analyses(tmp_path: Path) -> None:
    """Projections retain everything churn needs from each analysis."""
    before_root, after_root = tmp_path.resolve() / "a", tmp_path.resolve() / "b"
    before = _analyze(
        before_root,
        {"keep.py": "x = 1\n# note\ny = 2\n", "gone.py": "z = 1\n", "m.ts": "const a = 1;\n"},
    )
    after = _analyze(
        after_root,
        {"keep.py": "x = 1\ny = 3\nw = 4\n", "new.py": "q = 1\n", "m.ts": "const a = 1;\n"},
    )
    earlier, later = sloc_texts(before, before_root), sloc_texts(after, after_root)

    assert earlier[Path("keep.py")] == ("x = 1", "y = 2")
    assert set(later) == {Path("keep.py"), Path("new.py"), Path("m.ts")}
    assert pair_sloc_texts(earlier, later) == pair_sloc_changes(
        before, after, before_root, after_root
    )
    assert pair_sloc_texts(later, later) == tuple(
        FileChurn(path, len(lines), added_loc=0, changed_loc=0, deleted_loc=0)
        for path, lines in sorted(later.items(), key=lambda item: item[0].as_posix())
    )


def test_unequal_changed_blocks_split_into_changed_plus_surplus() -> None:
    """A block of `a` old and `b` new lines is `min(a, b)` changed plus the surplus."""
    grown = pair_sloc_texts(
        {Path("m.py"): ("keep", "old")}, {Path("m.py"): ("keep", "new 1", "new 2", "new 3")}
    )
    shrunk = pair_sloc_texts(
        {Path("m.py"): ("keep", "old 1", "old 2", "old 3")}, {Path("m.py"): ("keep", "new")}
    )

    assert grown == (FileChurn(Path("m.py"), 4, added_loc=2, changed_loc=1, deleted_loc=0),)
    assert shrunk == (FileChurn(Path("m.py"), 2, added_loc=0, changed_loc=1, deleted_loc=2),)
