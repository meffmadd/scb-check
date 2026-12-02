"""One increment: sync the saved state into the sandboxes, run the proposers, evaluate.

The saved state is a directory of generations:

    <state>/
      current -> generations/NNNN     the saved state (a symbolic link)
      generations/NNNN/
        run.json                      run record: image, versions, model, effort, digests
        progress.json                 increments, candidates evaluated, accepted, dry streak
        history.jsonl                 every submitted candidate with its verdict
        brief_changes.jsonl           brief changes accepted with
                                      --accept-new-brief (only once there is one)
        proposers/<p>/notes.md        private notes of one proposer
        proposers/<p>/work/           its scratch space
        evaluation/                   #40's state: ledger.jsonl, rules/, verdicts/
        transcripts/increment-NNNN/<p>.jsonl
      attempts/increment-NNNN-<time>-<id>/<p>.jsonl   transcripts as they stream in
      .lock

An increment works on a copy of the current generation and replaces the
`current` link only after #40's round evaluation and every other step have
completed. Any failure, interruption or subscription-limit error discards the
copy, so the saved state stays byte-identical and the next increment starts
from it. Transcripts are streamed to `attempts/` as runs proceed; a completed
increment moves them into its generation, a failed one leaves them there.

The script never calls #40's final evaluation.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import uuid
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from autoresearch.proposers import layout as sandbox
from autoresearch.proposers.layout import LIMITS
from autoresearch.proposers.remote import TMP
from autoresearch.proposers.remote import expected_listing
from autoresearch.proposers.remote import extract
from autoresearch.proposers.remote import limits_json
from autoresearch.proposers.remote import listing_differences
from autoresearch.proposers.remote import parse_listing
from autoresearch.proposers.remote import program
from autoresearch.proposers.remote import program_name
from autoresearch.proposers.sandbox import Backend
from autoresearch.proposers.sandbox import SandboxError
from autoresearch.proposers.settings import ProposerSettings
from autoresearch.proposers.tokenguard import TokenGuard
from autoresearch.proposers.tokenguard import TokenLeakError
from autoresearch.proposers.uploads import ProposerFiles
from autoresearch.proposers.uploads import Sources
from autoresearch.proposers.uploads import guard
from autoresearch.proposers.uploads import stage
from autoresearch.scorer.gates import FORMAT
from autoresearch.scorer.ledger import Ledger
from autoresearch.scorer.settings import Settings
from autoresearch.scorer.state import ExperimentState
from autoresearch.scorer.store import write_bytes
from autoresearch.scorer.store import write_json

DEFAULT_STATE = Path("autoresearch/out/proposers-file")
BRIEF = Path(__file__).resolve().parent / "brief.md"
BRIEF_KEY = "brief_sha256"
BRIEF_CHANGES = "brief_changes.jsonl"
# The brief of each locality level (#42): `brief.md` at level `file`; the
# others are `brief.md` with the level's passages, the experimenter's text,
# and without the two sentences #41 added for level `file` only.
BRIEFS = {
    "file": BRIEF,
    "function": BRIEF.with_name("brief.function.md"),
    "line": BRIEF.with_name("brief.line.md"),
}
EXIT_CAP = 3
EXIT_LEAK = 4
EXIT_RUNS_FAILED = 5
EXIT_INTERRUPTED = 130
EXIT_LIMIT = 75
_LIMIT = re.compile(
    r"(usage|rate|session|weekly|5-hour|five-hour) limit|hit your limit"
    r"|limit (reached|will reset|resets)|out of (extra )?usage",
    flags=re.IGNORECASE,
)
# The token arrives on standard input and lives only in the run's
# environment. HOME and the configuration directory are fresh per run, so a
# proposer starts without memory other than notes.md.
# Built-in tools a proposer gets: files and a shell, nothing that reaches
# the network or starts a subagent. `--tools` sets the built-in set;
# `--disallowedTools` also removes the web, subagent, skill and MCP tools by
# name, and the only MCP configuration is an empty one.
PROPOSER_TOOLS = ("Bash", "Read", "Edit", "Write", "Glob", "Grep")
DENIED_TOOLS = (
    "WebSearch",
    "WebFetch",
    "Agent",
    "Task",
    "Skill",
    "ToolSearch",
    "mcp__*",
)
NO_MCP = '{"mcpServers":{}}'
# The token arrives on standard input and lives only in the run's
# environment. HOME and the configuration directory are fresh per run, so a
# proposer starts without memory other than notes.md. The prompt comes last,
# after a flag without values, because --tools and --mcp-config take several.
PROPOSER_SCRIPT = (
    "IFS= read -r CLAUDE_CODE_OAUTH_TOKEN || true; "
    "export CLAUDE_CODE_OAUTH_TOKEN; "
    "export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1 "
    "ENABLE_CLAUDEAI_MCP_SERVERS=false; "
    'home=$(mktemp -d); export HOME="$home" CLAUDE_CONFIG_DIR="$home/.claude"; '
    'exec claude --tools "$4" --disallowedTools "$5" '
    '--strict-mcp-config --mcp-config "$6" '
    '--model "$2" --effort "$3" '
    "--dangerously-skip-permissions --no-session-persistence "
    '--output-format stream-json --verbose -p "$1" < /dev/null'
)
_WEB_BLOCKS = frozenset(
    {"server_tool_use", "web_search_tool_result", "web_fetch_tool_result"}
)
PREPARE = ("preflight", "--prepare")


def brief_for(scorer: Settings) -> Path:
    """The brief of the settings' level; refuses settings it would misstate.

    `brief.md` tells proposers the first failed gate, the level briefs every
    failed gate; `brief.line.md` says that each match covers one line.
    """
    level = scorer.level
    if level == "file" and scorer.all_failed_gates:
        raise ValueError(
            "brief.md tells proposers the first failed gate only; level "
            "file runs without [verdicts] all_failed_gates"
        )
    if level != "file" and not scorer.all_failed_gates:
        raise ValueError(
            f"brief.{level}.md tells proposers every failed gate; set "
            "[verdicts] all_failed_gates = true"
        )
    if (
        scorer.locality is not None
        and level == "line"
        and scorer.locality.max_match_lines != 1
    ):
        raise ValueError(
            "brief.line.md says each match covers one line; reword it "
            "before running with max_match_lines = "
            f"{scorer.locality.max_match_lines}"
        )
    return BRIEFS[level]


# Only run records of levels `function` and `line` hold the level; a record
# without it (all records before the locality gate) is level `file`.
LEVEL_KEY = "locality_level"


def prepare_command(level: str, settings_text: str) -> tuple[str, ...]:
    """The preflight preparation at every sync, with the experiment's settings.

    At level `file` it is unchanged, so an image built before the locality
    gate keeps working; at other levels the scorer settings are passed as
    text, and preflight keeps them in its cache for its reports.
    """
    if level == "file":
        return PREPARE
    return (*PREPARE, "--settings-text", settings_text)


class LimitReachedError(RuntimeError):
    """A proposer run hit the subscription limit; the increment was discarded."""


class AllRunsFailedError(RuntimeError):
    """Every run failed and none left a candidate; nothing was saved."""


class WebAccessError(RuntimeError):
    """A transcript shows a web or MCP tool; the increment was discarded."""


class CapReachedError(RuntimeError):
    """The total of evaluated candidates has reached the cap."""


class RunRecordError(ValueError):
    """The image, versions, model or settings differ from the run record."""


@dataclass(frozen=True, slots=True)
class RoundOutcome:
    """What the increment needs from #40's round evaluation."""

    verdicts: Mapping[str, str]
    evaluated_total: int


