"""Generated experiments for the round and final tests.

Every snapshot is one 60-line Python file. A rule flags its own block of
lines (`OFFSETS`), as many as its count at that snapshot, through the fake
ast-grep's `hit:RULE` markers. Rules that share an offset overlap: the native
rule `empty-init` and `auto-copycat`, `auto-strong` and `auto-weak`, and the
two twins. Every SLOC count is constant, so a rule's share rises with its
count.

Validation: problems v1 to v4 in manifest `glm`, v1 also in `ds` (five
series). Test: t1 to t3. Train: mvvault. Gate clean projects: `big` (400
lines, no hits) and `small` (10 lines, half flagged by `auto-common`, one
by `auto-clean-only`, which flags nothing on validation).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scorer_support import RULE_A

from autoresearch.scorer.final import run_final
from autoresearch.scorer.manifests import load_manifests
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.roles import build_role_stores
from autoresearch.scorer.roles import write_benchmark_manifests
from autoresearch.scorer.roles import write_clean_manifests
from autoresearch.scorer.rounds import run_round
from autoresearch.scorer.settings import Settings
from autoresearch.scorer.settings import load_settings
from autoresearch.scorer.splits import BenchmarkSplit
from autoresearch.scorer.splits import write_benchmark
from autoresearch.scorer.state import ExperimentState

LINES = 60
STEPS = (1, 2, 3)
OFFSETS = {
    RULE_A: 0,
    "auto-copycat": 0,
    "auto-both": 0,
    "auto-good": 6,
    "auto-common": 12,
    "auto-rare": 18,
    "auto-falling": 24,
    "auto-strong": 30,
    "auto-weak": 30,
    "auto-twin-a": 36,
    "auto-twin-b": 36,
    "auto-other": 42,
}
VALIDATION = ("v1", "v2", "v3", "v4")
TEST = ("t1", "t2", "t3")

type Counts = Callable[[str, int], Mapping[str, int]]


def rising(step: int) -> int:
    """1, 2, 3."""
    return step


def falling(step: int) -> int:
    """3, 2, 1."""
    return 4 - step


def validation_counts(problem: str, step: int) -> dict[str, int]:
    """Counts per rule on validation (see each rule's intended gate)."""
    return {
        RULE_A: rising(step),
        "auto-copycat": rising(step),  # novelty: the native rule's lines
        "auto-both": 1,  # native lines and flat: novelty and trend, novelty first
        "auto-good": rising(step),
        "auto-common": rising(step),  # clean-ratio, by the per-project mean
        "auto-rare": rising(step) if problem == "v2" else 0,  # support
        "auto-falling": falling(step),  # trend
        "auto-strong": rising(step) + 1,
        "auto-weak": 2 if problem == "v4" else rising(step) + 1,
        "auto-twin-a": rising(step),
        "auto-twin-b": rising(step),
        "auto-other": rising(step),
    }


def rising_on_test(problem: str, step: int) -> dict[str, int]:  # noqa: ARG001 - a Counts
    """Every rule rises on test."""
    return {rule: rising(step) for rule in OFFSETS}


def falling_on_test(problem: str, step: int) -> dict[str, int]:  # noqa: ARG001 - a Counts
    """Every rule falls on test."""
    return {rule: falling(step) for rule in OFFSETS}


def source(counts: Mapping[str, int], lines: int = LINES) -> str:
    """Python text where each rule flags `count` lines from its offset."""
    rows = []
    for index in range(lines):
        tags = [
            f"hit:{rule}"
            for rule, count in sorted(counts.items())
            if OFFSETS[rule] <= index < OFFSETS[rule] + count
        ]
        suffix = f"  # {' '.join(tags)}" if tags else ""
        rows.append(f"v{index} = {index}{suffix}")
    return "\n".join(rows) + "\n"


@dataclass(frozen=True)
class Experiment:
    """Built stores, settings and a candidates directory."""

    root: Path
    layout: DataLayout
    settings: Settings
    split_file: Path


@dataclass(frozen=True)
class Run:
    """One test's view: shared stores, its own state and candidates folder."""

    experiment: Experiment
    state: ExperimentState
    candidates: Path

    def round(self, settings: Settings | None = None) -> dict[str, Any]:
        """Run a round over the candidates folder."""
        return run_round(
            self.candidates,
            self.experiment.layout,
            self.state,
            settings or self.experiment.settings,
            self.experiment.split_file,
        )

    def final(self) -> dict[str, Any]:
        """Run the final evaluation."""
        return run_final(
            self.experiment.layout,
            self.state,
            self.experiment.settings,
            self.experiment.split_file,
        )

    def add(self, name: str, rule_id: str, **options: Any) -> Path:  # noqa: ANN401 - candidate options
        """Write a candidate folder."""
        return candidate(self.candidates, name, rule_id, **options)

    def records(self, kind: str) -> list[dict[str, Any]]:
        """Ledger records of one kind."""
        return [r for r in self.state.ledger.records() if r["kind"] == kind]


def write_settings(
    path: Path,
    locality: Mapping[str, object] | None = None,
    *,
    all_failed_gates: bool = False,
    **overrides: object,
) -> Settings:
    """The committed thresholds with fewer resamples, a lower series minimum and overrides.

    `locality` is the `[locality]` table; without it the level is `file`.
    `all_failed_gates` writes the `[verdicts]` table of the presets.
    """
    values: dict[str, dict[str, object]] = {
        "candidate": {
            "max_rule_lines": 30,
            "min_positive": 2,
            "min_negative": 2,
        },
        "gates": {
            "novelty_share": 0.5,
            "clean_ratio": 2.0,
            "min_series": 3,
            "trend_share": 0.9,
        },
        "bootstrap": {"resamples": 400, "seed": 0},
        "final": {
            "confidence": 0.9,
            "reported_confidence": 0.95,
            "clean_ratio": 2.0,
        },
    }
    for key, value in overrides.items():
        section, name = key.split("__")
        values[section][name] = value
    if all_failed_gates:
        values["verdicts"] = {"all_failed_gates": True}
    if locality is not None:
        values["locality"] = dict(locality)
    text = ""
    for section, table in values.items():
        text += f"[{section}]\n"
        text += "".join(
            f"{name} = {json.dumps(value)}\n" for name, value in table.items()
        )
    path.write_text(text, encoding="utf-8")
    return load_settings(path)


def build_experiment(
    root: Path,
    *,
    test_counts: Counts = rising_on_test,
    final_clean: str | None = None,
    gate_extra: str | None = None,
    code: Callable[[str, int], str] | None = None,
) -> Experiment:
    """Write snapshots, clean projects and role stores under `root`.

    `code(problem, step)` replaces the generated validation and test code.
    """
    snapshots = root / "snapshots"

    def write(name: str, text: str) -> Path:
        directory = snapshots / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "m.py").write_text(text, encoding="utf-8")
        return directory

    def series(manifest: str, problem: str, counts: Counts) -> dict[str, Path]:
        return {
            str(step): write(
                f"{manifest}-{problem}-{step}",
                source(counts(problem, step))
                if code is None or problem == "mvvault"
                else code(problem, step),
            )
            for step in STEPS
        }

    def train(problem: str, step: int) -> dict[str, int]:  # noqa: ARG001
        return {RULE_A: 1}

    glm = {
        **{p: series("glm", p, validation_counts) for p in VALIDATION},
        **{p: series("glm", p, test_counts) for p in TEST},
        "mvvault": series("glm", "mvvault", train),
    }
    ds = {
        "v1": series("ds", "v1", validation_counts),
        "mvvault": series("ds", "mvvault", train),
    }
    manifests = tuple(
        _manifest(root / f"{name}.toml", entries)
        for name, entries in (("glm", glm), ("ds", ds))
    )
    split = BenchmarkSplit(
        seed=0,
        manifests=("glm", "ds"),
        train=("mvvault",),
        validation=VALIDATION,
        test=TEST,
        unused=(),
    )
    projects = root / "projects"
    clean_texts = {
        "viz": "a = 1\nb = 2\n",
        "big": "".join(f"c{i} = {i}\n" for i in range(400)),
        "small": "".join(
            f"s{i} = {i}" + ("  # hit:auto-common\n" if i < 5 else "\n")
            for i in range(9)
        )
        + "s9 = 9  # hit:auto-clean-only\n",
        "fin": final_clean or "".join(f"f{i} = {i}\n" for i in range(50)),
    }
    clean = {"visible": ["viz"], "gate": ["big", "small"], "final": ["fin"]}
    if gate_extra is not None:
        clean_texts["extra"] = gate_extra
        clean["gate"].append("extra")
    for name, text in clean_texts.items():
        (projects / name / "pkg").mkdir(parents=True)
        (projects / name / "pkg" / "__init__.py").write_text(text, "utf-8")
    layout = DataLayout(root / "data")
    loaded = load_manifests(manifests)
    by_role = {
        **write_benchmark_manifests(layout, loaded, split),
        **write_clean_manifests(layout, clean, projects),
    }
    config = root / "scb-check.toml"
    config.write_text("exclude = []\n", encoding="utf-8")
    build_role_stores(layout, by_role, config, jobs=1)
    split_file = root / "splits.toml"
    write_benchmark(split_file, split)
    return Experiment(
        root, layout, write_settings(root / "config.toml"), split_file
    )


