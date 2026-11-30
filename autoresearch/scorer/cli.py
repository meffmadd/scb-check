"""Command-line entry: `uv run python -m autoresearch.scorer COMMAND`.

Results print as JSON on stdout. Usage, input and store errors exit 2; a
failed parity check exits 1.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer

from autoresearch.scorer import commands
from autoresearch.scorer.astgrep import AstGrepUnavailableError
from autoresearch.scorer.parity import parity as run_parity
from autoresearch.scorer.store import build as run_build
from scb_check.logging import configure_logging

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Offline ast_grep_score trend scorer for the autoresearch experiment.",
)

_DEFAULT_STORE = Path("autoresearch/out/store")
StoreOption = Annotated[
    Path, typer.Option("--store", help="Store directory (gitignored).")
]
SeriesOption = Annotated[
    list[str] | None,
    typer.Option(
        "--series",
        help="Restrict to a series, as manifest:series (repeatable).",
    ),
]
ResamplesOption = Annotated[
    int, typer.Option("--resamples", min=1, help="Bootstrap resamples.")
]
SeedOption = Annotated[int, typer.Option("--seed", help="Bootstrap seed.")]
ConfidenceOption = Annotated[
    float,
    typer.Option(
        "--confidence",
        min=0.5,
        max=0.999,
        help="Bootstrap interval confidence.",
    ),
]


@app.command()
def build(
    manifest: Annotated[
        list[Path],
        typer.Option("--manifest", help="Report manifest (repeatable)."),
    ],
    config: Annotated[
        Path,
        typer.Option(
            "--config", help="scb-check configuration for all manifests."
        ),
    ],
    store: StoreOption = _DEFAULT_STORE,
    jobs: Annotated[
        int,
        typer.Option(
            "--jobs",
            min=0,
            help="Snapshots analysed at once; 0 uses every CPU.",
        ),
    ] = 0,
    verbosity: Annotated[
        int, typer.Option("-v", "--verbosity", count=True, help="More logging.")
    ] = 0,
) -> None:
    """Analyse every snapshot not stored yet (resets a stale store first)."""
    configure_logging(verbosity)
    started = time.perf_counter()
    result = _guard(
        lambda: run_build(store, tuple(manifest), config, jobs=jobs)
    )
    _emit(
        {**asdict(result), "seconds": round(time.perf_counter() - started, 2)}
    )


@app.command()
def parity(
    reports: Annotated[list[Path], typer.Argument(help="Report HTML files.")],
    store: StoreOption = _DEFAULT_STORE,
) -> None:
    """Compare the full native rule set with reports from `scb-check report`."""
    configure_logging(0)
    result = _guard(lambda: run_parity(store, tuple(reports)))
    _emit(result)
    if not result["ok"]:
        raise typer.Exit(code=1)


@app.command()
def score(
    rules: Annotated[
        str,
        typer.Option(
            "--rules",
            help=(
                "Rule set: comma-separated 'native', rule ids, '-ID' to remove, "
                "candidate .yaml files, or 'none'."
            ),
        ),
    ] = "native",
    store: StoreOption = _DEFAULT_STORE,
    series: SeriesOption = None,
) -> None:
    """Flat-adjusted mean τ of one rule set, with per-series values."""
    configure_logging(0)
    started = time.perf_counter()
    result = _guard(lambda: commands.score(store, rules, tuple(series or ())))
    _emit({**result, "seconds": round(time.perf_counter() - started, 3)})


@app.command()
def compare(  # noqa: PLR0913 - CLI options
    a: Annotated[
        str, typer.Option("--a", help="Rule set A (see score --rules).")
    ],
    b: Annotated[
        str, typer.Option("--b", help="Rule set B (see score --rules).")
    ],
    store: StoreOption = _DEFAULT_STORE,
    series: SeriesOption = None,
    resamples: ResamplesOption = 2000,
    seed: SeedOption = 0,
    confidence: ConfidenceOption = 0.95,
) -> None:
    """Paired comparison A minus B with a problem bootstrap interval."""
    configure_logging(0)
    settings = commands.BootstrapSettings(resamples, seed, confidence)
    _emit(
        _guard(
            lambda: commands.compare(store, a, b, tuple(series or ()), settings)
        )
    )


@app.command()
def ablate(  # noqa: PLR0913 - CLI options
    out: Annotated[
        Path,
        typer.Option(
            "--out", help="Directory for ablation.csv and ablation.md."
        ),
    ],
    store: StoreOption = _DEFAULT_STORE,
    series: SeriesOption = None,
    resamples: ResamplesOption = 2000,
    seed: SeedOption = 0,
    confidence: ConfidenceOption = 0.95,
) -> None:
    """Solo and leave-one-out contribution of every native rule."""
    configure_logging(0)
    settings = commands.BootstrapSettings(resamples, seed, confidence)
    _emit(
        _guard(
            lambda: commands.ablate(store, out, tuple(series or ()), settings)
        )
    )


def _guard[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except (OSError, ValueError, AstGrepUnavailableError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc


def _emit(data: object) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))