type Evaluator = Callable[[Path, Path], RoundOutcome]
"""Evaluate a folder of candidate folders against an evaluation state directory."""


@dataclass(frozen=True, slots=True)
class Progress:
    """Counts after the last completed increment."""

    increments: int = 0
    evaluated_total: int = 0
    accepted_total: int = 0
    increments_without_acceptance: int = 0


@dataclass(frozen=True, slots=True)
class Increment:
    """Everything one increment needs; the sandboxes and evaluation are seams."""

    state: Path
    backend: Backend
    evaluate: Evaluator
    settings: ProposerSettings
    sources: Sources
    forbidden: frozenset[str]
    token: str
    run_record: Mapping[str, str]
    brief: str
    prepare: tuple[str, ...] = PREPARE
    cap: int | None = None
    # Continue a state whose run record differs only in the brief's digest.
    accept_new_brief: bool = False
    log: Callable[[str], None] = lambda _message: None


def run_increment(increment: Increment) -> dict[str, Any]:
    """Run one increment from the saved state; see the module doc."""
    TokenGuard(increment.token)  # refuses an empty token
    saved = SavedState(increment.state)
    with saved.exclusive(), saved.evaluation_locked():
        saved.recover()
        current = saved.current()
        progress = read_progress(current)
        if (
            increment.cap is not None
            and progress.evaluated_total >= increment.cap
        ):
            raise CapReachedError(
                f"{progress.evaluated_total} candidates evaluated, cap "
                f"{increment.cap}: no increment started"
            )
        brief_change = _check_run_record(
            current,
            increment.run_record,
            accept_new_brief=increment.accept_new_brief,
        )
        number = progress.increments + 1
        work = saved.begin()
        try:
            summary = _Steps(
                increment, work, number, progress, brief_change
            ).run()
            saved.commit(work, number)
        except BaseException:
            remove_tree(work)
            raise
        remove_tree(summary.pop("attempt"))
        return summary


