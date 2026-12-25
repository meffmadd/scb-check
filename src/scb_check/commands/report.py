"""Analyze ordered directories and atomically publish an offline HTML report."""

import tomllib
from collections.abc import Callable
from concurrent.futures import BrokenExecutor
from concurrent.futures import ProcessPoolExecutor
from dataclasses import fields
from functools import partial
from importlib import metadata
from itertools import pairwise
from multiprocessing import get_context
from os import cpu_count
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

import typer

from scb_check.analysis.tree_diff import pair_sloc_texts
from scb_check.analysis.tree_diff import sloc_texts
from scb_check.commands.validation import ensure_files_parsed
from scb_check.config import Config
from scb_check.config import config_sha256
from scb_check.config import load_config
from scb_check.logging import configure_logging
from scb_check.logging import get_logger
from scb_check.models import MetricResult
from scb_check.models import Report
from scb_check.models import ReportProvenance
from scb_check.models import SlocTexts
from scb_check.models import SnapshotSeries
from scb_check.pipeline import analyze
from scb_check.reporting.comparison import compute_churn
from scb_check.reporting.plot import read_report_data
from scb_check.reporting.plot import render_trend_html
from scb_check.reporting.score import compute_report
from scb_check.reporting.score import serialize_report
from scb_check.reporting.trend import build_aligned_trend

# One analysed snapshot: its plain report and its SLOC line texts for churn.
type _Analysed = tuple[Report, SlocTexts]


def report(  # noqa: PLR0913
    paths: Annotated[
        list[Path] | None,
        typer.Argument(
            exists=True,
            file_okay=False,
            resolve_path=True,
            help="At least two source directories, in supplied order.",
        ),
    ] = None,
    *,
    manifest: Annotated[
        Path | None,
        typer.Option(
            "--manifest",
            help="TOML manifest with named series and ordered steps.",
        ),
    ] = None,
    output: Annotated[
        Path, typer.Option("--output", help="HTML output path.")
    ] = Path("report.html"),
    config_path: Annotated[
        Path | None,
        typer.Option("--config", help="Explicit shared config path."),
    ] = None,
    include_all: Annotated[
        bool,
        typer.Option(
            "--include-all",
            help="Include gitignored files and normally suppressed findings in every input.",
        ),
    ] = False,
    disable_sg: Annotated[
        bool,
        typer.Option(
            "--disable-sg", help="Disable ast-grep analysis in every input."
        ),
    ] = False,
    full: Annotated[
        bool,
        typer.Option(
            "--full",
            help="Plot every report field, not only each metric's headline fields.",
        ),
    ] = False,
    reuse: Annotated[
        Path | None,
        typer.Option(
            "--reuse",
            exists=True,
            dir_okay=False,
            help=(
                "Take snapshots for matching directories from a previous report "
                "written with the same version, flags and config."
            ),
        ),
    ] = None,
    jobs: Annotated[
        int,
        typer.Option(
            "--jobs",
            min=0,
            help=(
                "Analyse up to N snapshots at once in separate processes; "
                "0 uses every available CPU."
            ),
        ),
    ] = 0,
    verbosity: Annotated[
        int,
        typer.Option(
            "-v",
            "--verbosity",
            count=True,
            help="Increase logging detail: -v for info, -vv for debug.",
        ),
    ] = 0,
) -> None:
    """Plot headline snapshot values and adjacent churn with trend summaries in offline HTML."""
    configure_logging(verbosity)
    try:
        steps, sources = _load_inputs(tuple(paths or ()), manifest)
        _validate_output(output)
        config = load_config(config_path, Path.cwd())
        provenance = ReportProvenance(
            scb_check_version=metadata.version("scb-check"),
            include_all=include_all,
            disable_sg=disable_sg,
            config_sha256=config_sha256(config),
        )
        reused, reused_churn = (
            ({}, {}) if reuse is None else _reusable_data(reuse, provenance)
        )
        _log_reuse(sources, reused, reused_churn)
        # Churn needs both trees' SLOC line texts, so a reused snapshot is still
        # analysed when a churn pair it belongs to was not reused.
        unpaired = {
            path
            for pair in _adjacent_pairs(sources)
            if pair not in reused_churn
            for path in pair
        }
        pending = tuple(
            path
            for path in _unique_paths(sources)
            if path not in reused or path in unpaired
        )
        workers = min((cpu_count() or 1) if jobs == 0 else jobs, len(pending))
        # A partial of a module-level function pickles into spawned workers.
        analyse = partial(
            _analyse_snapshot,
            config=config,
            include_all=include_all,
            disable_sg=disable_sg,
        )
        # Only each analysed tree's report and churn projection outlive its analysis.
        analysed: dict[Path, _Analysed] = {}
        if workers > 1:
            analysed = _analyse_in_parallel(
                pending, analyse, workers=workers, verbosity=verbosity
            )

        def analysed_snapshot(path: Path) -> _Analysed:
            if path not in analysed:
                analysed[path] = analyse(path)
            return analysed[path]

        def load_snapshot(path: Path) -> Report:
            return reused[path] if path in reused else analysed_snapshot(path)[0]

        def load_churn(before: Path, after: Path) -> MetricResult:
            if (before, after) in reused_churn:
                return reused_churn[before, after]
            return compute_churn(
                pair_sloc_texts(
                    analysed_snapshot(before)[1], analysed_snapshot(after)[1]
                )
            )

        trend = build_aligned_trend(steps, sources, load_snapshot, load_churn)
        html = render_trend_html(trend, full=full, provenance=provenance)
        _write_html(output, html)
    except (OSError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"Wrote {output.resolve()}")