def _manifest(path: Path, series: Mapping[str, Mapping[str, Path]]) -> Path:
    lines = ['steps = ["1", "2", "3"]', ""]
    for name, steps in series.items():
        lines.append(f"[series.{name}]")
        lines.extend(
            f'"{step}" = "{directory}"' for step, directory in steps.items()
        )
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def candidate(  # noqa: PLR0913 - every knob of the candidate format
    directory: Path,
    name: str,
    rule_id: str,
    *,
    positives: int = 2,
    negatives: int = 2,
    extra: str = "",
    positive_text: str | None = None,
    negative_text: str = "x = 1\n",
) -> Path:
    """Write a candidate folder whose rule matches `hit:<rule_id>` markers."""
    folder = directory / name
    (folder / "positive").mkdir(parents=True)
    (folder / "negative").mkdir()
    (folder / "rule.yml").write_text(
        f"id: {rule_id}\nlanguage: python\nseverity: warning\n"
        "message: Hides intent; write the direct form instead.\n"
        f"rule:\n  pattern: {rule_id.replace('-', '_')}\n{extra}",
        encoding="utf-8",
    )
    positive = positive_text or f"x = 1  # hit:{rule_id}\n"
    for index in range(positives):
        (folder / "positive" / f"p{index}.py").write_text(positive, "utf-8")
    for index in range(negatives):
        (folder / "negative" / f"n{index}.py").write_text(
            negative_text, "utf-8"
        )
    return folder
