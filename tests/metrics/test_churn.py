"""Rework share and relative churn measures over paired file facts."""

from pathlib import Path

from scb_check.metrics.churn import Churn
from scb_check.models import FileChurn


def _file(
    name: str, total_loc: int | None, added: int, changed: int, deleted: int
) -> FileChurn:
    return FileChurn(
        path=Path(name),
        total_loc=total_loc,
        added_loc=added,
        changed_loc=changed,
        deleted_loc=deleted,
    )


def test_measures_divide_added_changed_and_deleted_counts() -> None:
    """Removed files add deleted LOC but are outside the later tree's file count."""
    result = Churn().compute((
        _file("changed.py", 10, 2, 1, 1),
        _file("stable.py", 6, 0, 0, 0),
        _file("new.py", 4, 4, 0, 0),
        _file("removed.py", None, 0, 0, 5),
    ))

    assert dict(result) == {
        "rework_share": 7 / 13,
        "churned_loc_share": 7 / 20,
        "deleted_loc_share": 6 / 20,
        "files_churned_share": 2 / 3,
        "churned_to_deleted_ratio": 7 / 6,
        "total_loc": 20,
        "churned_loc": 7,
        "added_loc": 6,
        "changed_loc": 1,
        "deleted_loc": 6,
        "file_count": 3,
        "files_churned": 2,
    }


def test_rework_share_is_changed_plus_deleted_over_all_touched_lines() -> None:
    """Appending only is zero rework; rewriting or removing only is full rework."""
    appended = Churn().compute((_file("a.py", 40, 30, 0, 0),))
    rewritten = Churn().compute((_file("a.py", 10, 0, 4, 0),))
    mixed = Churn().compute((_file("a.py", 98, 90, 8, 2),))

    assert appended["rework_share"] == 0.0
    assert rewritten["rework_share"] == 1.0
    assert mixed["rework_share"] == 10 / 100


def test_rework_share_does_not_depend_on_tree_size() -> None:
    """The same edit in a larger untouched tree lowers M1 but not the rework share."""
    small = Churn().compute((_file("a.py", 12, 4, 2, 2),))
    large = Churn().compute((
        _file("a.py", 12, 4, 2, 2),
        _file("untouched.py", 1000, 0, 0, 0),
    ))

    assert small["rework_share"] == large["rework_share"] == 4 / 8
    assert small["churned_loc_share"] == 6 / 12
    assert large["churned_loc_share"] == 6 / 1012


def test_deletion_only_file_counts_as_churned() -> None:
    """A later-tree file that only lost lines is churned, so M3 counts it."""
    result = Churn().compute((_file("a.py", 2, 0, 0, 3),))

    assert result["files_churned"] == 1
    assert result["churned_to_deleted_ratio"] == 0.0
    assert result["rework_share"] == 1.0


def test_undefined_ratios_are_unavailable_not_zero() -> None:
    """Zero denominators give `None`, while counts stay integer zeros."""
    empty = Churn().compute(())
    removed_only = Churn().compute((_file("gone.py", None, 0, 0, 2),))
    unchanged = Churn().compute((_file("same.py", 3, 0, 0, 0),))

    assert dict(empty) == {
        "rework_share": None,
        "churned_loc_share": None,
        "deleted_loc_share": None,
        "files_churned_share": None,
        "churned_to_deleted_ratio": None,
        "total_loc": 0,
        "churned_loc": 0,
        "added_loc": 0,
        "changed_loc": 0,
        "deleted_loc": 0,
        "file_count": 0,
        "files_churned": 0,
    }
    assert removed_only["files_churned_share"] is None
    assert removed_only["deleted_loc"] == 2
    assert removed_only["churned_to_deleted_ratio"] == 0.0
    assert removed_only["rework_share"] == 1.0
    assert unchanged["rework_share"] is None
    assert unchanged["churned_loc_share"] == 0.0


def test_units_and_headlines_cover_result_fields() -> None:
    """Every field has a declared unit; the headline is the rework share."""
    result = Churn().compute((_file("a.py", 1, 1, 0, 0),))

    assert tuple(Churn.units) == tuple(result)
    assert Churn.headline_fields == ("rework_share",)