class _Steps:
    """The steps of one increment, on the working copy `work`."""

    def __init__(
        self,
        increment: Increment,
        work: Path,
        number: int,
        progress: Progress,
        brief_change: tuple[str | None, str | None] | None = None,
    ) -> None:
        self.increment = increment
        self.brief_change = brief_change
        self.settings = increment.settings
        self.backend = increment.backend
        self.work = work
        self.number = number
        self.progress = progress
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.attempt = (
            increment.state
            / "attempts"
            / f"increment-{number:04d}-{stamp}-{uuid.uuid4().hex[:6]}"
        )

    def run(self) -> dict[str, Any]:
        names = self.settings.names
        with TemporaryDirectory(prefix="autoresearch-increment-") as scratch:
            root = Path(scratch)
            self.increment.log(f"increment {self.number}: syncing sandboxes")
            self.sync(root / "stage")
            self.increment.log(f"increment {self.number}: running proposers")
            runs = self.run_proposers()
            if leaked := sorted(p for p, run in runs.items() if run.leaked):
                self.discard_attempt()
                raise TokenLeakError(
                    f"the transcript of proposer(s) {', '.join(leaked)} holds "
                    "the token; the increment and its transcripts were discarded"
                )
            if web := sorted(p for p, run in runs.items() if run.web):
                raise WebAccessError(
                    f"the transcript of proposer(s) {', '.join(web)} shows a "
                    "web search, web fetch or MCP tool, which the run must not "
                    "have; the increment was discarded"
                )
            if limited := sorted(p for p, run in runs.items() if run.limited):
                raise LimitReachedError(
                    f"proposer(s) {', '.join(limited)} hit the subscription "
                    "limit; the increment was discarded. Run it again later."
                )
            self.increment.log(f"increment {self.number}: collecting outboxes")
            # A proposer whose processes could not be stopped lost its
            # sandbox: nothing of its run is taken, its saved notes stay.
            downloads = {
                p: self.download(p, root / "downloads" / p)
                for p in names
                if runs[p].stopped
            }
            candidates = root / "candidates"
            taken = self.collect(downloads, candidates)
            if not taken and all(
                run.status != 0 or not run.stopped for run in runs.values()
            ):
                # A bad or expired token, or a broken image, fails every run
                # at once: committing that as a dry increment would let a
                # --count loop burn through increments.
                raise AllRunsFailedError(
                    "every proposer run failed ("
                    + ", ".join(f"{p}: {r.status}" for p, r in runs.items())
                    + ") and none left a candidate; nothing was saved. See "
                    f"the transcripts in {self.attempt}"
                )
            self.increment.log(
                f"increment {self.number}: evaluating {len(taken)} candidate(s)"
            )
            outcome = self.increment.evaluate(
                candidates, self.work / "evaluation"
            )
            self.save(downloads, taken, outcome)
        return self.summary(runs, taken, outcome)

    # -- sync ---------------------------------------------------------------

    def sync(self, staging: Path) -> None:
        """Stage and guard every upload, then bring each sandbox up to date."""
        staged = {
            proposer: stage(
                staging / proposer,
                self.increment.sources,
                ProposerFiles(
                    accepted=self.work / "evaluation" / "rules",
                    history=self.work / "history.jsonl",
                    notes=self.proposer_dir(proposer) / sandbox.NOTES,
                    work=self.proposer_dir(proposer) / sandbox.WORK,
                ),
            )
            for proposer in self.settings.names
        }
        guard(staged.values(), self.increment.forbidden)
        for proposer, folder in staged.items():
            name = self.settings.sandbox(self.increment.state, proposer)
            if not self.backend.exists(name):
                self.increment.log(f"creating sandbox {name}")
                self.backend.create(name)
            try:
                sync_sandbox(self.backend, name, folder, self.increment.prepare)
            except Exception as exc:  # noqa: BLE001 - any failure: start over
                # A sandbox that did not sync is never reused: recreate it
                # from the saved state, once.
                self.increment.log(
                    f"sync of {name} failed ({exc}); recreating it"
                )
                self.backend.delete(name)
                self.backend.create(name)
                sync_sandbox(self.backend, name, folder, self.increment.prepare)

    def proposer_dir(self, proposer: str) -> Path:
        return self.work / "proposers" / proposer

    # -- run ----------------------------------------------------------------

    def run_proposers(self) -> dict[str, _Run]:
        """Start every proposer at once and wait for all of them."""
        self.attempt.mkdir(parents=True)
        names = self.settings.names
        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            futures = {p: pool.submit(self.run_proposer, p) for p in names}
            return {p: future.result() for p, future in futures.items()}

    def discard_attempt(self) -> None:
        """Delete this increment's streamed transcripts."""
        remove_tree(self.attempt)

    def run_proposer(self, proposer: str) -> _Run:
        guard = TokenGuard(self.increment.token)
        limited = leaked = web = False
        stored = dropped = 0
        path = self.attempt / f"{proposer}.jsonl"
        with path.open("w", encoding="utf-8") as transcript:

            def on_line(line: str) -> None:
                nonlocal limited, leaked, web, stored, dropped
                limited = limited or is_limit_error(line)
                web = web or uses_web(line)
                leaked = leaked or guard.found(line.encode("utf-8"))
                # The literal token never reaches the disk; the run is
                # discarded anyway when any encoding of it appears.
                text = guard.text(line)
                size = len(text.encode("utf-8"))
                if dropped or stored + size > LIMITS.transcript_bytes:
                    dropped += size
                    return
                stored += size
                transcript.write(text)
                transcript.flush()

            status = self.backend.run(
                self.settings.sandbox(self.increment.state, proposer),
                proposer_argv(
                    self.increment.brief,
                    self.settings.model,
                    self.settings.effort,
                ),
                stdin=self.increment.token.encode("utf-8") + b"\n",
                timeout=self.settings.run_minutes * 60,
                on_line=on_line,
            )
            if dropped:
                transcript.write(
                    json.dumps(
                        {
                            "type": "autoresearch",
                            "subtype": "transcript_truncated",
                            "limit_bytes": LIMITS.transcript_bytes,
                            "dropped_bytes": dropped,
                        }
                    )
                    + "\n"
                )
        leaked = leaked or guard.found(path.read_bytes())
        stopped = self.stop(proposer)
        return _Run(
            status=status,
            limited=limited,
            leaked=leaked,
            web=web,
            stopped=stopped,
        )

    def stop(self, proposer: str) -> bool:
        """End every process of the run; delete the sandbox if that fails.

        A run counts as finished only when nothing it started is alive: a
        leftover process could keep using the subscription or rewrite the
        outbox during the download. Returns whether the sandbox survives.
        """
        name = self.settings.sandbox(self.increment.state, proposer)
        try:
            _run_program(self.backend, name, program("stop"))
        except SandboxError as exc:
            self.increment.log(
                f"processes of {name} could not be stopped ({exc}); deleting "
                f"it, so proposer {proposer} contributes nothing this time"
            )
            self.backend.delete(name)
            return False
        return True

    # -- collect ------------------------------------------------------------

    def download(self, proposer: str, target: Path) -> _Download:
        """Fetch what the run left (see `fetch`); refuse the token."""
        download = fetch(
            self.backend,
            self.settings.sandbox(self.increment.state, proposer),
            target,
            self.settings.candidates_per_proposer,
        )
        if TokenGuard(self.increment.token).files_with_token([target]):
            self.discard_attempt()
            raise TokenLeakError(
                f"files downloaded from proposer {proposer} hold the token; "
                "the increment and its transcripts were discarded"
            )
        return download

    def collect(
        self, downloads: Mapping[str, _Download], candidates: Path
    ) -> list[_Taken]:
        """The first numbered candidates of each proposer; over-limit ones get `format`."""
        candidates.mkdir()
        taken = []
        for proposer, download in downloads.items():
            numbered = sorted(
                (int(number), problem)
                for number, problem in download.report["candidates"].items()
            )
            for number, problem in numbered:
                name = f"{proposer}-{number}"
                if problem != "ok":
                    self.increment.log(f"{name} not evaluated: {problem}")
                    taken.append(_Taken(name, proposer, number, None, FORMAT))
                    continue
                source = download.folder / sandbox.OUTBOX / str(number)
                copy_plain(source, candidates / name)
                rule = source / "rule.yml"
                taken.append(
                    _Taken(
                        name=name,
                        proposer=proposer,
                        number=number,
                        rule=rule.read_text("utf-8", errors="replace")
                        if rule.is_file()
                        else None,
                    )
                )
        return taken

    # -- save ---------------------------------------------------------------

    def save(
        self,
        downloads: Mapping[str, _Download],
        taken: list[_Taken],
        outcome: RoundOutcome,
    ) -> None:
        history = self.work / "history.jsonl"
        lines = [
            json.dumps(
                {
                    "increment": self.number,
                    "proposer": item.proposer,
                    "candidate": item.number,
                    "rule": item.rule,
                    "verdict": item.verdict or outcome.verdicts[item.name],
                },
                sort_keys=True,
            )
            + "\n"
            for item in taken
        ]
        old = history.read_bytes() if history.is_file() else b""
        write_bytes(history, old + "".join(lines).encode("utf-8"))
        for proposer, download in downloads.items():
            target = self.proposer_dir(proposer)
            target.mkdir(parents=True, exist_ok=True)
            # Over the limits or irregular: the saved notes or scratch space
            # stay. Deleted by the proposer: they are empty from now on.
            notes = download.report["notes"]
            if notes in {"ok", "missing"}:
                source = download.folder / sandbox.NOTES
                write_bytes(
                    target / sandbox.NOTES,
                    source.read_bytes() if notes == "ok" else b"",
                )
            else:
                self.increment.log(f"notes of {proposer} not taken: {notes}")
            work = download.report["work"]
            if work in {"ok", "missing"}:
                remove_tree(target / sandbox.WORK)
                source = download.folder / sandbox.WORK
                if work == "ok" and source.is_dir():
                    copy_plain(source, target / sandbox.WORK)
                else:
                    (target / sandbox.WORK).mkdir()
            else:
                self.increment.log(f"work/ of {proposer} not taken: {work}")
        transcripts = self.work / "transcripts" / f"increment-{self.number:04d}"
        shutil.copytree(self.attempt, transcripts)
        accepted = accepted_count(self.work / "evaluation")
        fresh = accepted - self.progress.accepted_total
        write_json(
            self.work / "progress.json",
            asdict(
                Progress(
                    increments=self.number,
                    evaluated_total=outcome.evaluated_total,
                    accepted_total=accepted,
                    increments_without_acceptance=0
                    if fresh > 0
                    else self.progress.increments_without_acceptance + 1,
                )
            ),
        )
        write_json(self.work / "run.json", dict(self.increment.run_record))
        if self.brief_change is not None:
            old, new = self.brief_change
            changes = self.work / BRIEF_CHANGES
            line = json.dumps(
                {
                    "increment": self.number,
                    "old_brief_sha256": old,
                    "new_brief_sha256": new,
                    "time": datetime.now(UTC).isoformat(timespec="seconds"),
                },
                sort_keys=True,
            )
            previous = changes.read_bytes() if changes.is_file() else b""
            write_bytes(changes, previous + (line + "\n").encode("utf-8"))

    def summary(
        self,
        runs: Mapping[str, _Run],
        taken: list[_Taken],
        outcome: RoundOutcome,
    ) -> dict[str, Any]:
        progress = read_progress(self.work)
        return {
            "increment": self.number,
            "evaluated_total": progress.evaluated_total,
            "accepted_total": progress.accepted_total,
            "increments_without_acceptance": progress.increments_without_acceptance,
            "runs": {p: run.status for p, run in runs.items()},
            "verdicts": {
                item.name: item.verdict or outcome.verdicts[item.name]
                for item in taken
            },
            "attempt": self.attempt,
        }


