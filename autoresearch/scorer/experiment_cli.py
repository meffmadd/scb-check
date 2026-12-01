"""Experiment commands (#40): split, corpus, stores, round and final.

Registered on the scorer's Typer app by `__main__`. Usage, input, store and
lock errors exit 2.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer

from autoresearch.scorer.astgrep import AstGrepUnavailableError
from autoresearch.scorer.corpus import assemble
from autoresearch.scorer.corpus import clean_record
from autoresearch.scorer.corpus import corpus_table
from autoresearch.scorer.corpus import fetch
from autoresearch.scorer.final import run_final
from autoresearch.scorer.ledger import FinalLockError
from autoresearch.scorer.manifests import load_manifests
from autoresearch.scorer.roles import DEFAULT_DATA
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.roles import build_role_stores
from autoresearch.scorer.roles import write_benchmark_manifests
from autoresearch.scorer.roles import write_clean_manifests
from autoresearch.scorer.rounds import run_round
from autoresearch.scorer.settings import DEFAULT_CONFIG
from autoresearch.scorer.settings import load_settings
from autoresearch.scorer.splits import DEFAULT_SEED
from autoresearch.scorer.splits import DEFAULT_SPLIT_FILE
from autoresearch.scorer.splits import TRAIN_PROBLEMS
from autoresearch.scorer.splits import benchmark_split
from autoresearch.scorer.splits import make_split
from autoresearch.scorer.splits import read_split_file
from autoresearch.scorer.splits import split_summary
from autoresearch.scorer.splits import write_benchmark
from autoresearch.scorer.splits import write_clean
from autoresearch.scorer.state import DEFAULT_STATE
from autoresearch.scorer.state import ExperimentState
from autoresearch.scorer.state import StateBusyError
from scb_check.config import load_config
from scb_check.logging import configure_logging

ManifestOption = Annotated[
    list[Path], typer.Option("--manifest", help="Report manifest (repeatable).")
]
SplitOption = Annotated[
    Path, typer.Option("--splits", help="Split file (committed).")
]
DataOption = Annotated[
    Path,
    typer.Option("--data", help="Stores, manifests and corpus (gitignored)."),
]
StateOption = Annotated[
    Path,
    typer.Option(
        "--state", help="Ledger, accepted rules and verdicts (gitignored)."
    ),
]
SettingsOption = Annotated[
    Path, typer.Option("--settings", help="Thresholds file (config.toml).")
]
ScbConfigOption = Annotated[
    Path,
    typer.Option("--config", help="scb-check configuration for all stores."),
]


def register(app: typer.Typer) -> None:
    """Add the experiment commands to `app`."""
    app.command("split")(split)
    app.command("corpus")(corpus)
    app.command("stores")(stores)
    app.command("round")(round_)
    app.command("final")(final)


def split(
    manifest: ManifestOption,
    splits: SplitOption = DEFAULT_SPLIT_FILE,
    seed: Annotated[int, typer.Option("--seed")] = DEFAULT_SEED,
    train: Annotated[list[str] | None, typer.Option("--train")] = None,
) -> None:
    """Draw the benchmark split and write the benchmark section of the split file."""
    configure_logging(0)

    def action() -> dict[str, object]:
        manifests = load_manifests(tuple(manifest))
        drawn = make_split(
            manifests, seed=seed, train=tuple(train or TRAIN_PROBLEMS)
        )
        write_benchmark(splits, drawn)
        return {
            "splits": str(splits),
            "seed": seed,
            **split_summary(drawn, manifests),
        }

    _emit(_guard(action))


def corpus(
    config: ScbConfigOption,
    splits: SplitOption = DEFAULT_SPLIT_FILE,
    data: DataOption = DEFAULT_DATA,
) -> None:
    """Fetch, pin and assemble the clean corpus; write the clean section."""
    configure_logging(0)
    layout = DataLayout(data)

    def action() -> dict[str, object]:
        sources = fetch(
            layout.corpus / "downloads", layout.corpus / "extracted"
        )
        assembled = assemble(
            sources.projects,
            sources.lib,
            layout.corpus / "projects",
            load_config(config.resolve(), Path.cwd()),
        )
        record = clean_record(assembled, sources)
        write_clean(splits, record)
        return {"splits": str(splits), "table": corpus_table(record), **record}

    _emit(_guard(action))


def stores(
    manifest: ManifestOption,
    config: ScbConfigOption,
    splits: SplitOption = DEFAULT_SPLIT_FILE,
    data: DataOption = DEFAULT_DATA,
    jobs: Annotated[int, typer.Option("--jobs", min=0)] = 0,
) -> None:
    """Build one store per role from the split file (test and final locked)."""
    configure_logging(0)
    layout = DataLayout(data)

    def action() -> dict[str, object]:
        split_data = read_split_file(splits)
        manifests = load_manifests(tuple(manifest))
        by_role = {
            **write_benchmark_manifests(
                layout, manifests, benchmark_split(split_data)
            ),
            **write_clean_manifests(
                layout, split_data["clean"], layout.corpus / "projects"
            ),
        }
        results = build_role_stores(layout, by_role, config, jobs=jobs)
        return {role: vars_of(result) for role, result in results.items()}

    _emit(_guard(action))


def round_(
    candidates: Annotated[
        Path, typer.Argument(help="Folder of candidate folders.")
    ],
    data: DataOption = DEFAULT_DATA,
    state: StateOption = DEFAULT_STATE,
    settings: SettingsOption = DEFAULT_CONFIG,
    splits: SplitOption = DEFAULT_SPLIT_FILE,
) -> None:
    """Run one round: format, merge, gates best-first, ledger and verdicts."""
    configure_logging(0)
    _emit(
        _guard(
            lambda: run_round(
                candidates,
                DataLayout(data),
                ExperimentState(state),
                load_settings(settings),
                splits,
            )
        )
    )


def final(
    data: DataOption = DEFAULT_DATA,
    state: StateOption = DEFAULT_STATE,
    settings: SettingsOption = DEFAULT_CONFIG,
    splits: SplitOption = DEFAULT_SPLIT_FILE,
    confirm: Annotated[  # noqa: FBT002 - a CLI flag
        bool,
        typer.Option(
            "--i-understand-this-runs-once",
            help="Required: the final evaluation can never be run again.",
        ),
    ] = False,
) -> None:
    """Score the frozen auto set once on the test block and final clean projects."""
    configure_logging(0)
    if not confirm:
        typer.echo(
            "error: the final evaluation runs once; pass "
            "--i-understand-this-runs-once",
            err=True,
        )
        raise typer.Exit(code=2)
    _emit(
        _guard(
            lambda: run_final(
                DataLayout(data),
                ExperimentState(state),
                load_settings(settings),
                splits,
            )
        )
    )


def vars_of(result: object) -> dict[str, object]:
    """A dataclass's fields as a dict."""
    return {name: getattr(result, name) for name in result.__slots__}  # ty: ignore[unresolved-attribute]


def _guard[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except (
        OSError,
        ValueError,
        AstGrepUnavailableError,
        FinalLockError,
        StateBusyError,
    ) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc


def _emit(data: object) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))
