"""Command-line entry: `uv run python -m autoresearch.proposers COMMAND`.

- `image`: fetch the ast-grep documentation and build the proposer image.
- `increment`: run one increment (or `--count N`) from the saved state;
  `--accept-new-brief` continues a state whose run record differs only in
  the brief (recorded in the generation's `brief_changes.jsonl`).
- `cleanup`: delete the sandboxes of a state; `--discard-state` also
  deletes the saved state, ledger included.
- `sandboxes`: print the sandbox names of a state (they hold a digest of
  the state's path, so a pilot and the experiment never share one).
- `check`: create a throwaway sandbox and check it (tools, layout, held-out
  content absent, read-only restoration, preflight, network policy).

Exit status of `increment`: 0 done; 2 any other error (nothing saved);
3 the candidate cap is reached; 4 the token came back from a sandbox
(nothing from the increment kept); 5 every run failed without a candidate
(nothing saved); 75 a proposer hit the subscription limit (nothing saved;
run again later); 130 interrupted (nothing saved). Each ends a `--count`
loop.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Annotated

import typer

from autoresearch.proposers.check import check_sandbox
from autoresearch.proposers.image import DEFAULT_BUILD
from autoresearch.proposers.image import DEFAULT_DOCS
from autoresearch.proposers.image import POLICY
from autoresearch.proposers.image import build_context
from autoresearch.proposers.image import build_image
from autoresearch.proposers.image import docs_dir
from autoresearch.proposers.image import fetch_docs
from autoresearch.proposers.increment import BRIEFS
from autoresearch.proposers.increment import DEFAULT_STATE
from autoresearch.proposers.increment import EXIT_CAP
from autoresearch.proposers.increment import EXIT_INTERRUPTED
from autoresearch.proposers.increment import EXIT_LEAK
from autoresearch.proposers.increment import EXIT_LIMIT
from autoresearch.proposers.increment import EXIT_RUNS_FAILED
from autoresearch.proposers.increment import LEVEL_KEY
from autoresearch.proposers.increment import AllRunsFailedError
from autoresearch.proposers.increment import CapReachedError
from autoresearch.proposers.increment import Increment
from autoresearch.proposers.increment import LimitReachedError
from autoresearch.proposers.increment import RoundOutcome
from autoresearch.proposers.increment import SavedState
from autoresearch.proposers.increment import prepare_command
from autoresearch.proposers.increment import run_increment
from autoresearch.proposers.sandbox import TOKEN_ENV
from autoresearch.proposers.sandbox import Backend
from autoresearch.proposers.sandbox import OpenShell
from autoresearch.proposers.settings import DEFAULT_PROPOSERS_CONFIG
from autoresearch.proposers.settings import ProposerSettings
from autoresearch.proposers.settings import load_proposer_settings
from autoresearch.proposers.tokenguard import TokenGuard
from autoresearch.proposers.tokenguard import TokenLeakError
from autoresearch.proposers.uploads import held_out_digests
from autoresearch.proposers.uploads import visible_sources
from autoresearch.scorer.roles import DEFAULT_DATA
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.rounds import run_round
from autoresearch.scorer.settings import DEFAULT_CONFIG
from autoresearch.scorer.settings import PRESETS
from autoresearch.scorer.settings import Settings
from autoresearch.scorer.settings import load_settings
from autoresearch.scorer.splits import DEFAULT_SPLIT_FILE
from autoresearch.scorer.state import ExperimentState
from scb_check.logging import configure_logging

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Sandboxed Claude proposers for the autoresearch experiment (#41).",
)

StateOption = Annotated[
    Path, typer.Option("--state", help="Saved proposer state (gitignored).")
]
DataOption = Annotated[
    Path, typer.Option("--data", help="Role stores and manifests (gitignored).")
]
ProposersOption = Annotated[
    Path,
    typer.Option("--proposers", help="Proposer settings (proposers.toml)."),
]


@app.command()
def image(
    data: DataOption = DEFAULT_DATA,
    proposers: ProposersOption = DEFAULT_PROPOSERS_CONFIG,
) -> None:
    """Fetch the ast-grep documentation and build the proposer image."""
    settings = load_proposer_settings(proposers)
    docs = fetch_docs(DEFAULT_DOCS, settings)
    context = build_context(
        DEFAULT_BUILD, settings, DataLayout(data), Path.cwd()
    )
    build_image(context, settings)
    backend = OpenShell(settings.image_tag, POLICY)
    _emit(
        {
            "image": settings.image_tag,
            "image_id": backend.image_id(),
            "docs": str(docs),
        }
    )


@app.command()
def increment(  # noqa: PLR0913 - CLI options
    count: Annotated[
        int, typer.Option("--count", min=1, help="Increments to run in a row.")
    ] = 1,
    cap: Annotated[
        int | None,
        typer.Option(
            "--cap",
            min=1,
            help="Refuse to start once this many candidates were evaluated.",
        ),
    ] = None,
    state: StateOption = DEFAULT_STATE,
    data: DataOption = DEFAULT_DATA,
    settings: Annotated[
        Path,
        typer.Option(
            "--settings",
            help="Scorer thresholds and locality level (config.toml, "
            "config.function.toml or config.line.toml).",
        ),
    ] = DEFAULT_CONFIG,
    splits: Annotated[
        Path, typer.Option("--splits", help="Split file (splits.toml).")
    ] = DEFAULT_SPLIT_FILE,
    proposers: ProposersOption = DEFAULT_PROPOSERS_CONFIG,
    accept_new_brief: Annotated[  # noqa: FBT002 - a CLI flag
        bool,
        typer.Option(
            "--accept-new-brief",
            help="Continue a state run with another brief; any other "
            "difference is still refused. Recorded in brief_changes.jsonl.",
        ),
    ] = False,
) -> None:
    """Run increments from the saved state: sync, propose, evaluate, save."""
    configure_logging(0)
    # Taken out of this process's environment at once, so that no child
    # process (openshell, docker, git, ast-grep) inherits it.
    token = os.environ.pop(TOKEN_ENV, "")
    if not token:
        typer.echo(
            f"error: set {TOKEN_ENV} (created with `claude setup-token`)",
            err=True,
        )
        raise typer.Exit(code=2)
    if any(character.isspace() for character in token):
        # A token copied across a wrapped terminal line; the API answers 401.
        typer.echo(
            f"error: {TOKEN_ENV} contains whitespace, usually from a line "
            "break in the copied value; set it again without it",
            err=True,
        )
        raise typer.Exit(code=2)
    redact = TokenGuard(token)
    try:
        make = _increment_factory(
            state, DataLayout(data), settings, splits, proposers, token, cap
        )
    except Exception as exc:
        typer.echo(
            f"error: {type(exc).__name__}: {redact.text(str(exc))}", err=True
        )
        raise typer.Exit(code=2) from exc
    raise typer.Exit(
        code=run_increments(
            make, count, token, accept_new_brief=accept_new_brief
        )
    )


def run_increments(
    make: Callable[[], Increment],
    count: int,
    token: str,
    *,
    accept_new_brief: bool = False,
) -> int:
    """Run up to `count` increments; return the exit status (see module doc).

    Every failure ends the loop with its status and a message without the
    token; the saved state is unchanged by a failed increment.
    `accept_new_brief` applies to the first increment only; the ones after
    it find the new brief recorded.
    """
    redact = TokenGuard(token)
    for index in range(count):
        try:
            summary = run_increment(
                replace(
                    make(), accept_new_brief=accept_new_brief and index == 0
                )
            )
        except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 - each gets a status
            status, label = next(
                (status, label)
                for kind, status, label in _STATUSES
                if isinstance(exc, kind)
            )
            typer.echo(
                f"{label}: {type(exc).__name__}: {redact.text(str(exc))}; "
                "the saved state is unchanged",
                err=True,
            )
            return status
        typer.echo(redact.text(json.dumps(summary, default=str)))
    return 0


# The first matching entry decides an exception's exit status.
_STATUSES: tuple[tuple[type[BaseException], int, str], ...] = (
    (LimitReachedError, EXIT_LIMIT, "subscription limit"),
    (CapReachedError, EXIT_CAP, "cap reached"),
    (TokenLeakError, EXIT_LEAK, "token leak"),
    (AllRunsFailedError, EXIT_RUNS_FAILED, "all runs failed"),
    (KeyboardInterrupt, EXIT_INTERRUPTED, "interrupted"),
    (Exception, 2, "error"),
)


def _increment_factory(  # noqa: PLR0913 - the inputs of an increment
    state: Path,
    data: DataLayout,
    settings_path: Path,
    splits: Path,
    proposers: Path,
    token: str,
    cap: int | None,
) -> Callable[[], Increment]:
    settings = load_proposer_settings(proposers)
    scorer = load_settings(settings_path)
    backend = OpenShell(settings.image_tag, POLICY)
    docs = docs_dir(DEFAULT_DOCS, settings)
    sources = visible_sources(data, docs)
    forbidden = held_out_digests(data)
    record = run_record(settings, scorer, splits, backend.image_id())
    brief = BRIEFS[scorer.level].read_text("utf-8")
    prepare = prepare_command(scorer.level, settings_path.read_text("utf-8"))

    def evaluate(candidates: Path, evaluation: Path) -> RoundOutcome:
        result = run_round(
            candidates, data, ExperimentState(evaluation), scorer, splits
        )
        return RoundOutcome(result["verdicts"], result["evaluated_total"])

    def make() -> Increment:
        return Increment(
            state=state,
            backend=backend,
            evaluate=evaluate,
            settings=settings,
            sources=sources,
            forbidden=forbidden,
            token=token,
            run_record=record,
            brief=brief,
            prepare=prepare,
            cap=cap,
            log=lambda message: typer.echo(message, err=True),
        )

    return make


def run_record(
    settings: ProposerSettings, scorer: Settings, splits: Path, image_id: str
) -> dict[str, str]:
    """What a run depends on; an increment refuses a state recorded otherwise.

    The brief is the one of the settings' locality level. At level `file`
    the record has exactly the keys it had before the locality gate, so the
    code of that time can still continue a state the new code continued.
    """
    level = {} if scorer.level == "file" else {LEVEL_KEY: scorer.level}
    return {
        "image": settings.image_tag,
        "image_id": image_id,
        "claude_code_version": settings.claude_code_version,
        "scb_check_commit": settings.scb_check_commit,
        "model": settings.model,
        "effort": settings.effort,
        "proposers_config_sha256": settings.sha256,
        "scorer_config_sha256": scorer.sha256,
        "split_sha256": hashlib.sha256(splits.read_bytes()).hexdigest(),
        **level,
        "brief_sha256": hashlib.sha256(
            BRIEFS[scorer.level].read_bytes()
        ).hexdigest(),
        "evaluation_ledger": "evaluation/ledger.jsonl",
    }


@app.command()
def cleanup(
    state: StateOption = DEFAULT_STATE,
    proposers: ProposersOption = DEFAULT_PROPOSERS_CONFIG,
    discard_state: Annotated[  # noqa: FBT002 - a CLI flag
        bool,
        typer.Option(
            "--discard-state",
            help="Also delete the saved state, its ledger and transcripts.",
        ),
    ] = False,
) -> None:
    """Delete the proposers' sandboxes (and, on request, the saved state)."""
    settings = load_proposer_settings(proposers)
    backend = OpenShell(settings.image_tag, POLICY)
    names = delete_sandboxes(backend, settings, state)
    removed: dict[str, object] = {"sandboxes": names}
    if discard_state:
        saved = SavedState(state)
        with saved.exclusive():
            pass
        shutil.rmtree(state, ignore_errors=True)
        removed["state"] = str(state)
    _emit(removed)


