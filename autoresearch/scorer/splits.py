"""Data roles of benchmark problems, and the committed split file that records them.

The train problem is fixed. Every other problem with at least one usable
checkpoint goes to validation or test, about half each, at random from a
seed and stratified by series length (usable checkpoints summed over
manifests). A problem is its series name: its series from all manifests share
a block. Problems found in only one manifest form their own stratum, so they
are spread over both blocks.

Within a stratum, problems are sorted by length (ties in seeded random order)
and taken in pairs. Each pair is split over the two blocks; the longer member
goes to the block with fewer checkpoints so far, and a coin decides when
there is no difference. An odd problem out goes to the lighter block. So the
blocks' checkpoint totals differ by at most the longest problem's length, and
their problem counts by at most one per stratum.

The split file (`autoresearch/splits.toml`) holds names and the seed only:
a `[benchmark]` section written here and a `[clean]` section written by the
clean-corpus build (`corpus.py`). Each writer keeps the other's section.
"""

from __future__ import annotations

import json
import random
import tomllib
from collections import Counter
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autoresearch.scorer.manifests import Manifest
from autoresearch.scorer.store import write_bytes

TRAIN_PROBLEMS = ("mvvault",)
DEFAULT_SEED = 40
DEFAULT_SPLIT_FILE = Path(__file__).resolve().parent.parent / "splits.toml"
BLOCKS = ("validation", "test")
_INLINE_WIDTH = 60
_HEADER = (
    "# Data roles of the autoresearch experiment (#40). Generated: [benchmark]\n"
    "# by `python -m autoresearch.scorer split`, [clean] by `... corpus`.\n"
    "# Names, versions and counts only; no benchmark or corpus content.\n"
)


@dataclass(frozen=True, slots=True)
class BenchmarkSplit:
    """Problems per block, the seed that drew them and the manifests they span."""

    seed: int
    manifests: tuple[str, ...]
    train: tuple[str, ...]
    validation: tuple[str, ...]
    test: tuple[str, ...]
    unused: tuple[str, ...]

    def block(self, name: str) -> tuple[str, ...]:
        """Problems of `train`, `validation` or `test`."""
        if name not in {"train", *BLOCKS}:
            raise ValueError(f"unknown benchmark block: {name!r}")
        return getattr(self, name)


def problem_lengths(
    manifests: Sequence[Manifest],
) -> dict[str, dict[str, int]]:
    """Usable checkpoints per problem and manifest (only manifests that list it)."""
    lengths: dict[str, dict[str, int]] = {}
    for manifest in manifests:
        for series in manifest.series:
            lengths.setdefault(series.name, {})[manifest.name] = sum(
                path is not None for path in series.paths
            )
    return {name: lengths[name] for name in sorted(lengths)}


def make_split(
    manifests: Sequence[Manifest],
    *,
    seed: int = DEFAULT_SEED,
    train: Sequence[str] = TRAIN_PROBLEMS,
) -> BenchmarkSplit:
    """Assign every problem but `train` to validation or test (see module doc)."""
    lengths = problem_lengths(manifests)
    if missing := sorted(set(train) - lengths.keys()):
        raise ValueError(f"train problems not in the manifests: {missing!r}")
    totals = {name: sum(by.values()) for name, by in lengths.items()}
    present = {
        name: sum(count > 0 for count in by.values())
        for name, by in lengths.items()
    }
    eligible = [name for name in lengths if name not in train]
    strata = (
        [name for name in eligible if present[name] > 1],
        [name for name in eligible if present[name] == 1],
    )
    rng = random.Random(seed)  # noqa: S311 - reproducible, not secret
    blocks: dict[str, list[str]] = {block: [] for block in BLOCKS}
    load = dict.fromkeys(BLOCKS, 0)
    for stratum in strata:
        ties = {name: rng.random() for name in stratum}
        ordered = sorted(stratum, key=lambda name: (totals[name], ties[name]))
        for start in range(0, len(ordered) - 1, 2):
            pair = ordered[start : start + 2]
            if totals[pair[0]] == totals[pair[1]]:
                rng.shuffle(pair)
            lighter = _lighter(load, rng)
            heavier = BLOCKS[1 - BLOCKS.index(lighter)]
            for block, name in ((lighter, pair[-1]), (heavier, pair[0])):
                blocks[block].append(name)
                load[block] += totals[name]
        if len(ordered) % 2:
            block = _lighter(load, rng)
            blocks[block].append(ordered[-1])
            load[block] += totals[ordered[-1]]
    return BenchmarkSplit(
        seed=seed,
        manifests=tuple(manifest.name for manifest in manifests),
        train=tuple(sorted(train)),
        validation=tuple(sorted(blocks["validation"])),
        test=tuple(sorted(blocks["test"])),
        unused=tuple(sorted(name for name in eligible if totals[name] == 0)),
    )


