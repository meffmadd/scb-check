"""Run ast-grep through scb-check's boundary, failing loudly instead of matching nothing.

`scb_check.analysis.astgrep.run_sg` returns no hits when ast-grep is missing or
fails. The scorer must never score a rule as matching nothing for that reason,
so every scan adds a canary rule and a canary file; a scan whose canary hit is
missing raises `AstGrepUnavailableError`.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from scb_check import pipeline
from scb_check.analysis.astgrep import run_sg
from scb_check.models import AstGrepHit

type Runner = Callable[[tuple[Path, ...], Path], tuple[AstGrepHit, ...]]

CANARY_ID = "autoresearch-scorer-canary"
_CANARY_RULE = f"""id: {CANARY_ID}
language: python
severity: warning
message: proves that ast-grep ran
rule:
  pattern: autoresearch_scorer_canary
"""
# The trailing marker lets test fakes, which match `hit:<rule id>`, find it too.
_CANARY_SOURCE = f"autoresearch_scorer_canary  # hit:{CANARY_ID}\n"
_MAX_FILES_PER_SCAN = 2000


class AstGrepUnavailableError(RuntimeError):
    """Raised when ast-grep did not run or rejected the rules."""


def scan(
    rule_text: str,
    files: tuple[Path, ...],
    work_dir: Path,
    *,
    runner: Runner | None = None,
) -> tuple[AstGrepHit, ...]:
    """Scan `files` with the rules in `rule_text`, one invocation per 2,000 files.

    Hits on the canary are removed. Raises `AstGrepUnavailableError` when any
    invocation lacks the canary hit: no working binary, a non-zero exit (for
    example an invalid rule) or unparseable output. `runner` replaces
    scb-check's `run_sg` as the boundary that is called.
    """
    run = runner or run_sg
    work_dir.mkdir(parents=True, exist_ok=True)
    canary = (work_dir / "canary.py").resolve()
    if not canary.is_file():
        canary.write_text(_CANARY_SOURCE, encoding="utf-8")
    with NamedTemporaryFile(
        "w", suffix=".yaml", dir=work_dir, encoding="utf-8", delete=False
    ) as stream:
        stream.write(_with_canary(rule_text))
        rules_path = Path(stream.name)
    try:
        return tuple(
            hit
            for start in range(0, max(len(files), 1), _MAX_FILES_PER_SCAN)
            for hit in _scan_chunk(
                run,
                files[start : start + _MAX_FILES_PER_SCAN],
                rules_path,
                canary,
            )
        )
    finally:
        rules_path.unlink(missing_ok=True)


def _scan_chunk(
    run: Runner, files: tuple[Path, ...], rules_path: Path, canary: Path
) -> tuple[AstGrepHit, ...]:
    found = run((canary, *files), rules_path)
    if not any(
        hit.rule_id == CANARY_ID and hit.file == canary for hit in found
    ):
        raise AstGrepUnavailableError(
            "ast-grep did not run or rejected the rules; "
            "check the rule file and the ast-grep installation"
        )
    return tuple(
        hit for hit in found if hit.rule_id != CANARY_ID and hit.file != canary
    )


def require_ast_grep(work_dir: Path, rule_text: str = "") -> None:
    """Raise `AstGrepUnavailableError` unless ast-grep runs and accepts `rule_text`."""
    scan(rule_text, (), work_dir)


@contextmanager
def checked_native_scans(work_dir: Path) -> Iterator[None]:
    """Route scb-check's own ast-grep calls in `analyze` through `scan`.

    scb-check's pipeline returns no hits when ast-grep fails on a snapshot
    (a rejected rule, a crash, an over-long argument list). Inside this
    context every pipeline scan carries the canary, so such a failure raises
    `AstGrepUnavailableError` instead of storing native rules as matching
    nothing. The pipeline's boundary is restored on exit.
    """
    original = pipeline.run_sg

    def checked(
        files: tuple[Path, ...], rules_path: Path
    ) -> tuple[AstGrepHit, ...]:
        return scan(
            rules_path.read_text("utf-8"), files, work_dir, runner=original
        )

    pipeline.run_sg = checked  # ty: ignore[invalid-assignment] - deliberate, restored below
    try:
        yield
    finally:
        pipeline.run_sg = original


def _with_canary(rule_text: str) -> str:
    text = rule_text.rstrip()
    while text.endswith("---"):
        text = text.removesuffix("---").rstrip()
    return f"{text}\n---\n{_CANARY_RULE}" if text else _CANARY_RULE