def delete_sandboxes(
    backend: Backend, settings: ProposerSettings, state: Path
) -> list[str]:
    """Delete the sandboxes of the state at `state`, and only those."""
    names = [settings.sandbox(state, proposer) for proposer in settings.names]
    for name in names:
        backend.delete(name)
    return names


@app.command()
def sandboxes(
    state: StateOption = DEFAULT_STATE,
    proposers: ProposersOption = DEFAULT_PROPOSERS_CONFIG,
) -> None:
    """Print the sandbox names of a state, one per line (for `openshell logs`)."""
    settings = load_proposer_settings(proposers)
    for proposer in settings.names:
        typer.echo(settings.sandbox(state, proposer))


@app.command()
def check(
    data: DataOption = DEFAULT_DATA,
    proposers: ProposersOption = DEFAULT_PROPOSERS_CONFIG,
    keep: Annotated[  # noqa: FBT002 - a CLI flag
        bool, typer.Option("--keep", help="Keep the check sandbox afterwards.")
    ] = False,
) -> None:
    """Create a throwaway sandbox from the image and check it."""
    configure_logging(0)
    settings = load_proposer_settings(proposers)
    layout = DataLayout(data)
    result = check_sandbox(
        OpenShell(settings.image_tag, POLICY),
        settings,
        visible_sources(layout, docs_dir(DEFAULT_DOCS, settings)),
        held_out_digests(layout),
        presets={
            level: path.read_text("utf-8") for level, path in PRESETS.items()
        },
        keep=keep,
    )
    _emit(result)
    if not result["ok"]:
        raise typer.Exit(code=1)


def _emit(data: object) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))
