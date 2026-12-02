"""`preflight`: check a candidate and show how it behaves on the data a proposer sees.

Runs inside the sandbox (`preflight outbox/<n>`). It reports:

- the `format` gate's result from #40's own check, with the native rule ids
  and the ids in `accepted/` as taken ids;
- of the lines the rule flags in `train/mvvault/`, the share that native
  rules and accepted auto rules already flag;
- the rule's rate (flagged code lines over code lines) in `train/mvvault/`
  and in `clean/<project>/`;
- the flagged share at every checkpoint of both training series;
- at a locality level other than `file`, the `locality` gate's counts on
  `train/mvvault/` and `clean/<project>/`: matches, matches that survive in
  their fragment, extra matches the fragments add, and the thresholds.

It prints no Kendall τ and no pass or fail for the hidden gates. It reads
only the sandbox's own `train/`, `clean/` and `accepted/`: it builds a
`train` and a `visible` role store from them in its cache (`--prepare`,
run at every sync), with the scb-check configuration of the real stores.
The experiment's scorer settings reach it as `--prepare --settings-text`;
it keeps them in its cache and reports with their level and thresholds.
Without them it uses the image's `config.toml` (level `file`).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from autoresearch.proposers import layout as sandbox
from autoresearch.scorer.locality import measure_locality
from autoresearch.scorer.rates import line_count
from autoresearch.scorer.rates import mean_rate
from autoresearch.scorer.rates import native_lines
from autoresearch.scorer.rates import rule_lines
from autoresearch.scorer.rates import union_lines
from autoresearch.scorer.scoring import RuleSet
from autoresearch.scorer.scoring import evaluate
from autoresearch.scorer.settings import DEFAULT_CONFIG
from autoresearch.scorer.settings import Locality
from autoresearch.scorer.settings import load_settings
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.store import build
from autoresearch.scorer.store import load_corpus
from autoresearch.scorer.store import native_rule_ids
from autoresearch.scorer.store import write_bytes
from autoresearch.scorer.submissions import RULE_FILE
from autoresearch.scorer.submissions import Submission
from autoresearch.scorer.submissions import check_format
from autoresearch.scorer.submissions import read_submission
from scb_check.logging import configure_logging

_CHECKPOINT = "checkpoint_"
_PROBLEM = "mvvault"
_SETTINGS = "settings.toml"


def _paths() -> tuple[Path, Path, Path]:
    root = Path(os.environ.get("PREFLIGHT_ROOT", sandbox.WORKDIR))
    cache = Path(os.environ.get("PREFLIGHT_CACHE", sandbox.PREFLIGHT_CACHE))
    config = Path(
        os.environ.get("PREFLIGHT_CONFIG", "/opt/autoresearch/scb-check.toml")
    )
    return root, cache, config


def keep_settings(cache: Path, text: str | None) -> None:
    """Keep the experiment's scorer settings for later reports, or drop them.

    Invalid settings raise before anything is kept.
    """
    target = cache / _SETTINGS
    if text is None:
        target.unlink(missing_ok=True)
        return
    write_bytes(target.with_suffix(".check.toml"), text.encode("utf-8"))
    load_settings(target.with_suffix(".check.toml"))
    target.with_suffix(".check.toml").replace(target)


def prepare(root: Path, cache: Path, config: Path) -> tuple[Corpus, Corpus]:
    """Build (or reuse) the train and visible stores from the sandbox's files."""
    train_dir = root / sandbox.TRAIN / _PROBLEM
    manifests = []
    for model in sorted(item for item in train_dir.iterdir() if item.is_dir()):
        checkpoints = sorted(
            (int(item.name.removeprefix(_CHECKPOINT)), item)
            for item in model.iterdir()
            if item.is_dir() and item.name.startswith(_CHECKPOINT)
        )
        steps = [str(number) for number, _ in checkpoints]
        manifests.append(
            _manifest(
                cache / "manifests" / "train" / f"{model.name}.toml",
                steps,
                {_PROBLEM: {str(n): str(p) for n, p in checkpoints}},
            )
        )
    (project,) = sorted(
        item for item in (root / sandbox.CLEAN).iterdir() if item.is_dir()
    )
    visible = _manifest(
        cache / "manifests" / "visible" / "visible.toml",
        ["release"],
        {project.name: {"release": str(project)}},
    )
    stores = cache / "stores"
    build(stores / "train", tuple(manifests), config, jobs=1, role="train")
    build(stores / "visible", (visible,), config, jobs=1, role="visible")
    return load_corpus(stores / "train"), load_corpus(stores / "visible")


def _manifest(
    path: Path, steps: list[str], series: dict[str, dict[str, str]]
) -> Path:
    """Write a manifest in the scorer's format (JSON strings are TOML strings)."""
    lines = [f"steps = {json.dumps(steps)}", ""]
    for name, entries in series.items():
        lines.append(f"[series.{json.dumps(name)}]")
        lines.extend(
            f"{json.dumps(step)} = {json.dumps(where)}"
            for step, where in entries.items()
        )
        lines.append("")
    write_bytes(path, "\n".join(lines).encode("utf-8"))
    return path


