"""Read report manifests with the rules of `scb-check report --manifest`.

Relative snapshot paths resolve against the manifest's directory and omitted
steps are gaps. A manifest is named by its file stem; a series is named by its
table name, which is also its problem identity across manifests.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Series:
    """One named series of snapshot directories aligned to its manifest's steps."""

    manifest: str
    name: str
    paths: tuple[Path | None, ...]

    @property
    def key(self) -> str:
        """Selector that names this series: `manifest:series`."""
        return f"{self.manifest}:{self.name}"


@dataclass(frozen=True, slots=True)
class Manifest:
    """A parsed manifest: ordered steps and named series."""

    name: str
    path: Path
    steps: tuple[str, ...]
    series: tuple[Series, ...]


def load_manifests(paths: tuple[Path, ...]) -> tuple[Manifest, ...]:
    """Parse every manifest, rejecting two manifests with the same name."""
    manifests = tuple(load_manifest(path) for path in paths)
    names = [manifest.name for manifest in manifests]
    if duplicates := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"manifest names must be unique: {duplicates!r}")
    return manifests


def load_manifest(path: Path) -> Manifest:
    """Parse and validate one manifest, checking every snapshot directory."""
    # Like the report: the manifest's own directory, not a symlink target's.
    path = path.absolute()
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    if set(data) != {"steps", "series"}:
        raise ValueError(
            f"{path}: manifest requires exactly 'steps' and 'series'"
        )
    steps = _steps(path, data["steps"])
    tables = data["series"]
    if not isinstance(tables, dict) or not tables:
        raise ValueError(f"{path}: manifest series must be a nonempty table")
    series = []
    for name, entries in tables.items():
        if not name or not isinstance(entries, dict):
            raise ValueError(
                f"{path}: each series must be a named table of step paths"
            )
        series.append(_series(path, name, entries, steps))
    return Manifest(path.stem, path, steps, tuple(series))


def _steps(path: Path, value: object) -> tuple[str, ...]:
    steps = tuple(value) if isinstance(value, list) else ()
    if (
        not steps
        or not all(isinstance(step, str) and step for step in steps)
        or len(set(steps)) != len(steps)
    ):
        raise ValueError(
            f"{path}: manifest steps must be nonempty, unique strings"
        )
    return tuple(str(step) for step in steps)


def _series(
    path: Path, name: str, entries: dict[str, object], steps: tuple[str, ...]
) -> Series:
    if unknown := entries.keys() - set(steps):
        raise ValueError(
            f"{path}: series {name!r} references undeclared steps: {sorted(unknown)!r}"
        )
    paths: dict[str, Path] = {}
    for step, value in entries.items():
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"{path}: series {name!r} step {step!r} requires a nonempty directory path"
            )
        directory = (path.parent / value).resolve()
        if not directory.is_dir():
            raise ValueError(
                f"{path}: invalid source directory for series {name!r} "
                f"step {step!r}: {directory}"
            )
        paths[step] = directory
    return Series(path.stem, name, tuple(paths.get(step) for step in steps))