@dataclass(frozen=True, slots=True)
class _Run:
    status: int
    limited: bool
    leaked: bool
    web: bool
    stopped: bool


@dataclass(frozen=True, slots=True)
class _Taken:
    name: str
    proposer: str
    number: int
    rule: str | None
    verdict: str | None = None


@dataclass(frozen=True, slots=True)
class _Download:
    folder: Path
    report: dict[str, Any]


def fetch(backend: Backend, name: str, target: Path, take: int) -> _Download:
    """Pack, download and check what a run left in sandbox `name`.

    Only one file comes down: the tar `remote.PACK` writes of the first
    `take` numbered candidates, the notes and the scratch space within
    `LIMITS`. Every member is checked again before it is written below
    `target` (`remote.extract`); the packed file is then deleted.
    """
    report = json.loads(
        _run_program(
            backend,
            name,
            program(
                "pack",
                sandbox.WORKDIR,
                sandbox.PACKED,
                str(take),
                limits_json(LIMITS),
            ),
        )
    )
    target.mkdir(parents=True)
    packed = target.with_suffix(".tar")
    if not backend.download(name, sandbox.PACKED, packed):
        raise SandboxError(f"sandbox {name} has no {sandbox.PACKED}")
    _run_program(
        backend, name, program("remove", sandbox.WORKDIR, sandbox.PACKED)
    )
    extract(packed, target, LIMITS, take)
    return _Download(folder=target, report=report)


