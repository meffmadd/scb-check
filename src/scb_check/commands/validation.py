"""Shared validation at the CLI command boundary."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from scb_check.models import AnalysisResult


def ensure_files_parsed(result: AnalysisResult, path: Path) -> None:
    """Reject unavailable analyses while accepting parsed zero-SLOC files.

    Raises `ValueError`, which every command maps to exit code 2, so the check
    also works in report worker processes whose stderr the parent does not own.
    """
    if not result.flags.lines.total_loc_by_file:
        raise ValueError(f"no supported source files could be parsed at {path}")