def _analyse_snapshot(
    path: Path, *, config: Config, include_all: bool, disable_sg: bool
) -> _Analysed:
    """Analyse one snapshot into a plain report and its SLOC line texts for churn.

    No IR or native trees cross processes; both results pickle as plain data.
    """
    result = analyze(path, config, include_all=include_all, disable_sg=disable_sg)
    ensure_files_parsed(result, path)
    return serialize_report(compute_report(result)), dict(sloc_texts(result, path))


def _analyse_in_parallel(
    paths: tuple[Path, ...],
    analyse: Callable[[Path], _Analysed],
    *,
    workers: int,
    verbosity: int,
) -> dict[Path, _Analysed]:
    """Analyse `paths` in spawned workers; raise the earliest failure in input order."""
    get_logger(__name__).info(
        "analysing %d snapshot directories in %d processes", len(paths), workers
    )
    # Spawn, not fork: forking a process that may hold threads is unsafe on macOS.
    with ProcessPoolExecutor(
        max_workers=workers,
        mp_context=get_context("spawn"),
        initializer=configure_logging,
        initargs=(verbosity,),
    ) as pool:
        futures = [pool.submit(analyse, path) for path in paths]
        try:
            return {
                path: future.result()
                for path, future in zip(paths, futures, strict=True)
            }
        except BrokenExecutor as exc:
            raise OSError(
                "a snapshot worker process stopped unexpectedly; "
                "retry with a lower --jobs value"
            ) from exc
        finally:
            # No-op after success; after a failure, skip snapshots not yet started.
            pool.shutdown(cancel_futures=True)


def _adjacent_pairs(
    sources: tuple[SnapshotSeries, ...],
) -> set[tuple[Path, Path]]:
    """Return every (earlier, later) pair of directories at neighboring steps."""
    return {
        (before, after)
        for source in sources
        for before, after in pairwise(source.paths)
        if before is not None and after is not None
    }


def _unique_paths(sources: tuple[SnapshotSeries, ...]) -> tuple[Path, ...]:
    """Return each declared directory once, in first-declared order."""
    return tuple(
        dict.fromkeys(
            path for source in sources for path in source.paths if path is not None
        )
    )