def sync_sandbox(
    backend: Backend,
    name: str,
    staged: Path,
    prepare: Sequence[str] = PREPARE,
) -> None:
    """Replace the sandbox's working directory and /tmp with a staged upload.

    Stops every process a proposer left, wipes both, uploads, places the
    upload, and checks that both hold
    exactly what was uploaded (plus the empty outbox) before preflight
    builds its stores. Every step runs isolated programs from the host
    (`remote.py`); raises `SandboxError` when any step fails.
    """
    _run_program(backend, name, program("stop"))
    _run_program(backend, name, program("wipe", sandbox.WORKDIR, TMP))
    backend.upload(name, staged)
    _run_program(
        backend,
        name,
        program(
            "place",
            sandbox.WORKDIR,
            sandbox.INCOMING,
            sandbox.OUTBOX,
            ",".join(sandbox.READ_ONLY),
        ),
    )
    found = _run_program(backend, name, program("list", sandbox.WORKDIR, TMP))
    if differ := listing_differences(
        expected_listing(staged), parse_listing(found)
    ):
        raise SandboxError(
            f"after the sync, sandbox {name} does not hold exactly the "
            f"upload; first differences: {', '.join(differ)}"
        )
    _run_program(backend, name, prepare)


def _run_program(backend: Backend, name: str, argv: Sequence[str]) -> str:
    lines: list[str] = []
    status = backend.run(name, argv, on_line=lines.append)
    if status != 0:
        what = program_name(argv) or argv[0]
        raise SandboxError(f"{what} in sandbox {name} exited with {status}")
    return "".join(lines)


