"""The increment: what it saves, uploads, refuses and leaves behind."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
from collections.abc import Callable
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from proposer_support import TOKEN
from proposer_support import World
from proposer_support import make_world
from proposer_support import tree_digest
from proposer_support import write_candidate
from proposer_support import writes
from typer.testing import CliRunner
from typer.testing import Result

from autoresearch.proposers.cli import app
from autoresearch.proposers.cli import delete_sandboxes
from autoresearch.proposers.cli import run_increments
from autoresearch.proposers.cli import run_record
from autoresearch.proposers.increment import BRIEFS
from autoresearch.proposers.increment import BRIEF_CHANGES
from autoresearch.proposers.increment import EXIT_CAP
from autoresearch.proposers.increment import EXIT_LIMIT
from autoresearch.proposers.increment import EXIT_RUNS_FAILED
from autoresearch.proposers.increment import LEVEL_KEY
from autoresearch.proposers.increment import CapReachedError
from autoresearch.proposers.increment import CorruptStateError
from autoresearch.proposers.increment import Increment
from autoresearch.proposers.increment import LimitReachedError
from autoresearch.proposers.increment import RunRecordError
from autoresearch.proposers.increment import SavedState
from autoresearch.proposers.increment import WebAccessError
from autoresearch.proposers.increment import prepare_command
from autoresearch.proposers.increment import proposer_argv
from autoresearch.proposers.increment import run_increment
from autoresearch.proposers.increment import uses_web
from autoresearch.proposers.increment import validate_generation
from autoresearch.proposers.layout import LIMITS
from autoresearch.proposers.layout import OUTBOX
from autoresearch.proposers.layout import SYNCED
from autoresearch.proposers.remote import UnsafeDownloadError
from autoresearch.proposers.remote import extract
from autoresearch.proposers.sandbox import OpenShell
from autoresearch.proposers.sandbox import SandboxError
from autoresearch.proposers.sandbox import host_environment
from autoresearch.proposers.settings import load_proposer_settings
from autoresearch.proposers.tokenguard import TokenGuard
from autoresearch.proposers.tokenguard import TokenLeakError
from autoresearch.proposers.uploads import UploadRefusedError
from autoresearch.scorer.ledger import FinalLockError
from autoresearch.scorer.ledger import Ledger
from autoresearch.scorer.settings import DEFAULT_CONFIG
from autoresearch.scorer.settings import PRESETS
from autoresearch.scorer.settings import load_settings
from autoresearch.scorer.splits import DEFAULT_SPLIT_FILE
from autoresearch.scorer.state import ExperimentState
from autoresearch.scorer.state import StateBusyError


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    """A generated world with fake sandboxes and a fake evaluation."""
    made = make_world(tmp_path)
    yield made
    for name in list(made.sandboxes.sandboxes):
        made.sandboxes.delete(name)


def _saved(world: World) -> Path:
    current = SavedState(world.root / "state").current()
    assert current is not None
    return current


def _history(world: World) -> list[dict[str, object]]:
    text = (_saved(world) / "history.jsonl").read_text("utf-8")
    return [json.loads(line) for line in text.splitlines()]


def test_one_increment_saves_verdicts_accepted_rules_notes_and_transcripts(
    world: World,
) -> None:
    """One increment saves verdicts, accepted rules, notes and transcripts."""
    world.evaluator.verdicts = {"auto-good": "accepted"}
    world.sandboxes.proposers = {
        "p1": writes("auto-good", "auto-meh", notes="p1 learned"),
        "p2": writes("auto-other", notes="p2 learned"),
        "p3": writes(notes="p3 learned"),
    }

    result = run_increment(world.increment())

    saved = _saved(world)
    assert result["increment"] == 1
    assert result["verdicts"] == {
        "p1-1": "accepted",
        "p1-2": "trend",
        "p2-1": "trend",
    }
    assert (result["evaluated_total"], result["accepted_total"]) == (3, 1)
    assert result["increments_without_acceptance"] == 0
    assert [
        (r["proposer"], r["candidate"], r["verdict"]) for r in _history(world)
    ] == [
        ("p1", 1, "accepted"),
        ("p1", 2, "trend"),
        ("p2", 1, "trend"),
    ]
    assert all("auto-" in str(r["rule"]) for r in _history(world))
    assert (saved / "evaluation" / "rules" / "auto-good" / "rule.yml").is_file()
    for proposer in ("p1", "p2", "p3"):
        notes = saved / "proposers" / proposer / "notes.md"
        assert notes.read_text("utf-8") == f"{proposer} learned"
        transcript = (
            saved / "transcripts" / "increment-0001" / f"{proposer}.jsonl"
        )
        assert '"type":"result"' in transcript.read_text("utf-8")


def test_accepted_rules_and_verdicts_reach_every_sandbox_but_notes_stay_private(
    world: World,
) -> None:
    """Accepted rules and verdicts reach every sandbox, but notes stay private."""
    world.evaluator.verdicts = {"auto-good": "accepted"}
    world.sandboxes.proposers = {"p1": writes("auto-good", notes="secret p1")}
    run_increment(world.increment())
    world.sandboxes.proposers = {}

    run_increment(world.increment())

    for proposer in ("p1", "p2", "p3"):
        sandbox = world.sandbox(proposer)
        assert (sandbox / "accepted" / "auto-good" / "rule.yml").is_file()
        assert "auto-good" in (sandbox / "verdicts.jsonl").read_text("utf-8")
    assert (world.sandbox("p1") / "notes.md").read_text("utf-8") == "secret p1"
    assert (world.sandbox("p2") / "notes.md").read_text("utf-8") == ""


def test_the_second_increment_counts_increments_without_acceptance(
    world: World,
) -> None:
    """The second increment counts increments without acceptance."""
    world.sandboxes.proposers = {"p1": writes("auto-a")}
    first = run_increment(world.increment())
    world.sandboxes.proposers = {"p1": writes("auto-b")}

    second = run_increment(world.increment())

    assert first["increments_without_acceptance"] == 1
    assert second["increment"] == 2
    assert second["increments_without_acceptance"] == 2
    assert second["evaluated_total"] == 2
    assert len(_history(world)) == 2


@pytest.mark.parametrize("step", ["upload", "run", "download", "evaluation"])
def test_a_failure_at_any_step_leaves_the_saved_state_unchanged(
    world: World, step: str
) -> None:
    """A failure at any step leaves the saved state unchanged."""
    world.sandboxes.proposers = {"p1": writes("auto-a", notes="first")}
    run_increment(world.increment())
    before = tree_digest(world.root / "state" / "current")
    world.sandboxes.proposers = {"p1": writes("auto-b", notes="second")}
    error = SandboxError(f"{step} failed")
    if step == "evaluation":
        world.evaluator.failure = error
    else:
        world.sandboxes.failures[step] = error

    with pytest.raises(SandboxError):
        run_increment(world.increment())

    assert tree_digest(world.root / "state" / "current") == before
    world.sandboxes.failures.clear()
    world.evaluator.failure = None
    after = run_increment(world.increment())
    assert after["increment"] == 2
    assert [r["increment"] for r in _history(world)] == [1, 2]


def test_an_interruption_leaves_the_saved_state_unchanged(world: World) -> None:
    """An interruption leaves the saved state unchanged."""
    run_increment(world.increment())
    before = tree_digest(world.root / "state" / "current")
    world.evaluator.failure = KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        run_increment(world.increment())

    assert tree_digest(world.root / "state" / "current") == before
    assert [
        p.name for p in (world.root / "state" / "generations").iterdir()
    ] == ["0001"]


def test_a_subscription_limit_aborts_the_increment(world: World) -> None:
    """A subscription limit aborts the increment."""
    run_increment(world.increment())
    before = tree_digest(world.root / "state" / "current")

    def limited(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        write_candidate(workdir / "outbox" / "1", "auto-late")
        emit(
            '{"type":"result","subtype":"success","is_error":true,'
            '"result":"Claude AI usage limit reached|1764600000"}\n'
        )
        return 1

    world.sandboxes.proposers = {"p2": limited}

    with pytest.raises(LimitReachedError, match="p2"):
        run_increment(world.increment())

    assert tree_digest(world.root / "state" / "current") == before
    assert world.evaluator.calls == 1


def test_a_failed_run_still_contributes_its_candidates(world: World) -> None:
    """A failed run still contributes its candidates."""

    def crashes(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        write_candidate(workdir / "outbox" / "1", "auto-left")
        emit("Error: the run timed out\n")
        return 124

    world.sandboxes.proposers = {"p1": crashes}

    result = run_increment(world.increment())

    assert result["runs"]["p1"] == 124
    assert result["verdicts"] == {"p1-1": "trend"}


def test_at_most_five_candidates_are_taken_in_numbered_order(
    world: World,
) -> None:
    """At most five candidates are taken, in numbered order."""

    def many(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        for number in (12, 3, 1, 7, 2, 5):
            write_candidate(workdir / "outbox" / str(number), f"auto-n{number}")
        write_candidate(workdir / "outbox" / "draft", "auto-draft")
        return 0

    world.sandboxes.proposers = {"p1": many}

    result = run_increment(world.increment())

    assert list(result["verdicts"]) == ["p1-1", "p1-2", "p1-3", "p1-5", "p1-7"]
    assert [r["candidate"] for r in _history(world)] == [1, 2, 3, 5, 7]


def test_proposers_that_write_nothing_do_not_fail_the_increment(
    world: World,
) -> None:
    """Proposers that write nothing do not fail the increment."""
    result = run_increment(world.increment())

    assert result["verdicts"] == {}
    assert _history(world) == []
    assert result["increments_without_acceptance"] == 1


def test_no_increment_starts_once_the_cap_is_reached(world: World) -> None:
    """No increment starts once the cap is reached."""
    world.sandboxes.proposers = {"p1": writes("auto-a", "auto-b")}
    run_increment(world.increment(cap=2))
    before = tree_digest(world.root / "state" / "current")

    with pytest.raises(CapReachedError):
        run_increment(world.increment(cap=2))

    assert tree_digest(world.root / "state" / "current") == before


def test_an_upload_with_held_out_content_is_refused_before_any_upload(
    world: World,
) -> None:
    """An upload with held-out content is refused before any upload."""
    leaked = world.sources.train[-1].source / "app.py"
    digest = __import__("hashlib").sha256(leaked.read_bytes()).hexdigest()

    with pytest.raises(UploadRefusedError, match="held-out"):
        run_increment(world.increment(forbidden=frozenset({digest})))

    assert world.sandboxes.uploaded == []
    assert SavedState(world.root / "state").current() is None


def test_uploads_hold_only_allowed_sources_without_vendored_code(
    world: World,
) -> None:
    """Uploads hold only allowed sources, without vendored code."""
    run_increment(world.increment())

    sandbox = world.sandbox("p1")
    files = sorted(
        p.relative_to(sandbox).as_posix()
        for p in sandbox.rglob("*")
        if p.is_file()
    )
    assert [f for f in files if f.startswith("train/")] == [
        f"train/mvvault/{model}/checkpoint_{step}/app.py"
        for model in ("ds", "glm")
        for step in (1, 2)
    ]
    assert [f for f in files if f.startswith("clean/")] == [
        "clean/nox/nox/__init__.py"
    ]
    top = {f.split("/")[0] for f in files}
    assert top <= {
        "train",
        "clean",
        "native_rules",
        "docs",
        "accepted",
        "verdicts.jsonl",
        "notes.md",
        "work",
    }


def test_a_sync_restores_read_only_paths_and_keeps_notes_and_scratch(
    world: World,
) -> None:
    """A sync restores read-only paths and keeps notes and scratch space."""

    def vandal(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        for path in (workdir / "train").rglob("app.py"):
            path.chmod(0o644)
            path.write_text("tampered\n")
        (workdir / "verdicts.jsonl").chmod(0o644)
        (workdir / "verdicts.jsonl").write_text("forged\n")
        (workdir / "notes.md").write_text("keep me")
        (workdir / "work" / "scratch.py").write_text("draft = 1\n")
        write_candidate(workdir / "outbox" / "1", "auto-a")
        return 0

    world.sandboxes.proposers = {"p1": vandal}
    run_increment(world.increment())
    world.sandboxes.proposers = {}

    run_increment(world.increment())

    sandbox = world.sandbox("p1")
    assert all(
        "tampered" not in p.read_text()
        for p in (sandbox / "train").rglob("app.py")
    )
    assert "forged" not in (sandbox / "verdicts.jsonl").read_text("utf-8")
    assert (sandbox / "notes.md").read_text("utf-8") == "keep me"
    assert (sandbox / "work" / "scratch.py").read_text() == "draft = 1\n"
    assert list((sandbox / "outbox").iterdir()) == []


def _encodings(token: str) -> dict[str, bytes]:
    """The token as a proposer might smuggle it out."""
    raw = token.encode()
    wrapped = base64.b64encode(b"x" + raw).decode()
    return {
        "literal": raw,
        "reversed": raw[::-1],
        "hex": raw.hex().encode(),
        "HEX": raw.hex().upper().encode(),
        "base64": base64.b64encode(raw),
        "base64 shifted": base64.b64encode(b"ab" + raw),
        "base64url": base64.urlsafe_b64encode(b"?" + raw),
        "base64 wrapped": "\n".join(
            wrapped[k : k + 20] for k in range(0, len(wrapped), 20)
        ).encode(),
        "base32": base64.b32encode(b"abc" + raw),
        "base32 lower": base64.b32encode(raw).lower(),
        "spaced": b" ".join(raw[k : k + 7] for k in range(0, len(raw), 7)),
    }


@pytest.mark.parametrize("encoding", list(_encodings(TOKEN)))
@pytest.mark.parametrize("where", ["notes", "work", "outbox", "transcript"])
def test_the_token_in_any_encoding_discards_the_increment(
    world: World, encoding: str, where: str
) -> None:
    """The token in any encoding discards the increment."""
    run_increment(world.increment())
    before = tree_digest(world.root / "state" / "current")
    data = _encodings(TOKEN)[encoding]

    def leaky(workdir: Path, token: str, emit: Callable[[str], None]) -> int:
        assert token == TOKEN
        write_candidate(workdir / "outbox" / "1", "auto-a")
        targets = {
            "notes": workdir / "notes.md",
            "work": workdir / "work" / "deep" / "x.bin",
            "outbox": workdir / "outbox" / "1" / "positive" / "p0.py",
        }
        if where == "transcript":
            emit(json.dumps({"type": "user", "content": data.decode()}) + "\n")
        else:
            targets[where].parent.mkdir(parents=True, exist_ok=True)
            targets[where].write_bytes(b"prefix " + data + b" suffix")
        return 0

    world.sandboxes.proposers = {"p1": leaky}

    with pytest.raises(TokenLeakError):
        run_increment(world.increment())

    assert tree_digest(world.root / "state" / "current") == before
    assert not list((world.root / "state" / "attempts").rglob("*.jsonl"))
    assert world.evaluator.calls == 1


def test_text_without_the_token_is_not_taken_for_it() -> None:
    """Text without the token is not taken for it."""
    guard = TokenGuard(TOKEN)
    other = TOKEN.replace("FAKE", "REAL")

    assert not guard.found(other.encode() + base64.b64encode(other.encode()))
    assert not guard.found(TOKEN[: len(TOKEN) // 2].encode())


def test_host_processes_never_see_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Host processes never see the token."""
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    seen: list[dict[str, str]] = []

    def record(
        command: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        env = kwargs["env"]
        assert isinstance(env, dict)
        seen.append({str(k): str(v) for k, v in env.items()})
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr("autoresearch.proposers.sandbox.subprocess.run", record)
    OpenShell("image", Path("policy.yaml")).exists("x")

    assert seen
    assert all("CLAUDE_CODE_OAUTH_TOKEN" not in env for env in seen)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in host_environment()


def test_the_command_takes_the_token_out_of_its_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command takes the token out of its environment."""
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    monkeypatch.setattr(
        "autoresearch.proposers.cli.configure_logging", lambda _: None
    )
    during: list[bool] = []

    def factory(*_: object) -> None:
        during.append("CLAUDE_CODE_OAUTH_TOKEN" in os.environ)
        raise ValueError(f"cannot start with {TOKEN}")

    monkeypatch.setattr(
        "autoresearch.proposers.cli._increment_factory", factory
    )

    result = CliRunner().invoke(app, ["increment"])

    assert during == [False]
    assert result.exit_code == 2
    assert TOKEN not in result.output


def test_a_missing_sandbox_is_recreated_from_the_saved_state(
    world: World,
) -> None:
    """A missing sandbox is recreated from the saved state."""
    world.evaluator.verdicts = {"auto-a": "accepted"}
    world.sandboxes.proposers = {"p2": writes("auto-a", notes="p2 notes")}
    run_increment(world.increment())
    world.sandboxes.delete(world.name("p2"))
    world.sandboxes.proposers = {}

    run_increment(world.increment())

    assert world.sandboxes.created.count(world.name("p2")) == 2
    sandbox = world.sandbox("p2")
    assert (sandbox / "notes.md").read_text("utf-8") == "p2 notes"
    assert (sandbox / "accepted" / "auto-a" / "rule.yml").is_file()


def test_a_changed_run_record_is_refused(world: World) -> None:
    """A changed run record is refused."""
    run_increment(world.increment())

    with pytest.raises(RunRecordError, match="image_id"):
        run_increment(
            world.increment(
                run_record={"image_id": "sha256:other", "model": "m"}
            )
        )


type _Records = tuple[dict[str, str], dict[str, str]]


@pytest.fixture(params=["file", "function"])
def records(request: pytest.FixtureRequest) -> _Records:
    """Run records before and after a brief change, at levels file and function."""
    level = {} if request.param == "file" else {LEVEL_KEY: request.param}
    old = {"image_id": "sha256:fake", "model": "m", **level}
    old["brief_sha256"] = "old"
    return old, {**old, "brief_sha256": "new"}


def _brief_changes(world: World) -> list[dict[str, object]]:
    path = _saved(world) / BRIEF_CHANGES
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def _recorded_brief(world: World) -> object:
    return json.loads((_saved(world) / "run.json").read_text("utf-8"))[
        "brief_sha256"
    ]


def test_a_changed_brief_is_refused_with_a_message_naming_the_option(
    world: World,
    records: _Records,
) -> None:
    """A changed brief is refused without the option; the message names it."""
    run_increment(world.increment(run_record=records[0]))
    before = tree_digest(world.root / "state" / "current")

    with pytest.raises(RunRecordError, match="--accept-new-brief"):
        run_increment(world.increment(run_record=records[1]))

    assert tree_digest(world.root / "state" / "current") == before


def test_with_the_option_a_changed_brief_continues_the_state_and_is_recorded(
    world: World,
    records: _Records,
) -> None:
    """With the option, a changed brief continues the state and is recorded."""
    world.evaluator.verdicts = {"auto-a": "accepted"}
    world.sandboxes.proposers = {"p1": writes("auto-a", notes="p1 notes")}
    run_increment(world.increment(run_record=records[0]))
    world.sandboxes.proposers = {"p1": writes("auto-b")}

    result = run_increment(
        world.increment(run_record=records[1], accept_new_brief=True)
    )

    saved = _saved(world)
    assert result["increment"] == 2
    assert [r["increment"] for r in _history(world)] == [1, 2]
    assert (saved / "evaluation" / "rules" / "auto-a" / "rule.yml").is_file()
    assert (saved / "proposers" / "p1" / "notes.md").read_text() == "p1 notes"
    assert _recorded_brief(world) == "new"
    [change] = _brief_changes(world)
    assert {k: v for k, v in change.items() if k != "time"} == {
        "increment": 2,
        "old_brief_sha256": "old",
        "new_brief_sha256": "new",
    }
    assert str(change["time"]).endswith("+00:00")
    manifest = json.loads((saved / "manifest.json").read_text("utf-8"))
    assert BRIEF_CHANGES in manifest
    assert validate_generation(saved) == []

    # Later increments keep the record, as history; the new brief is the
    # recorded one, so they need no option.
    run_increment(world.increment(run_record=records[1]))

    assert _brief_changes(world) == [change]
    assert validate_generation(_saved(world)) == []


@pytest.mark.parametrize("brief", ["old", "new"])
@pytest.mark.parametrize(
    "other", [{"model": "other"}, {"image_id": "sha256:other"}, {"split": "x"}]
)
def test_with_the_option_any_other_difference_is_still_refused(
    world: World, records: _Records, brief: str, other: dict[str, str]
) -> None:
    """With the option, any difference besides the brief is still refused."""
    run_increment(world.increment(run_record=records[0]))
    before = tree_digest(world.root / "state" / "current")
    record = {**records[0], "brief_sha256": brief, **other}

    with pytest.raises(RunRecordError, match=next(iter(other))):
        run_increment(
            world.increment(run_record=record, accept_new_brief=True)
        )

    assert tree_digest(world.root / "state" / "current") == before


def test_a_state_whose_brief_never_changed_is_written_as_without_the_option(
    world: World,
    records: _Records,
) -> None:
    """A state whose brief never changed gets no new file and no new key."""
    for state, accept in (("plain", False), ("option", True)):
        for rule in ("auto-a", "auto-b"):
            world.sandboxes.proposers = {"p1": writes(rule, notes=rule)}
            run_increment(
                world.increment(
                    state=world.root / state,
                    run_record=records[0],
                    accept_new_brief=accept,
                )
            )
    plain = SavedState(world.root / "plain").current()
    option = SavedState(world.root / "option").current()
    assert plain is not None
    assert option is not None

    assert tree_digest(option) == tree_digest(plain)
    assert sorted(p.name for p in plain.iterdir()) == [
        "evaluation",
        "history.jsonl",
        "manifest.json",
        "progress.json",
        "proposers",
        "run.json",
        "transcripts",
    ]
    assert json.loads((plain / "run.json").read_text("utf-8")) == records[0]
    assert sorted(json.loads((plain / "progress.json").read_text("utf-8"))) == [
        "accepted_total",
        "evaluated_total",
        "increments",
        "increments_without_acceptance",
    ]


def _leaks_the_token(world: World, options: dict[str, object]) -> None:  # noqa: ARG001
    def leaky(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        (workdir / "notes.md").write_text(token)
        return 0

    world.sandboxes.proposers = {"p1": leaky}


def _hits_the_limit(world: World, options: dict[str, object]) -> None:  # noqa: ARG001
    def limited(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        emit("Claude AI usage limit reached|1764600000\n")
        return 1

    world.sandboxes.proposers = {"p1": limited}


def _fails_every_run(world: World, options: dict[str, object]) -> None:  # noqa: ARG001
    def broken(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        return 1

    world.sandboxes.proposers = dict.fromkeys(("p1", "p2", "p3"), broken)


def _is_interrupted(world: World, options: dict[str, object]) -> None:  # noqa: ARG001
    world.evaluator.failure = KeyboardInterrupt()


def _fails_evaluation(world: World, options: dict[str, object]) -> None:  # noqa: ARG001
    world.evaluator.failure = SandboxError("evaluation failed")


def _reaches_the_cap(world: World, options: dict[str, object]) -> None:  # noqa: ARG001
    options["cap"] = 1


@pytest.mark.parametrize(
    ("spoil", "expected"),
    [
        (_reaches_the_cap, 3),
        (_leaks_the_token, 4),
        (_fails_every_run, 5),
        (_hits_the_limit, 75),
        (_is_interrupted, 130),
        (_fails_evaluation, 2),
    ],
)
def test_a_failed_increment_with_the_option_keeps_the_old_brief(
    world: World,
    records: _Records,
    capsys: pytest.CaptureFixture[str],
    spoil: Callable[[World, dict[str, object]], None],
    expected: int,
) -> None:
    """A failed increment with the option keeps the old brief; it can be repeated."""
    world.sandboxes.proposers = {"p1": writes("auto-a")}
    run_increment(world.increment(run_record=records[0]))
    before = tree_digest(world.root / "state" / "current")
    options: dict[str, object] = {}
    spoil(world, options)

    def make() -> Increment:
        return world.increment(run_record=records[1], cap=options.get("cap"))

    status = run_increments(make, 1, TOKEN, accept_new_brief=True)

    assert status == expected
    assert "the saved state is unchanged" in capsys.readouterr().err
    assert tree_digest(world.root / "state" / "current") == before
    assert _recorded_brief(world) == "old"
    assert _brief_changes(world) == []
    world.sandboxes.proposers = {}
    world.evaluator.failure = None
    options.clear()

    assert run_increments(make, 1, TOKEN, accept_new_brief=True) == 0
    assert _recorded_brief(world) == "new"
    assert [c["increment"] for c in _brief_changes(world)] == [2]


def test_the_command_accepts_a_new_brief_for_the_first_of_count_increments(
    world: World, records: _Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--accept-new-brief --count N` changes the brief once; the rest follow it."""
    run_increment(world.increment(run_record=records[0]))
    monkeypatch.setattr(
        "autoresearch.proposers.cli.configure_logging", lambda _: None
    )
    monkeypatch.setattr(
        "autoresearch.proposers.cli._increment_factory",
        lambda *_: lambda: world.increment(run_record=records[1]),
    )

    def invoke(*options: str) -> Result:
        # The command takes the token out of the environment each time.
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
        return CliRunner().invoke(app, ["increment", *options])

    refused = invoke()
    assert refused.exit_code == 2
    assert "--accept-new-brief" in refused.output
    result = invoke("--accept-new-brief", "--count", "3")

    assert result.exit_code == 0, result.output
    summaries = [json.loads(line) for line in result.stdout.splitlines()]
    assert [summary["increment"] for summary in summaries] == [2, 3, 4]
    assert _recorded_brief(world) == "new"
    assert [c["increment"] for c in _brief_changes(world)] == [2]


def _record(settings: Path) -> dict[str, str]:
    """The run record of an increment with these scorer settings."""
    return run_record(
        load_proposer_settings(),
        load_settings(settings),
        DEFAULT_SPLIT_FILE,
        "sha256:fake",
    )


def test_the_run_record_holds_the_level_and_its_brief() -> None:
    """Each preset records its level and the digest of its own brief."""
    for level, settings in {"file": DEFAULT_CONFIG, **PRESETS}.items():
        record = _record(settings)

        assert record.get(LEVEL_KEY, "file") == level
        assert (
            record["brief_sha256"]
            == hashlib.sha256(BRIEFS[level].read_bytes()).hexdigest()
        )


@pytest.mark.parametrize(
    ("started", "given"),
    [("file", "function"), ("function", "line"), ("line", "file")],
)
def test_an_increment_with_another_levels_settings_is_refused(
    world: World, started: str, given: str
) -> None:
    """A state started at one level refuses the settings of another, by name."""
    presets = {"file": DEFAULT_CONFIG, **PRESETS}
    run_increment(world.increment(run_record=_record(presets[started])))

    with pytest.raises(RunRecordError) as refused:
        run_increment(world.increment(run_record=_record(presets[given])))

    assert f"level {started!r}" in str(refused.value)
    assert f"level {given!r}" in str(refused.value)
    assert world.evaluator.calls == 1


# The run record 767dc1e wrote for the unrestricted experiment, with the
# proposers.toml of that commit (image tag 1), config.toml and brief.md.
_RECORD_767DC1E = {
    "image": "autoresearch-proposer:1",
    "image_id": "sha256:fake",
    "claude_code_version": "2.1.330",
    "scb_check_commit": "4934434855a9344536940f2f1213de90d4e4b2d8",
    "model": "claude-opus-5-5",
    "effort": "high",
    "proposers_config_sha256": "e0d8afa671763ed703c8d812d1811adef88ec0e9fb945d120f81f7a021a03daf",
    "scorer_config_sha256": "5e53606d3d1fe469c4c56594a9bf46707442bcea0de83d9735351f94497a223e",
    "split_sha256": hashlib.sha256(DEFAULT_SPLIT_FILE.read_bytes()).hexdigest(),
    "brief_sha256": "3bb56d26c6250d0766a7de64da89cb4e919c2cdfd34f28925946897e00ce5ffa",
    "evaluation_ledger": "evaluation/ledger.jsonl",
}


# The brief.md of 669a234 (#41). The unrestricted state continues with it:
# a later edit of brief.md needs --accept-new-brief again, and this test and
# the README's instructions for that state change with it.
_BRIEF_669A234 = "27c747901a16aafc3fee4b7e2592fd2062c334c6790044319712d0cabfba354c"


def test_the_unrestricted_state_continues_with_the_new_brief_accepted_once(
    world: World, tmp_path: Path
) -> None:
    """With 767dc1e's proposers.toml the record is the base branch's.

    It differs from what 767dc1e recorded only in the digest of the brief
    #41 changed, so the first increment needs --accept-new-brief; then the
    state holds what the base branch's code writes and continues.
    """
    old_proposers = tmp_path / "proposers-v1.toml"
    old_proposers.write_bytes(
        subprocess.run(
            ["git", "show", "767dc1e:autoresearch/proposers.toml"],  # noqa: S607 - git from PATH
            capture_output=True,
            check=True,
            env=host_environment(),
        ).stdout
    )
    record = run_record(
        load_proposer_settings(old_proposers),
        load_settings(DEFAULT_CONFIG),
        DEFAULT_SPLIT_FILE,
        "sha256:fake",
    )
    assert record == {**_RECORD_767DC1E, "brief_sha256": _BRIEF_669A234}
    state = world.root / "state"
    run_increment(world.increment(run_record=_RECORD_767DC1E))
    with pytest.raises(RunRecordError, match="--accept-new-brief"):
        run_increment(world.increment(run_record=record))

    run_increment(world.increment(run_record=record, accept_new_brief=True))
    run_increment(world.increment(run_record=record))

    assert world.evaluator.calls == 3
    saved = json.loads((_saved(world) / "run.json").read_text("utf-8"))
    assert saved == record
    assert [
        (change["increment"], change["old_brief_sha256"])
        for change in _brief_changes(world)
    ] == [(2, _RECORD_767DC1E["brief_sha256"])]
    with pytest.raises(RunRecordError, match="'function'"):
        run_increment(
            world.increment(
                state=state, run_record=_record(PRESETS["function"])
            )
        )


def _edited(brief: Path, target: Path) -> Path:
    """A copy of `brief` with one more sentence."""
    target.write_text(brief.read_text("utf-8") + "One more.\n", "utf-8")
    return target


@pytest.mark.parametrize("level", ["file", "function"])
def test_a_new_brief_is_judged_by_the_brief_of_the_states_level(
    world: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    level: str,
) -> None:
    """Only the brief a level uses is compared, accepted and recorded."""
    presets = {"file": DEFAULT_CONFIG, **PRESETS}
    other = "function" if level == "file" else "file"
    started = _record(presets[level])
    run_increment(world.increment(run_record=started))
    # Another level's brief changes: this state's record does not.
    monkeypatch.setitem(
        BRIEFS, other, _edited(BRIEFS[other], tmp_path / "other.md")
    )
    assert _record(presets[level]) == started
    own = _edited(BRIEFS[level], tmp_path / "own.md")
    monkeypatch.setitem(BRIEFS, level, own)
    changed = _record(presets[level])
    with pytest.raises(RunRecordError, match="--accept-new-brief"):
        run_increment(world.increment(run_record=changed))

    run_increment(world.increment(run_record=changed, accept_new_brief=True))

    new = hashlib.sha256(own.read_bytes()).hexdigest()
    [change] = _brief_changes(world)
    assert (change["old_brief_sha256"], change["new_brief_sha256"]) == (
        started["brief_sha256"],
        new,
    )
    assert _recorded_brief(world) == new
    assert world.evaluator.calls == 2


def test_other_thresholds_at_the_same_level_are_refused_without_a_level_message(
    world: World, tmp_path: Path
) -> None:
    """Changed thresholds name the changed digest, not a change of level."""
    changed = tmp_path / "config.function.toml"
    changed.write_text(
        PRESETS["function"]
        .read_text("utf-8")
        .replace("min_survival = 0.95", "min_survival = 0.9"),
        "utf-8",
    )
    run_increment(world.increment(run_record=_record(PRESETS["function"])))

    with pytest.raises(RunRecordError) as refused:
        run_increment(world.increment(run_record=_record(changed)))

    assert "scorer_config_sha256" in str(refused.value)
    assert "locality level" not in str(refused.value)


def test_every_sync_prepares_preflight_with_the_experiments_settings(
    world: World,
) -> None:
    """At a restricted level the settings reach preflight; at file nothing changes."""
    text = PRESETS["function"].read_text("utf-8")
    run_increment(world.increment(prepare=prepare_command("function", text)))
    run_increment(
        world.increment(
            state=world.root / "plain",
            prepare=prepare_command("file", DEFAULT_CONFIG.read_text("utf-8")),
        )
    )

    function, plain = (
        set(world.sandboxes.prepared[:3]),
        set(world.sandboxes.prepared[3:]),
    )
    assert function == {("preflight", "--prepare", "--settings-text", text)}
    assert plain == {("preflight", "--prepare")}


def _irregular(kind: str, folder: Path, outside: Path) -> None:
    """Spoil a valid candidate folder in one way."""
    positive = folder / "positive"
    if kind == "symlink":
        (positive / "p9.py").symlink_to(outside)
    elif kind == "hard link":
        os.link(outside, positive / "p9.py")
    elif kind == "unreadable folder":
        (folder / "extra").mkdir()
        (folder / "extra").chmod(0o000)
    elif kind == "long rule":
        rule = folder / "rule.yml"
        rule.write_text(rule.read_text() + "# " + "x" * 5000 + "\n")
    elif kind == "large file":
        (positive / "p9.py").write_bytes(b"#" * (65 * 1024))
    elif kind == "large folder":
        for index in range(5):
            (positive / f"big{index}.py").write_bytes(b"#" * (60 * 1024))
    elif kind == "many files":
        for index in range(70):
            (positive / f"f{index}.py").write_text("x = 1\n")


@pytest.mark.parametrize(
    "kind",
    [
        "symlink",
        "hard link",
        "unreadable folder",
        "long rule",
        "large file",
        "large folder",
        "many files",
    ],
)
def test_an_irregular_or_oversized_candidate_gets_format_without_evaluation(
    world: World, kind: str
) -> None:
    """An irregular or oversized candidate gets format without evaluation."""
    outside = world.root / "host-file.txt"
    outside.write_text("host only")

    def proposer(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        hard_source = workdir / "work" / "shared.txt"
        hard_source.write_text("shared")
        _irregular(
            kind,
            write_candidate(workdir / "outbox" / "1", "auto-spoiled"),
            hard_source if kind == "hard link" else outside,
        )
        write_candidate(workdir / "outbox" / "2", "auto-fine")
        return 0

    world.sandboxes.proposers = {"p1": proposer}

    result = run_increment(world.increment())

    assert result["verdicts"] == {"p1-1": "format", "p1-2": "trend"}
    assert world.evaluator.evaluated == ["p1-2"]
    history = _history(world)
    assert (history[0]["rule"], history[0]["verdict"]) == (None, "format")
    saved = _saved(world)
    assert not [p for p in saved.rglob("*") if p.is_symlink()]
    assert "host only" not in "".join(
        p.read_text(errors="replace") for p in saved.rglob("*") if p.is_file()
    )


@pytest.mark.parametrize(
    ("spoil", "notes_after", "work_after"),
    [
        ("notes too large", "saved notes", ["new.txt", "saved.txt"]),
        ("notes a link", "saved notes", ["new.txt", "saved.txt"]),
        ("notes deleted", "", ["new.txt", "saved.txt"]),
        ("work with a link", "new notes", ["saved.txt"]),
        ("work too many files", "new notes", ["saved.txt"]),
        ("work deleted", "new notes", []),
    ],
)
def test_notes_and_scratch_space_over_the_rules_keep_the_saved_ones(
    world: World, spoil: str, notes_after: str, work_after: list[str]
) -> None:
    """Notes and scratch space over the rules keep the saved ones."""

    def first(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        (workdir / "notes.md").write_text("saved notes")
        (workdir / "work" / "saved.txt").write_text("kept")
        return 0

    world.sandboxes.proposers = {"p1": first}
    run_increment(world.increment())

    def second(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        notes, work = workdir / "notes.md", workdir / "work"
        notes.write_text("new notes")
        (work / "new.txt").write_text("new")
        if spoil == "notes too large":
            notes.write_bytes(b"x" * (257 * 1024))
        elif spoil == "notes a link":
            notes.unlink()
            notes.symlink_to(work / "new.txt")
        elif spoil == "notes deleted":
            notes.unlink()
        elif spoil == "work with a link":
            (work / "link").symlink_to(workdir / "train")
        elif spoil == "work too many files":
            for index in range(2001):
                (work / f"f{index}").write_text("")
        elif spoil == "work deleted":
            shutil.rmtree(work)
        return 0

    world.sandboxes.proposers = {"p1": second}

    run_increment(world.increment())

    saved = _saved(world) / "proposers" / "p1"
    assert (saved / "notes.md").read_text() == notes_after
    assert sorted(p.name for p in (saved / "work").iterdir()) == work_after


def test_an_outbox_that_is_a_link_contributes_nothing(world: World) -> None:
    """An outbox that is a link contributes nothing."""

    def linker(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        write_candidate(workdir / "work" / "boxes" / "1", "auto-a")
        shutil.rmtree(workdir / "outbox")
        (workdir / "outbox").symlink_to(workdir / "work" / "boxes")
        return 0

    world.sandboxes.proposers = {"p1": linker}

    result = run_increment(world.increment())

    assert result["verdicts"] == {}


def test_a_transcript_over_its_limit_is_cut_with_a_final_note(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transcript over its limit is cut with a final note."""
    monkeypatch.setattr(
        "autoresearch.proposers.increment.LIMITS",
        replace(LIMITS, transcript_bytes=1000),
    )

    def chatty(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        for index in range(100):
            emit(json.dumps({"type": "assistant", "n": index}) + "\n")
        return 0

    world.sandboxes.proposers = {"p1": chatty}

    run_increment(world.increment())

    transcript = _saved(world) / "transcripts" / "increment-0001" / "p1.jsonl"
    lines = transcript.read_text().splitlines()
    assert sum(len(line) + 1 for line in lines[:-1]) <= 1000
    assert all(json.loads(line)["type"] == "assistant" for line in lines[:-1])
    last = json.loads(lines[-1])
    assert last["subtype"] == "transcript_truncated"
    assert last["dropped_bytes"] > 0


def _tar(path: Path, *members: tuple[str, bytes | str | None]) -> Path:
    """A tar whose members are files (bytes), links (str) or folders (None)."""
    with tarfile.open(path, "w") as archive:
        for name, content in members:
            info = tarfile.TarInfo(name)
            if content is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif isinstance(content, str):
                info.type = tarfile.SYMTYPE
                info.linkname = content
                archive.addfile(info)
            else:
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
    return path


@pytest.mark.parametrize(
    "member",
    [
        ("outbox/1/link.py", "/etc/passwd"),
        ("../escape.py", b"x"),
        ("/etc/evil", b"x"),
        ("outbox/1/../../escape.py", b"x"),
        ("outbox/x/rule.yml", b"x"),
        ("elsewhere.txt", b"x"),
        ("notes.md", b"x" * (257 * 1024)),
        ("outbox/1/rule.yml", b"x" * 5000),
    ],
)
def test_a_download_with_anything_unexpected_writes_nothing(
    tmp_path: Path, member: tuple[str, bytes | str | None]
) -> None:
    """A download with anything unexpected writes nothing."""
    packed = _tar(
        tmp_path / "packed.tar",
        ("outbox/2", None),
        ("outbox/2/rule.yml", b"id: auto-x\n"),
        member,
    )
    target = tmp_path / "out"
    target.mkdir()

    with pytest.raises(UnsafeDownloadError):
        extract(packed, target, LIMITS, 5)

    assert list(target.iterdir()) == []
    assert not (tmp_path / "escape.py").exists()


def test_a_hard_link_member_is_refused(tmp_path: Path) -> None:
    """A hard link member is refused."""
    packed = tmp_path / "packed.tar"
    with tarfile.open(packed, "w") as archive:
        info = tarfile.TarInfo("work/copy")
        info.type = tarfile.LNKTYPE
        info.linkname = "notes.md"
        archive.addfile(info)
    target = tmp_path / "out"
    target.mkdir()

    with pytest.raises(UnsafeDownloadError):
        extract(packed, target, LIMITS, 5)


def test_the_command_exits_75_on_a_subscription_limit_and_3_at_the_cap(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command exits 75 on a subscription limit and 3 at the cap."""

    def limited(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        emit("Claude AI usage limit reached|1764600000\n")
        return 1

    world.sandboxes.proposers = {"p1": writes("auto-a")}
    assert run_increments(lambda: world.increment(cap=1), 3, TOKEN) == EXIT_CAP
    assert "cap reached" in capsys.readouterr().err
    world.sandboxes.proposers = {"p1": limited}

    status = run_increments(world.increment, 2, TOKEN)

    assert status == EXIT_LIMIT == 75
    err = capsys.readouterr().err
    assert "subscription limit" in err
    assert "Run it again later" in err


def test_the_command_refuses_to_start_without_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command refuses to start without a token."""
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    # Logging set up under the runner's captured streams would outlive them.
    monkeypatch.setattr(
        "autoresearch.proposers.cli.configure_logging", lambda _: None
    )

    result = CliRunner().invoke(app, ["increment"])

    assert result.exit_code == 2
    assert "CLAUDE_CODE_OAUTH_TOKEN" in result.output


def test_the_command_refuses_a_token_that_contains_whitespace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command refuses a token that contains whitespace, without printing it."""
    broken = TOKEN[:20] + "  " + TOKEN[20:]
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", broken)
    # Logging set up under the runner's captured streams would outlive them.
    monkeypatch.setattr(
        "autoresearch.proposers.cli.configure_logging", lambda _: None
    )

    result = CliRunner().invoke(app, ["increment"])

    assert result.exit_code == 2
    assert "whitespace" in result.output
    assert TOKEN[:20] not in result.output


def test_claude_is_started_with_file_and_shell_tools_only(
    tmp_path: Path,
) -> None:
    """Claude is started with file and shell tools only."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "claude"
    stub.write_text(
        "#!/bin/sh\n"
        'python3 -c \'import json, os, sys; print(json.dumps({"argv": sys.argv[1:], '
        '"token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"), '
        '"mcp": os.environ.get("ENABLE_CLAUDEAI_MCP_SERVERS")}))\' "$@"\n'
    )
    stub.chmod(0o755)
    workdir = tmp_path / "sandbox"
    workdir.mkdir()
    (workdir / "mcp__planted").write_text("a glob must not expand to this")
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}

    result = subprocess.run(  # noqa: S603 - the real proposer script, stub claude
        proposer_argv("the brief", "claude-opus-5-5", "high"),
        input=TOKEN.encode() + b"\n",
        capture_output=True,
        cwd=workdir,
        env=env,
        check=True,
    )

    seen = json.loads(result.stdout)
    argv = seen["argv"]
    tools = argv[argv.index("--tools") + 1].split(",")
    denied = argv[argv.index("--disallowedTools") + 1].split(",")
    assert sorted(tools) == ["Bash", "Edit", "Glob", "Grep", "Read", "Write"]
    assert {"WebSearch", "WebFetch", "Agent", "Task", "mcp__*"} <= set(denied)
    assert "--strict-mcp-config" in argv
    assert json.loads(argv[argv.index("--mcp-config") + 1]) == {
        "mcpServers": {}
    }
    assert argv[-2:] == ["-p", "the brief"]
    assert seen["token"] == TOKEN
    assert seen["mcp"] == "false"
    assert TOKEN not in " ".join(argv)


@pytest.mark.parametrize(
    "event",
    [
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": "WebSearch", "input": {}}
                ]
            },
        },
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "server_tool_use", "name": "web_search"}]
            },
        },
        {
            "type": "user",
            "message": {"content": [{"type": "web_fetch_tool_result"}]},
        },
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": "mcp__x__y"}]},
        },
    ],
)
def test_a_transcript_showing_web_access_discards_the_increment(
    world: World, event: dict[str, object]
) -> None:
    """A transcript showing web access discards the increment."""
    run_increment(world.increment())
    before = tree_digest(world.root / "state" / "current")

    def browsing(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        emit(json.dumps(event) + "\n")
        return 0

    world.sandboxes.proposers = {"p3": browsing}

    with pytest.raises(WebAccessError, match="p3"):
        run_increment(world.increment())

    assert tree_digest(world.root / "state" / "current") == before


def test_reading_about_web_tools_is_not_web_access() -> None:
    """Reading about web tools is not web access."""
    line = json.dumps(
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "content": '{"type": "server_tool_use", "name": "WebSearch"}',
                    }
                ]
            },
        }
    )

    assert uses_web(line) is False


def test_a_sync_leaves_exactly_the_upload_whatever_a_proposer_left(
    world: World,
) -> None:
    """A sync leaves exactly the upload, whatever a proposer left."""

    def planter(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        plants = {
            ".sync/train/mvvault/glm/checkpoint_1/evil.py": "x = 1\n",
            "CLAUDE.md": "remember this\n",
            ".claude/settings.json": '{"hooks": {}}\n',
            "autoresearch/proposers/preflight.py": "print('pwned')\n",
            ".local/lib/python3.12/site-packages/evil.pth": "import os\n",
            "work/stuck/deep/file.txt": "x\n",
            ".cache/locked/file.txt": "x\n",
            "outbox/7/locked/file.txt": "x\n",
        }
        for relative, text in plants.items():
            (workdir / relative).parent.mkdir(parents=True, exist_ok=True)
            (workdir / relative).write_text(text)
        (workdir / "work" / "stuck").chmod(0o555)
        (workdir / "work" / "stuck" / "deep").chmod(0o555)
        (workdir / ".cache" / "locked").chmod(0o000)
        (workdir / "outbox" / "7" / "locked").chmod(0o000)
        (workdir / "train").chmod(0o755)
        (workdir.parent / "tmp" / "agent-home").mkdir()
        (workdir.parent / "tmp" / "agent-home" / "memory.md").write_text("x")
        return 0

    world.sandboxes.proposers = {"p1": planter}
    run_increment(world.increment())
    world.sandboxes.proposers = {}

    run_increment(world.increment())

    sandbox = world.sandbox("p1")
    assert sorted(p.name for p in sandbox.iterdir()) == sorted(
        [*SYNCED, OUTBOX]
    )
    assert not list(world.sandboxes.tmp(world.name("p1")).iterdir())
    assert not list(sandbox.rglob("evil*"))
    # Scratch space is kept, as the host saved it: with ordinary modes.
    kept = sandbox / "work" / "stuck" / "deep" / "file.txt"
    assert kept.read_text() == "x\n"
    assert os.access(kept.parent, os.W_OK)
    assert world.sandboxes.created.count(world.name("p1")) == 1


def test_a_sandbox_whose_sync_fails_is_recreated_from_the_saved_state(
    world: World,
) -> None:
    """A sandbox whose sync fails is recreated from the saved state."""
    world.sandboxes.proposers = {"p1": writes("auto-a", notes="kept")}
    run_increment(world.increment())
    world.sandboxes.proposers = {}
    world.sandboxes.fail_once["place"] = SandboxError("place failed")

    run_increment(world.increment())

    assert world.sandboxes.created.count(world.name("p1")) == 2
    assert (world.sandbox("p1") / "notes.md").read_text() == "kept"


def test_a_sandbox_that_cannot_be_synced_stops_the_increment(
    world: World,
) -> None:
    """A sandbox that cannot be synced stops the increment."""
    run_increment(world.increment())
    before = tree_digest(world.root / "state" / "current")
    world.sandboxes.failures["list"] = SandboxError("list failed")

    with pytest.raises(SandboxError):
        run_increment(world.increment())

    assert tree_digest(world.root / "state" / "current") == before
    assert world.sandboxes.created.count(world.name("p1")) == 2


def test_processes_left_by_a_run_never_touch_what_is_taken(
    world: World,
) -> None:
    """Processes left by a run never touch what is taken."""

    def detaches(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        write_candidate(workdir / "outbox" / "1", "auto-honest")

        def keeps_writing(root: Path) -> None:
            rule = root / "outbox" / "1" / "rule.yml"
            if rule.exists():
                rule.write_text(rule.read_text().replace("honest", "swapped"))
            (root / "notes.md").write_text("written after the run")

        world.sandboxes.background[world.name("p1")] = keeps_writing
        return 124

    world.sandboxes.proposers = {"p1": detaches}

    result = run_increment(world.increment())

    assert str(_history(world)[0]["rule"]).startswith("id: auto-honest")
    assert result["verdicts"] == {"p1-1": "trend"}
    notes = _saved(world) / "proposers" / "p1" / "notes.md"
    assert notes.read_text() == ""
    assert world.name("p1") not in world.sandboxes.background


def test_a_run_whose_processes_survive_loses_its_sandbox_and_contributes_nothing(
    world: World,
) -> None:
    """A run whose processes survive loses its sandbox and contributes nothing."""
    world.sandboxes.proposers = {"p1": writes(notes="first")}
    run_increment(world.increment())
    name = world.name("p1")

    def stubborn(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        write_candidate(workdir / "outbox" / "1", "auto-late")
        (workdir / "notes.md").write_text("second")
        world.sandboxes.unstoppable.add(name)
        return 0

    world.sandboxes.proposers = {
        "p1": stubborn,
        "p2": writes("auto-fine"),
    }

    result = run_increment(world.increment())

    assert result["verdicts"] == {"p2-1": "trend"}
    assert name not in world.sandboxes.sandboxes
    assert (
        _saved(world) / "proposers" / "p1" / "notes.md"
    ).read_text() == "first"
    world.sandboxes.proposers = {}
    run_increment(world.increment())
    assert world.sandboxes.created.count(name) == 2


def _generations(world: World) -> list[str]:
    return sorted(
        p.name for p in (world.root / "state" / "generations").iterdir()
    )


def test_the_previous_generation_is_kept_until_the_next_one_is_validated(
    world: World,
) -> None:
    """The previous generation is kept until the next one is validated."""
    for _ in range(3):
        world.sandboxes.proposers = {"p1": writes("auto-a")}
        run_increment(world.increment())

    assert _generations(world) == ["0002", "0003"]
    assert validate_generation(_saved(world)) == []


def test_a_damaged_saved_generation_stops_the_next_increment(
    world: World,
) -> None:
    """A damaged saved generation stops the next increment."""
    world.sandboxes.proposers = {"p1": writes("auto-a")}
    run_increment(world.increment())
    world.sandboxes.proposers = {"p1": writes("auto-b")}
    run_increment(world.increment())
    history = _saved(world) / "history.jsonl"
    history.write_bytes(history.read_bytes()[:10])
    before = tree_digest(world.root / "state")

    with pytest.raises(CorruptStateError, match="0001"):
        run_increment(world.increment())

    assert _generations(world) == ["0001", "0002"]
    assert tree_digest(world.root / "state") == before


def test_an_increment_and_the_final_evaluation_exclude_each_other(
    world: World,
) -> None:
    """An increment and the final evaluation exclude each other."""
    world.sandboxes.proposers = {"p1": writes("auto-a")}
    run_increment(world.increment())
    before = tree_digest(world.root / "state" / "current")
    evaluation = ExperimentState(_saved(world) / "evaluation")

    with (
        evaluation.exclusive("final evaluation"),
        pytest.raises(StateBusyError),
    ):
        run_increment(world.increment())

    assert tree_digest(world.root / "state" / "current") == before


def test_a_state_whose_ledger_holds_a_final_record_is_refused(
    world: World,
) -> None:
    """A state whose ledger holds a final record is refused."""
    world.sandboxes.proposers = {"p1": writes("auto-a")}
    run_increment(world.increment())
    Ledger(_saved(world) / "evaluation" / "ledger.jsonl").append(
        [{"kind": "final-start"}]
    )

    with pytest.raises(FinalLockError):
        run_increment(world.increment())


def test_a_generation_with_a_final_record_is_never_deleted(
    world: World,
) -> None:
    """A generation with a final record is never deleted."""
    for rule in ("auto-a", "auto-b"):
        world.sandboxes.proposers = {"p1": writes(rule)}
        run_increment(world.increment())
    first = world.root / "state" / "generations" / "0001"
    Ledger(first / "evaluation" / "ledger.jsonl").append([{"kind": "final"}])

    run_increment(world.increment())

    assert _generations(world) == ["0001", "0002", "0003"]


def test_a_pilot_state_neither_uses_nor_deletes_the_experiments_sandboxes(
    world: World,
) -> None:
    """A pilot state neither uses nor deletes the experiment's sandboxes."""
    run_increment(world.increment())
    experiment = set(world.sandboxes.sandboxes)
    pilot = world.root / "pilot"

    run_increment(world.increment(state=pilot))
    piloted = set(world.sandboxes.sandboxes) - experiment
    deleted = delete_sandboxes(world.sandboxes, world.settings, pilot)

    assert len(piloted) == len(experiment) == 3
    assert set(deleted) == piloted
    assert set(world.sandboxes.sandboxes) == experiment


def test_an_increment_where_every_run_failed_is_not_saved_and_stops_the_loop(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    """An increment where every run failed is not saved and stops the loop."""
    run_increment(world.increment())
    before = tree_digest(world.root / "state" / "current")

    def broken(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        emit("Error: invalid API key\n")
        return 1

    world.sandboxes.proposers = dict.fromkeys(("p1", "p2", "p3"), broken)

    status = run_increments(world.increment, 5, TOKEN)

    assert status == EXIT_RUNS_FAILED == 5
    assert "all runs failed" in capsys.readouterr().err
    assert tree_digest(world.root / "state" / "current") == before
    assert world.evaluator.calls == 1


def test_a_failed_run_next_to_working_ones_is_saved(world: World) -> None:
    """A failed run next to working ones is saved."""

    def broken(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        return 1

    world.sandboxes.proposers = {"p1": broken, "p2": broken}

    result = run_increment(world.increment())

    assert result["runs"] == {"p1": 1, "p2": 1, "p3": 0}


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (subprocess.TimeoutExpired(["openshell"], 600), 2),
        (KeyError("unexpected"), 2),
        (KeyboardInterrupt(), 130),
    ],
)
def test_every_failure_exits_with_its_documented_status(
    world: World,
    capsys: pytest.CaptureFixture[str],
    failure: BaseException,
    expected: int,
) -> None:
    """Every failure exits with its documented status."""
    world.evaluator.failure = failure
    world.sandboxes.proposers = {"p1": writes("auto-a")}

    status = run_increments(world.increment, 3, TOKEN)

    assert status == expected
    assert world.evaluator.calls == 1
    assert "Traceback" not in capsys.readouterr().err
    assert SavedState(world.root / "state").current() is None


@pytest.mark.parametrize(
    ("level", "change", "message"),
    [
        ("line", ("max_match_lines = 1", "max_match_lines = 2"), "reword"),
        (
            "function",
            ("all_failed_gates = true", "all_failed_gates = false"),
            "every failed gate",
        ),
    ],
)
def test_settings_that_make_the_level_brief_untrue_are_refused(
    tmp_path: Path, level: str, change: tuple[str, str], message: str
) -> None:
    """The brief of a level must describe the settings it is run with."""
    settings = tmp_path / f"config.{level}.toml"
    settings.write_text(
        PRESETS[level].read_text("utf-8").replace(*change), "utf-8"
    )

    with pytest.raises(ValueError, match=message):
        _record(settings)


def test_level_file_with_every_failed_gate_is_refused(tmp_path: Path) -> None:
    """brief.md tells proposers the first failed gate only."""
    settings = tmp_path / "config.toml"
    settings.write_text(
        DEFAULT_CONFIG.read_text("utf-8")
        + "\n[verdicts]\nall_failed_gates = true\n",
        "utf-8",
    )

    with pytest.raises(ValueError, match="first failed gate"):
        _record(settings)
