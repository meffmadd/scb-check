"""The benchmark split and the split file."""

from pathlib import Path

import pytest

from autoresearch.scorer.manifests import Manifest
from autoresearch.scorer.manifests import Series
from autoresearch.scorer.splits import BenchmarkSplit
from autoresearch.scorer.splits import benchmark_split
from autoresearch.scorer.splits import make_split
from autoresearch.scorer.splits import problem_lengths
from autoresearch.scorer.splits import read_split_file
from autoresearch.scorer.splits import split_summary
from autoresearch.scorer.splits import write_benchmark
from autoresearch.scorer.splits import write_clean

STEPS = tuple(str(step) for step in range(1, 9))


def _manifest(name: str, lengths: dict[str, int]) -> Manifest:
    def paths(count: int) -> tuple[Path | None, ...]:
        return tuple(
            Path(f"/x/{name}/{step}") if int(step) <= count else None
            for step in STEPS
        )

    return Manifest(
        name,
        Path(f"/x/{name}.toml"),
        STEPS,
        tuple(
            Series(name, problem, paths(n)) for problem, n in lengths.items()
        ),
    )


def _manifests() -> tuple[Manifest, Manifest]:
    both = {f"p{i:02d}": 1 + i % 8 for i in range(21)}
    first = {**both, "mvvault": 6, "only-a": 4, "only-b": 7, "empty": 0}
    second = {
        **{name: max(1, 8 - n) for name, n in both.items()},
        "mvvault": 6,
        "only-c": 1,
        "only-d": 5,
    }
    return _manifest("glm", first), _manifest("ds", second)


def test_a_fixed_seed_gives_a_fixed_split() -> None:
    """A fixed seed gives a fixed split."""
    manifests = _manifests()

    assert make_split(manifests, seed=7) == make_split(manifests, seed=7)
    assert make_split(manifests, seed=7) != make_split(manifests, seed=8)


@pytest.mark.parametrize("seed", range(20))
def test_every_problem_is_in_exactly_one_block(seed: int) -> None:
    """Every problem is in exactly one block."""
    manifests = _manifests()

    split = make_split(manifests, seed=seed)

    blocks = (split.train, split.validation, split.test, split.unused)
    names = [name for block in blocks for name in block]
    assert sorted(names) == sorted(problem_lengths(manifests))
    assert len(names) == len(set(names))
    assert split.train == ("mvvault",)
    assert "mvvault" not in split.validation + split.test
    assert split.unused == ("empty",)


@pytest.mark.parametrize("seed", range(20))
def test_blocks_are_balanced_by_series_length(seed: int) -> None:
    """Blocks are balanced by series length.

    Tolerance: checkpoint totals differ by at most the longest problem's
    length, problem counts by at most one per stratum (two strata).
    """
    manifests = _manifests()
    lengths = {
        name: sum(by.values())
        for name, by in problem_lengths(manifests).items()
    }

    split = make_split(manifests, seed=seed)

    total = {
        block: sum(lengths[name] for name in getattr(split, block))
        for block in ("validation", "test")
    }
    assert abs(total["validation"] - total["test"]) <= max(lengths.values())
    assert abs(len(split.validation) - len(split.test)) <= 2


@pytest.mark.parametrize("seed", range(20))
def test_single_manifest_problems_are_spread_over_both_blocks(
    seed: int,
) -> None:
    """Single-manifest problems are spread over both blocks."""
    singles = {"only-a", "only-b", "only-c", "only-d"}

    split = make_split(_manifests(), seed=seed)

    assert len(singles & set(split.validation)) == 2
    assert len(singles & set(split.test)) == 2


def test_the_summary_counts_series_and_lengths_per_block() -> None:
    """The summary counts series and lengths per block."""
    manifests = _manifests()
    split = make_split(manifests, seed=1)

    summary = split_summary(split, manifests)

    assert summary["train"] == {
        "problems": 1,
        "series": 2,
        "checkpoints": 12,
        "series_lengths": {6: 2},
    }
    assert summary["validation"]["series"] + summary["test"]["series"] == 46


def test_the_split_file_keeps_each_section_when_the_other_is_written(
    tmp_path: Path,
) -> None:
    """The split file keeps each section when the other is written."""
    path = tmp_path / "splits.toml"
    split = make_split(_manifests(), seed=3)
    clean = {
        "cutoff": "2025-01-01",
        "gate": ["a-b", "c"],
        "projects": {"a-b": {"sloc": 3}},
    }

    write_benchmark(path, split)
    write_clean(path, clean)
    write_benchmark(path, split)

    data = read_split_file(path)
    assert benchmark_split(data) == split
    assert data["clean"] == clean


def test_an_unknown_train_problem_is_an_error() -> None:
    """An unknown train problem is an error."""
    with pytest.raises(ValueError, match="train problems"):
        make_split(_manifests(), train=("nope",))


def test_the_committed_split_file_is_consistent() -> None:
    """The committed split file is consistent."""
    data = read_split_file()
    if not data:
        pytest.skip("no split file committed yet")
    split = benchmark_split(data)
    assert isinstance(split, BenchmarkSplit)
    blocks = (split.train, split.validation, split.test, split.unused)
    names = [name for block in blocks for name in block]
    assert len(names) == len(set(names))
    clean = data["clean"]
    assert clean["visible"] == ["nox"]
    assert set(clean["gate"]) == {
        "attrs",
        "rich",
        "pre-commit",
        "sqlite-utils",
        "stdlib-a",
    }
    assert set(clean["final"]) == {"httpx", "urllib3", "httpie", "stdlib-b"}