def proposer_argv(brief: str, model: str, effort: str) -> tuple[str, ...]:
    """The headless Claude run of one proposer; the token comes on stdin."""
    return (
        "sh",
        "-c",
        PROPOSER_SCRIPT,
        "proposer",
        brief,
        model,
        effort,
        ",".join(PROPOSER_TOOLS),
        ",".join(DENIED_TOOLS),
        NO_MCP,
    )


def uses_web(line: str) -> bool:
    """Whether a transcript line shows a web search or fetch, or an MCP tool."""
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        return False
    pending = [message]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            kind = item.get("type")
            name = str(item.get("name", ""))
            if kind in _WEB_BLOCKS or (
                kind == "tool_use"
                and (name in DENIED_TOOLS or name.startswith("mcp__"))
            ):
                return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def is_limit_error(line: str) -> bool:
    """Whether a transcript line reports a subscription or rate limit.

    Checked are the run's final `result` message when it is an error, and
    any line that is not JSON (Claude's own error output).
    """
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        return bool(_LIMIT.search(line))
    if not isinstance(message, dict) or message.get("type") != "result":
        return False
    failed = message.get("is_error") or str(
        message.get("subtype", "")
    ).startswith("error")
    text = f"{message.get('result', '')} {message.get('subtype', '')}"
    return bool(failed and _LIMIT.search(text))