def _load_inputs(
    paths: tuple[Path, ...],
    manifest: Path | None,
) -> tuple[tuple[str, ...], tuple[SnapshotSeries, ...]]:
    if manifest is not None:
        if paths:
            raise ValueError("cannot combine positional paths with --manifest")
        return _load_manifest(manifest)
    if len(paths) < 2:  # noqa: PLR2004 - positional comparisons require two inputs
        raise ValueError("require at least two paths or --manifest")
    return (
        tuple(f"{index + 1}: {path.name}" for index, path in enumerate(paths)),
        (SnapshotSeries("", paths),),
    )


def _load_manifest(
    manifest: Path,
) -> tuple[tuple[str, ...], tuple[SnapshotSeries, ...]]:
    with manifest.open("rb") as stream:
        data = tomllib.load(stream)
    if set(data) != {"steps", "series"}:
        raise ValueError("manifest requires exactly 'steps' and 'series'")
    steps = _manifest_steps(data["steps"])
    series = data["series"]
    if not isinstance(series, dict) or not series:
        raise ValueError("manifest series must be a nonempty table")
    sources = []
    for name, entries in series.items():
        if not name or not isinstance(entries, dict):
            raise ValueError("each series must be a named table of step paths")
        sources.append(_manifest_series(name, entries, steps, manifest.parent))
    return steps, tuple(sources)


def _manifest_steps(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError("manifest steps must be nonempty, unique strings")
    steps: list[str] = []
    for step in value:
        if not isinstance(step, str) or not step:
            raise ValueError("manifest steps must be nonempty, unique strings")
        steps.append(step)
    if len(set(steps)) != len(steps):
        raise ValueError("manifest steps must be nonempty, unique strings")
    return tuple(steps)


def _manifest_series(
    name: str,
    entries: dict[str, object],
    steps: tuple[str, ...],
    base: Path,
) -> SnapshotSeries:
    if unknown := entries.keys() - set(steps):
        raise ValueError(
            f"series {name!r} references undeclared steps: {sorted(unknown)!r}"
        )
    paths: dict[str, Path] = {}
    for step in steps:
        if step not in entries:
            continue
        value = entries[step]
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"series {name!r} step {step!r} requires a nonempty directory path"
            )
        path = (base / value).resolve()
        if not path.is_dir():
            raise ValueError(
                f"invalid source directory for series {name!r} step {step!r}: {path}"
            )
        paths[step] = path
    return SnapshotSeries(name, tuple(paths.get(step) for step in steps))


def _reusable_data(
    previous: Path, provenance: ReportProvenance
) -> tuple[dict[Path, Report], dict[tuple[Path, Path], MetricResult]]:
    """Read a previous report, refusing any whose snapshots were made differently."""
    try:
        recorded, snapshots, churn = read_report_data(previous.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot reuse {previous}: {exc}") from exc
    if differences := [
        f"{item.name} (previous {getattr(recorded, item.name)!r}, "
        f"current {getattr(provenance, item.name)!r})"
        for item in fields(ReportProvenance)
        if getattr(recorded, item.name) != getattr(provenance, item.name)
    ]:
        raise ValueError(
            f"cannot reuse {previous}: its snapshots were produced differently: "
            + "; ".join(differences)
        )
    return dict(snapshots), dict(churn)


def _log_reuse(
    sources: tuple[SnapshotSeries, ...],
    reused: dict[Path, Report],
    reused_churn: dict[tuple[Path, Path], MetricResult],
) -> None:
    paths = {path for source in sources for path in source.paths if path is not None}
    pairs = _adjacent_pairs(sources)
    if reused or reused_churn:
        get_logger(__name__).info(
            "reusing %d of %d snapshot directories and %d of %d churn pairs",
            len(paths & reused.keys()),
            len(paths),
            len(pairs & reused_churn.keys()),
            len(pairs),
        )


def _validate_output(output: Path) -> None:
    if not output.parent.is_dir():
        raise ValueError(f"output parent does not exist: {output.parent}")
    if output.is_dir():
        raise ValueError(f"output is a directory: {output}")


def _write_html(output: Path, html: str) -> None:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output.parent,
            prefix=f".{output.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(html)
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