def report(folder: Path, root: Path, cache: Path, config: Path) -> str:
    """The preflight report for one candidate folder."""
    kept = cache / _SETTINGS
    settings = load_settings(kept if kept.is_file() else DEFAULT_CONFIG)
    submission = read_submission(folder)
    accepted = [
        read_submission(item)
        for item in sorted((root / sandbox.ACCEPTED).iterdir())
        if item.is_dir()
    ]
    taken = {*native_rule_ids(), *(a.rule_id for a in accepted if a.rule_id)}
    check = check_format(
        submission,
        max_rule_lines=settings.max_rule_lines,
        min_positive=settings.min_positive,
        min_negative=settings.min_negative,
        taken_ids=taken,
    )
    lines = [f"Candidate {folder}"]
    if check.problems:
        lines.append("format: FAILS")
        lines.extend(f"  - {problem}" for problem in check.problems)
    else:
        lines.append("format: passes")
    if check.rule_problems or submission.text is None:
        lines.append(
            f"Behaviour not shown: {RULE_FILE} must be fixed before it can "
            "be scanned."
        )
        return "\n".join(lines) + "\n"
    train, visible = prepare(root, cache, config)
    lines.extend(_behaviour(train, visible, submission.rule_file, accepted))
    if settings.locality is None:
        lines.append(
            "The hidden gates (novelty, clean-ratio, support, trend) are "
            "judged on data you cannot see; nothing here predicts them."
        )
    else:
        lines.extend(
            _locality(train, visible, submission.rule_file, settings.locality)
        )
        lines.append(
            "The hidden gates (locality, novelty, clean-ratio, support, "
            "trend) are judged on data you cannot see; the locality counts "
            "above are measured the same way, nothing here predicts the "
            "others."
        )
    return "\n".join(lines) + "\n"


def _locality(
    train: Corpus, visible: Corpus, rule_file: Path, locality: Locality
) -> list[str]:
    lines = [
        f"locality (level {locality.level}): it needs at least "
        f"{locality.min_survival:.0%} of matches to survive and at most "
        f"{locality.max_extra:.0%} extra"
        + (
            f"; a match may span at most {locality.max_match_lines} line(s)"
            if locality.level == "line"
            else ""
        )
    ]
    for corpus, where in (
        (train, f"{sandbox.TRAIN}/{_PROBLEM}/"),
        (visible, f"{sandbox.CLEAN}/{visible.series[0].name}/"),
    ):
        found = measure_locality(corpus, rule_file, locality)
        lines.append(
            f"  {where}: {found['survived']} of {found['matches']} matches "
            f"survive ({_share(found['survival'])}), {found['extra']} extra "
            f"({_share(found['extra_share'])})"
        )
    return lines


def _behaviour(
    train: Corpus,
    visible: Corpus,
    rule_file: Path,
    accepted: Sequence[Submission],
) -> list[str]:
    flagged = rule_lines(train, rule_file)
    covered = union_lines(
        (
            native_lines(train),
            *(rule_lines(train, item.rule_file) for item in accepted),
        )
    )
    total = line_count(flagged)
    already = sum(
        len(found & covered.get(cid, frozenset()))
        for cid, found in flagged.items()
    )
    train_rate = mean_rate(train, flagged)
    clean_rate = mean_rate(visible, rule_lines(visible, rule_file))
    project = visible.series[0].name
    lines = [
        f"Lines flagged in {sandbox.TRAIN}/{_PROBLEM}/ (each distinct file "
        f"counted once): {total}",
        "Already flagged by native or accepted rules: "
        + (
            f"{already} of {total} ({already / total:.0%})"
            if total
            else "nothing to compare (the rule flags no line)"
        ),
        f"Rate in {sandbox.TRAIN}/{_PROBLEM}/: {_share(train_rate)} of code lines",
        f"Rate in {sandbox.CLEAN}/{project}/: {_share(clean_rate)} of code lines",
        "Flagged share per checkpoint:",
    ]
    evaluation = evaluate(train, RuleSet(candidates=(rule_file,)), train.series)
    for result in evaluation.series:
        manifest = next(
            m for m in train.manifests if m.name == result.series.manifest
        )
        cells = []
        for step, path, value in zip(
            manifest.steps, result.series.paths, result.values, strict=True
        ):
            if path is None or value is None:
                continue
            snapshot = evaluation.snapshots[path]
            cells.append(
                f"{_CHECKPOINT}{step} {value:.2%} "
                f"({snapshot.flagged_loc}/{snapshot.total_loc})"
            )
        lines.append(f"  {result.series.manifest}: " + ", ".join(cells))
    return lines


def _share(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2%}"


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry of `preflight`."""
    parser = argparse.ArgumentParser(
        prog="preflight",
        description="Check a candidate folder and show how its rule behaves "
        "on the training code and the visible clean project.",
    )
    parser.add_argument("candidate", nargs="?", type=Path)
    parser.add_argument(
        "--prepare",
        action="store_true",
        help="Only build the stores of the visible data (run at every sync).",
    )
    parser.add_argument(
        "--settings-text",
        help="With --prepare: the experiment's scorer settings (TOML text).",
    )
    args = parser.parse_args(argv)
    configure_logging(0)
    root, cache, config = _paths()
    if args.settings_text is not None and not args.prepare:
        parser.error("--settings-text goes with --prepare")
    if args.prepare:
        keep_settings(cache, args.settings_text)
        prepare(root, cache, config)
        return 0
    if args.candidate is None:
        parser.error("give a candidate folder, for example outbox/1")
    folder = (
        args.candidate
        if args.candidate.is_absolute()
        else Path.cwd() / args.candidate
    )
    if not folder.is_dir():
        parser.error(f"not a folder: {args.candidate}")
    sys.stdout.write(report(folder, root, cache, config))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