def copy_plain(source: Path, target: Path) -> None:
    """Copy folders and regular files with default modes; nothing else."""
    target.mkdir(parents=True)
    for directory, folders, files in os.walk(source):
        here = Path(directory)
        relative = here.relative_to(source)
        for name in folders:
            if not (here / name).is_symlink():
                (target / relative / name).mkdir()
        for name in files:
            path = here / name
            if path.is_file() and not path.is_symlink():
                shutil.copyfile(path, target / relative / name)


def remove_tree(path: Path) -> None:
    """Delete a tree whatever modes it holds; a missing tree is fine."""
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or not path.is_dir():
        path.unlink()
        return
    for directory, _, _ in os.walk(path):
        Path(directory).chmod(0o700)
    shutil.rmtree(path)


def read_progress(generation: Path | None) -> Progress:
    """The progress of a generation; zero for none."""
    if generation is None or not (generation / "progress.json").is_file():
        return Progress()
    data = json.loads((generation / "progress.json").read_text("utf-8"))
    return Progress(**data)


def accepted_count(evaluation: Path) -> int:
    """Accepted auto rules in an evaluation state."""
    rules = evaluation / "rules"
    if not rules.is_dir():
        return 0
    return sum(
        1
        for item in rules.iterdir()
        if item.is_dir() and not item.name.startswith(".")
    )


def _check_run_record(
    current: Path | None,
    record: Mapping[str, str],
    *,
    accept_new_brief: bool = False,
) -> tuple[str | None, str | None] | None:
    """Refuse a state run otherwise; return an accepted brief change.

    With `accept_new_brief`, a record that differs only in the brief's
    digest is accepted: the old and new digests are returned. Any other
    difference is refused whatever the option.
    """
    if current is None or not (current / "run.json").is_file():
        return None
    saved = {
        LEVEL_KEY: "file",
        **json.loads((current / "run.json").read_text("utf-8")),
    }
    record = {LEVEL_KEY: "file", **record}
    if saved[LEVEL_KEY] != record[LEVEL_KEY]:
        raise RunRecordError(
            f"this state was started at locality level {saved[LEVEL_KEY]!r} "
            f"and --settings give level {record[LEVEL_KEY]!r}; pass the "
            "settings the state was started with, or another --state"
        )
    differ = sorted(
        key for key in {*saved, *record} if saved.get(key) != record.get(key)
    )
    if not differ:
        return None
    if differ == [BRIEF_KEY]:
        if accept_new_brief:
            return saved.get(BRIEF_KEY), record.get(BRIEF_KEY)
        raise RunRecordError(
            f"the run record differs in {BRIEF_KEY}: this state was run with "
            "another brief; restore it, start a new state, or pass "
            "--accept-new-brief to continue this state with the new brief"
        )
    raise RunRecordError(
        f"the run record differs in {', '.join(differ)}: this state was "
        "run with another image, version, model, effort or settings; "
        "restore them or start a new state"
        + (
            " (--accept-new-brief accepts a changed brief only)"
            if BRIEF_KEY in differ
            else ""
        )
    )


def files_digest(*paths: Path) -> str:
    """SHA-256 over the bytes of `paths`, in order."""
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


