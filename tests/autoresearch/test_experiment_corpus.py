"""The clean corpus: release pinning, package extraction, roles and rebalancing."""

from pathlib import Path

import pytest

from autoresearch.scorer.corpus import CleanProject
from autoresearch.scorer.corpus import StdlibHalf
from autoresearch.scorer.corpus import assemble
from autoresearch.scorer.corpus import rebalance
from autoresearch.scorer.corpus import select_python
from autoresearch.scorer.corpus import select_release
from scb_check.config import load_config


def _file(time: str, *, kind: str = "sdist", yanked: bool = False) -> dict:
    return {
        "packagetype": kind,
        "upload_time_iso_8601": time,
        "yanked": yanked,
        "requires_python": ">=3.8",
        "url": f"https://files.example/{time}.tar.gz",
        "digests": {"sha256": "ab" * 32},
    }


def test_the_last_stable_sdist_before_the_cutoff_is_pinned() -> None:
    """The last stable sdist before the cutoff is pinned."""
    data = {
        "releases": {
            "1.0": [_file("2024-01-01T00:00:00Z")],
            "1.1": [
                _file("2024-06-01T00:00:00Z", kind="bdist_wheel"),
                _file("2024-06-01T00:00:01Z"),
            ],
            "1.2a1": [_file("2024-11-01T00:00:00Z")],
            "1.2": [_file("2024-12-01T00:00:00Z", yanked=True)],
            "0.9.1": [_file("2024-07-01T00:00:00Z")],
            "2.0": [_file("2025-01-02T00:00:00Z")],
            "not a version": [_file("2024-12-30T00:00:00Z")],
        }
    }

    release = select_release(data, cutoff="2025-01-01T00:00:00Z")

    # 0.9.1 is a maintenance release, uploaded last before the cutoff.
    assert (release.version, release.uploaded) == (
        "0.9.1",
        "2024-07-01T00:00:00Z",
    )
    assert release.requires_python == ">=3.8"


def test_the_last_python_patch_release_before_the_cutoff_is_pinned() -> None:
    """The last Python patch release before the cutoff is pinned."""
    releases = [
        {
            "name": name,
            "release_date": date,
            "pre_release": pre,
            "resource_uri": uri,
        }
        for name, date, pre, uri in (
            ("Python 3.12.7", "2024-10-01T00:00:00Z", False, "x/release/7/"),
            ("Python 3.12.8", "2024-12-03T00:00:00Z", False, "x/release/8/"),
            ("Python 3.12.9", "2025-02-04T00:00:00Z", False, "x/release/9/"),
            ("Python 3.13.1", "2024-12-03T00:00:00Z", False, "x/release/13/"),
            (
                "Python 3.12.10rc1",
                "2024-12-20T00:00:00Z",
                True,
                "x/release/10/",
            ),
        )
    ]

    assert select_python(releases, cutoff="2025-01-01T00:00:00Z") == (
        "3.12.8",
        "2024-12-03T00:00:00Z",
        "8",
    )


