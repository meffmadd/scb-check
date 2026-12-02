"""One scorer store per data role, built from generated manifests.

Benchmark roles (`train`, `validation`, `test`) hold the problems the split
file assigns to them, from every manifest. Clean roles (`visible`, `gate`,
`final`) hold one single-step series per clean project, named after the
project. The `test` and `final` stores are built locked: every scorer command
refuses them, and only the final evaluation opens them.

Everything lives under one data directory (default `autoresearch/out/data`,
gitignored): `stores/<role>/`, `manifests/<role>/` and `corpus/`.
"""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autoresearch.scorer.corpus import CLEAN_ROLES
from autoresearch.scorer.manifests import Manifest
from autoresearch.scorer.splits import BenchmarkSplit
from autoresearch.scorer.splits import dump_toml
from autoresearch.scorer.store import HELD_OUT_ROLES
from autoresearch.scorer.store import BuildResult
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.store import build
from autoresearch.scorer.store import load_corpus
from autoresearch.scorer.store import write_bytes

BENCHMARK_ROLES = ("train", "validation", "test")
ROLES = (*BENCHMARK_ROLES, *CLEAN_ROLES)
LOCKED_ROLES = HELD_OUT_ROLES
CLEAN_STEP = "release"
DEFAULT_DATA = Path("autoresearch/out/data")


@dataclass(frozen=True, slots=True)
class DataLayout:
    """Where stores, generated manifests and the clean corpus live."""

    root: Path

    def store(self, role: str) -> Path:
        """Store directory of one role."""
        _check_role(role)
        return self.root / "stores" / role

    def manifests(self, role: str) -> Path:
        """Directory of one role's generated manifests."""
        _check_role(role)
        return self.root / "manifests" / role

    @property
    def corpus(self) -> Path:
        """Downloaded, extracted and assembled clean sources."""
        return self.root / "corpus"


def _check_role(role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}; expected one of {ROLES!r}")


def write_benchmark_manifests(
    layout: DataLayout, manifests: Sequence[Manifest], split: BenchmarkSplit
) -> dict[str, tuple[Path, ...]]:
    """Write each benchmark role's manifests: the role's series of every manifest.

    A generated manifest keeps its source's name (file stem), steps and
    absolute snapshot paths, so series keep their `manifest:series` keys.
    """
    if sorted(split.manifests) != sorted(m.name for m in manifests):
        raise ValueError(
            f"the split was drawn from manifests {list(split.manifests)!r}, "
            f"not {[m.name for m in manifests]!r}"
        )
    written: dict[str, tuple[Path, ...]] = {}
    for role in BENCHMARK_ROLES:
        problems = set(split.block(role))
        paths = []
        for manifest in manifests:
            series = {
                item.name: {
                    step: str(path)
                    for step, path in zip(
                        manifest.steps, item.paths, strict=True
                    )
                    if path is not None
                }
                for item in manifest.series
                if item.name in problems
            }
            if series:
                paths.append(
                    _write_manifest(
                        layout.manifests(role) / f"{manifest.name}.toml",
                        manifest.steps,
                        series,
                    )
                )
        written[role] = tuple(paths)
    return written


def write_clean_manifests(
    layout: DataLayout,
    clean: Mapping[str, Any],
    projects_dir: Path,
) -> dict[str, tuple[Path, ...]]:
    """Write one manifest per clean role: a single-step series per project."""
    written: dict[str, tuple[Path, ...]] = {}
    for role in CLEAN_ROLES:
        series = {
            name: {CLEAN_STEP: str((projects_dir / name).resolve())}
            for name in clean[role]
        }
        if not series:
            raise ValueError(f"clean role {role!r} has no projects")
        written[role] = (
            _write_manifest(
                layout.manifests(role) / f"{role}.toml", (CLEAN_STEP,), series
            ),
        )
    return written


def _write_manifest(
    path: Path, steps: Sequence[str], series: Mapping[str, Mapping[str, str]]
) -> Path:
    text = dump_toml({"steps": list(steps), "series": dict(series)})
    write_bytes(path, text.encode("utf-8"))
    return path


def build_role_stores(
    layout: DataLayout,
    manifests_by_role: Mapping[str, Sequence[Path]],
    config_path: Path,
    *,
    jobs: int = 0,
) -> dict[str, BuildResult]:
    """Build (or update) each role's store; `test` and `final` are locked."""
    return {
        role: build(
            layout.store(role),
            tuple(paths),
            config_path,
            jobs=jobs,
            locked=role in LOCKED_ROLES,
            role=role,
        )
        for role, paths in manifests_by_role.items()
    }


def open_role(layout: DataLayout, role: str) -> Corpus:
    """Load one role's store; locked roles are refused (see `final.py`)."""
    return load_corpus(layout.store(role))