class SavedState:
    """The generations of a state directory and its `current` link."""

    def __init__(self, root: Path) -> None:
        """Address the state at `root`; nothing is created yet."""
        self.root = root.absolute()
        self.generations = self.root / "generations"
        self.link = self.root / "current"

    def current(self) -> Path | None:
        """The saved generation, or `None` before the first increment."""
        return self.link.resolve() if self.link.is_symlink() else None

    def begin(self) -> Path:
        """A working copy of the saved generation (or an empty one)."""
        self.generations.mkdir(parents=True, exist_ok=True)
        work = self.generations / f".next-{uuid.uuid4().hex}"
        current = self.current()
        if current is None:
            work.mkdir()
            return work

        def copy(source: str, target: str) -> None:
            # Transcripts are written once and never changed: share them.
            if Path(source).relative_to(current).parts[0] == "transcripts":
                os.link(source, target)
            else:
                shutil.copy2(source, target)

        shutil.copytree(current, work, symlinks=True, copy_function=copy)
        return work

    def commit(self, work: Path, number: int) -> Path:
        """Make `work` the saved generation: flushed, then one atomic switch.

        A manifest of every file's digest is written into the generation,
        every file and folder of it is flushed to disk, and only then is it
        renamed and the `current` link replaced. The previous generation is
        kept until the next increment has validated this one.
        """
        # The lock `final` and later increments take: created now, so that
        # taking it never changes a saved generation.
        (work / "evaluation").mkdir(exist_ok=True)
        (work / "evaluation" / ".state.lock").touch()
        write_json(work / MANIFEST, _manifest(work))
        _fsync_tree(work)
        final = self.generations / f"{number:04d}"
        remove_tree(final)
        work.rename(final)
        _fsync_directory(self.generations)
        temporary = self.root / f".current-{uuid.uuid4().hex}"
        temporary.symlink_to(Path("generations") / final.name)
        temporary.replace(self.link)
        _fsync_directory(self.root)
        self._prune(keep={final, self._previous(final)})
        return final

    def recover(self) -> None:
        """Validate the saved generation, then delete every other one.

        Leftovers of an interrupted increment are deleted first. If the
        saved generation does not match its manifest (a crash lost part of
        it), nothing else is deleted and `CorruptStateError` names the
        previous generation, which is still there.
        """
        current = self.current()
        self._prune(keep={current, self._previous(current)})
        for item in self.root.glob(".current-*"):
            item.unlink(missing_ok=True)
        if current is None:
            return
        if problems := validate_generation(current):
            previous = self._previous(current)
            raise CorruptStateError(
                f"the saved generation {current} does not match its "
                f"manifest ({', '.join(problems[:5])}); the previous one is "
                f"{previous}. Point {self.link} at it to continue from there."
            )
        self._prune(keep={current})

    def _previous(self, generation: Path | None) -> Path | None:
        """The newest generation older than `generation`, if any."""
        if generation is None or not self.generations.is_dir():
            return None
        older = sorted(
            item
            for item in self.generations.iterdir()
            if not item.name.startswith(".") and item.name < generation.name
        )
        return older[-1] if older else None

    def _prune(self, keep: set[Path | None]) -> None:
        """Delete generations not in `keep`; never one with a final record."""
        if not self.generations.is_dir():
            return
        kept = {path.resolve() for path in keep if path is not None}
        for item in self.generations.iterdir():
            if item.resolve() not in kept and not _holds_final(item):
                remove_tree(item)

    @contextmanager
    def evaluation_locked(self) -> Iterator[None]:
        """Hold the saved evaluation state's lock, the one `final` takes.

        So `final --state <state>/current/evaluation` and an increment
        exclude each other; an increment also refuses a state whose ledger
        already holds a final record.
        """
        current = self.current()
        if current is None:
            yield
            return
        evaluation = ExperimentState(current / "evaluation")
        evaluation.ledger.refuse_after_final("increment")
        with evaluation.exclusive("increment"):
            evaluation.ledger.refuse_after_final("increment")
            yield

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """One increment per state at a time; a second one fails at once."""
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(
                    f"another increment is using {self.root}"
                ) from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


MANIFEST = "manifest.json"


class CorruptStateError(RuntimeError):
    """The saved generation does not match its manifest."""


def _manifest(generation: Path) -> dict[str, str]:
    """SHA-256 of every file of a generation, by relative path (locks aside)."""
    return {
        path.relative_to(generation).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(generation.rglob("*"))
        if path.is_file()
        and path.name != MANIFEST
        and not path.name.endswith(".lock")
    }


def _holds_final(generation: Path) -> bool:
    """Whether a generation's ledger records a final evaluation."""
    ledger = Ledger(generation / "evaluation" / "ledger.jsonl")
    try:
        return ledger.final_started()
    except (OSError, ValueError):
        return True


def validate_generation(generation: Path) -> list[str]:
    """What differs between a generation and its manifest (empty: valid)."""
    manifest = generation / MANIFEST
    if not manifest.is_file():
        return [f"no {MANIFEST}"]
    try:
        expected = json.loads(manifest.read_text("utf-8"))
    except (OSError, ValueError):
        return [f"unreadable {MANIFEST}"]
    found = _manifest(generation)
    return sorted(
        path
        for path in {*expected, *found}
        if expected.get(path) != found.get(path)
    )


def _fsync_tree(root: Path) -> None:
    """Flush every file and folder below `root`, folders after their content."""
    for directory, _, files in os.walk(root, topdown=False):
        for name in files:
            descriptor = os.open(Path(directory) / name, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        _fsync_directory(Path(directory))


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
