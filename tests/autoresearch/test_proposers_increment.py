"""The increment: what it saves, uploads, refuses and leaves behind."""

from __future__ import annotations

import json
from collections.abc import Callable
from collections.abc import Iterator
from pathlib import Path

import pytest
from proposer_support import TOKEN
from proposer_support import World
from proposer_support import make_world
from proposer_support import tree_digest
from proposer_support import write_candidate
from proposer_support import writes
from typer.testing import CliRunner

from autoresearch.proposers.cli import app
from autoresearch.proposers.cli import run_increments
from autoresearch.proposers.increment import EXIT_CAP
from autoresearch.proposers.increment import EXIT_LIMIT
from autoresearch.proposers.increment import CapReachedError
from autoresearch.proposers.increment import LimitReachedError
from autoresearch.proposers.increment import RunRecordError
from autoresearch.proposers.increment import SavedState
from autoresearch.proposers.increment import run_increment
from autoresearch.proposers.sandbox import SandboxError
from autoresearch.proposers.uploads import UploadRefusedError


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


def test_the_token_is_kept_out_of_state_and_transcripts(world: World) -> None:
    """The token is kept out of state and transcripts."""

    def leaky(workdir: Path, token: str, emit: Callable[[str], None]) -> int:
        assert token == TOKEN
        emit(json.dumps({"type": "user", "content": f"env: {token}"}) + "\n")
        (workdir / "notes.md").write_text(f"token={token}")
        (workdir / "work" / "env.txt").write_text(token)
        write_candidate(workdir / "outbox" / "1", "auto-a")
        rule = workdir / "outbox" / "1" / "rule.yml"
        rule.write_text(rule.read_text() + f"# {token}\n")
        return 0

    world.sandboxes.proposers = {"p1": leaky}

    run_increment(world.increment())

    files = [p for p in (world.root / "state").rglob("*") if p.is_file()]
    assert files
    assert not [p for p in files if TOKEN.encode() in p.read_bytes()]
    assert (
        "[redacted]"
        in (_saved(world) / "proposers" / "p1" / "notes.md").read_text()
    )


def test_a_missing_sandbox_is_recreated_from_the_saved_state(
    world: World,
) -> None:
    """A missing sandbox is recreated from the saved state."""
    world.evaluator.verdicts = {"auto-a": "accepted"}
    world.sandboxes.proposers = {"p2": writes("auto-a", notes="p2 notes")}
    run_increment(world.increment())
    world.sandboxes.delete(world.settings.sandbox("p2"))
    world.sandboxes.proposers = {}

    run_increment(world.increment())

    assert world.sandboxes.created.count(world.settings.sandbox("p2")) == 2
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


def test_downloaded_links_are_dropped(world: World) -> None:
    """Downloaded links are dropped."""
    secret = world.root / "host-secret.txt"
    secret.write_text("host only")

    def linker(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001
        folder = write_candidate(workdir / "outbox" / "1", "auto-a")
        (folder / "positive" / "p9.py").symlink_to(secret)
        (workdir / "work" / "link").symlink_to(secret)
        return 0

    world.sandboxes.proposers = {"p1": linker}

    run_increment(world.increment())

    saved = _saved(world)
    assert not [p for p in saved.rglob("*") if p.is_symlink()]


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