def _lighter(load: Mapping[str, int], rng: random.Random) -> str:
    if load["validation"] == load["test"]:
        return rng.choice(BLOCKS)
    return min(BLOCKS, key=lambda block: load[block])


def split_summary(
    split: BenchmarkSplit, manifests: Sequence[Manifest]
) -> dict[str, Any]:
    """Problems, series and the series-length distribution per block."""
    lengths = problem_lengths(manifests)
    summary: dict[str, Any] = {}
    for block in ("train", *BLOCKS):
        series_lengths = [
            count
            for name in split.block(block)
            for count in lengths[name].values()
            if count > 0
        ]
        summary[block] = {
            "problems": len(split.block(block)),
            "series": len(series_lengths),
            "checkpoints": sum(series_lengths),
            "series_lengths": dict(sorted(Counter(series_lengths).items())),
        }
    summary["unused"] = list(split.unused)
    return summary


def read_split_file(path: Path = DEFAULT_SPLIT_FILE) -> dict[str, Any]:
    """The split file's sections; `{}` when it does not exist yet."""
    if not path.is_file():
        return {}
    with path.open("rb") as stream:
        return tomllib.load(stream)


def benchmark_split(data: Mapping[str, Any]) -> BenchmarkSplit:
    """The `[benchmark]` section of a read split file."""
    section = data.get("benchmark")
    if not isinstance(section, dict):
        raise ValueError("split file has no [benchmark] section; run split")  # noqa: TRY004 - a missing section
    return BenchmarkSplit(
        seed=int(section["seed"]),
        manifests=tuple(section["manifests"]),
        train=tuple(section["train"]),
        validation=tuple(section["validation"]),
        test=tuple(section["test"]),
        unused=tuple(section["unused"]),
    )


def write_benchmark(path: Path, split: BenchmarkSplit) -> None:
    """Replace the `[benchmark]` section, keeping the rest of the file."""
    data = read_split_file(path)
    data["benchmark"] = {
        "seed": split.seed,
        "manifests": list(split.manifests),
        "train": list(split.train),
        "validation": list(split.validation),
        "test": list(split.test),
        "unused": list(split.unused),
    }
    _write(path, data)


def write_clean(path: Path, clean: Mapping[str, Any]) -> None:
    """Replace the `[clean]` section, keeping the rest of the file."""
    data = read_split_file(path)
    data["clean"] = dict(clean)
    _write(path, data)


def _write(path: Path, data: Mapping[str, Any]) -> None:
    ordered = {key: data[key] for key in ("benchmark", "clean") if key in data}
    write_bytes(path, (_HEADER + dump_toml(ordered)).encode("utf-8"))


def dump_toml(data: Mapping[str, Any], prefix: tuple[str, ...] = ()) -> str:
    """Write nested tables of strings, numbers, booleans and lists as TOML."""
    lines = [
        f"{_key(key)} = {_toml_value(value)}"
        for key, value in data.items()
        if not isinstance(value, Mapping)
    ]
    text = "\n".join(lines) + ("\n" if lines else "")
    for key, value in data.items():
        if isinstance(value, Mapping):
            path = (*prefix, key)
            header = f"[{'.'.join(_key(part) for part in path)}]\n"
            text += f"\n{header}{dump_toml(value, path)}"
    return text


def _key(key: str) -> str:
    bare = key.replace("-", "").replace("_", "").isalnum() and key.isascii()
    return key if bare else json.dumps(key)


def _toml_value(value: object) -> str:
    match value:
        case bool():
            return "true" if value else "false"
        case int() | float():
            return repr(value)
        case str():
            return json.dumps(value, ensure_ascii=False)
        case list() | tuple():
            items = [_toml_value(item) for item in value]
            if sum(len(item) + 2 for item in items) <= _INLINE_WIDTH:
                return f"[{', '.join(items)}]"
            return "[\n" + "".join(f"  {item},\n" for item in items) + "]"
        case _:
            raise TypeError(f"cannot write {type(value).__name__} as TOML")