def _write(root: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")
    return root


def _lines(count: int) -> str:
    return "".join(f"v{i} = {i}\n" for i in range(count))


@pytest.fixture
def sources(tmp_path: Path) -> tuple[dict[str, Path], Path]:
    """Two sdist trees (flat and src layouts) and a small stdlib `Lib/`."""
    flat = _write(
        tmp_path / "src" / "flat-1.0",
        {
            "flat/__init__.py": _lines(3),
            "flat/core.py": _lines(4),
            "flat/tests/test_core.py": _lines(50),
            "flat/_vendor/six.py": _lines(50),
            "flat/conftest.py": _lines(50),
            "flat/data.json": "{}",
            "tests/test_flat.py": _lines(50),
            "docs/conf.py": _lines(50),
            "examples/demo.py": _lines(50),
            "setup.py": _lines(50),
        },
    )
    layered = _write(
        tmp_path / "src" / "layered-2.0",
        {
            "src/one/__init__.py": _lines(2),
            "src/two/__init__.py": _lines(5),
            "src/two/sub/mod.py": _lines(1),
            "benchmarks/bench.py": _lines(50),
        },
    )
    lib = _write(
        tmp_path / "Lib",
        {
            "big.py": _lines(100),
            "small.py": _lines(5),
            "tiny.py": _lines(10),
            "pack/__init__.py": _lines(1),
            "pack/inner/__init__.py": _lines(20),
            "pack/inner/part.py": _lines(10),
            "pack/other.py": _lines(50),
            "test/test_big.py": _lines(50),
        },
    )
    return {"flat": flat, "layered": layered}, lib


def test_only_importable_packages_are_kept_and_roles_are_assigned(
    sources: tuple[dict[str, Path], Path], tmp_path: Path
) -> None:
    """Only importable packages are kept and roles are assigned."""
    projects, lib = sources
    config = load_config(None, tmp_path)

    corpus = assemble(
        projects,
        lib,
        tmp_path / "out",
        config,
        projects=(
            CleanProject("flat", "gate", ("flat",)),
            CleanProject("layered", "final", ("one", "two")),
        ),
        halves=(
            StdlibHalf("half-a", "gate", ("small", "pack.inner")),
            StdlibHalf("half-b", "final", ("pack.other",)),
        ),
    )

    files = {
        name: sorted(
            path.relative_to(directory).as_posix()
            for path in directory.rglob("*")
            if path.is_file()
        )
        for name, directory in corpus.directories.items()
    }
    assert files == {
        "flat": ["flat/__init__.py", "flat/core.py"],
        "layered": ["one/__init__.py", "two/__init__.py", "two/sub/mod.py"],
        "half-a": ["pack/inner/__init__.py", "pack/inner/part.py", "small.py"],
        "half-b": ["pack/other.py"],
    }
    assert corpus.roles == {
        "flat": "gate",
        "layered": "final",
        "half-a": "gate",
        "half-b": "final",
    }
    assert corpus.sloc == {"flat": 7, "layered": 8, "half-a": 35, "half-b": 50}
    assert corpus.moves == ()


def test_halves_more_than_twice_apart_are_rebalanced(
    sources: tuple[dict[str, Path], Path], tmp_path: Path
) -> None:
    """Halves more than twice apart are rebalanced."""
    projects, lib = sources

    corpus = assemble(
        projects,
        lib,
        tmp_path / "out",
        load_config(None, tmp_path),
        projects=(),
        halves=(
            StdlibHalf("half-a", "gate", ("big", "pack.other", "tiny")),
            StdlibHalf("half-b", "final", ("small",)),
        ),
    )

    # 160 against 5. Moving big (100) leaves 60 and 105, closer than moving
    # pack.other (50), which would leave 110 and 55.
    assert corpus.moves == ("big: half-a -> half-b",)
    assert corpus.halves == {
        "half-a": ("pack.other", "tiny"),
        "half-b": ("small", "big"),
    }
    assert corpus.sloc == {"half-a": 60, "half-b": 105}


def test_rebalancing_moves_until_within_a_factor_of_two() -> None:
    """Rebalancing moves until within a factor of two."""
    halves, moves = rebalance(
        {"a": ("m1", "m2", "m3", "m4"), "b": ("m5",)},
        {"m1": 40, "m2": 30, "m3": 20, "m4": 10, "m5": 1},
    )

    # 100 against 1: moving m1 (40) leaves 60 and 41.
    assert moves == ("m1: a -> b",)
    assert halves == {"a": ("m2", "m3", "m4"), "b": ("m5", "m1")}


def test_balanced_halves_are_left_alone() -> None:
    """Balanced halves are left alone."""
    halves, moves = rebalance({"a": ("x",), "b": ("y",)}, {"x": 20, "y": 10})

    assert (halves, moves) == ({"a": ("x",), "b": ("y",)}, ())


def test_a_missing_package_is_an_error(
    sources: tuple[dict[str, Path], Path], tmp_path: Path
) -> None:
    """A missing package is an error."""
    projects, lib = sources

    with pytest.raises(ValueError, match="'nope' not found"):
        assemble(
            projects,
            lib,
            tmp_path / "out",
            load_config(None, tmp_path),
            projects=(CleanProject("flat", "gate", ("nope",)),),
            halves=(),
        )
