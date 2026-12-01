"""The increment: what it saves, uploads, refuses and leaves behind."""

from __future__ import annotations

import base64
import json
import os
import subprocess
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
from autoresearch.proposers.increment import WebAccessError
from autoresearch.proposers.increment import proposer_argv
from autoresearch.proposers.increment import run_increment
from autoresearch.proposers.increment import uses_web
from autoresearch.proposers.layout import OUTBOX
from autoresearch.proposers.layout import SYNCED
from autoresearch.proposers.sandbox import OpenShell
from autoresearch.proposers.sandbox import SandboxError
from autoresearch.proposers.sandbox import host_environment
from autoresearch.proposers.tokenguard import TokenGuard
from autoresearch.proposers.tokenguard import TokenLeakError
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
        }
        for relative, text in plants.items():
            (workdir / relative).parent.mkdir(parents=True, exist_ok=True)
            (workdir / relative).write_text(text)
        (workdir / "work" / "stuck").chmod(0o555)
        (workdir / "work" / "stuck" / "deep").chmod(0o555)
        (workdir / ".cache" / "locked").chmod(0o000)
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
    assert not list(world.sandboxes.tmp(world.settings.sandbox("p1")).iterdir())
    assert not list(sandbox.rglob("evil*"))
    # Scratch space is kept, as the host saved it: with ordinary modes.
    kept = sandbox / "work" / "stuck" / "deep" / "file.txt"
    assert kept.read_text() == "x\n"
    assert os.access(kept.parent, os.W_OK)
    assert world.sandboxes.created.count(world.settings.sandbox("p1")) == 1


def test_a_sandbox_whose_sync_fails_is_recreated_from_the_saved_state(
    world: World,
) -> None:
    """A sandbox whose sync fails is recreated from the saved state."""
    world.sandboxes.proposers = {"p1": writes("auto-a", notes="kept")}
    run_increment(world.increment())
    world.sandboxes.proposers = {}
    world.sandboxes.fail_once["place"] = SandboxError("place failed")

    run_increment(world.increment())

    assert world.sandboxes.created.count(world.settings.sandbox("p1")) == 2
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
    assert world.sandboxes.created.count(world.settings.sandbox("p1")) == 2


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

        world.sandboxes.background[world.settings.sandbox("p1")] = keeps_writing
        return 124

    world.sandboxes.proposers = {"p1": detaches}

    result = run_increment(world.increment())

    assert str(_history(world)[0]["rule"]).startswith("id: auto-honest")
    assert result["verdicts"] == {"p1-1": "trend"}
    notes = _saved(world) / "proposers" / "p1" / "notes.md"
    assert notes.read_text() == ""
    assert world.settings.sandbox("p1") not in world.sandboxes.background


def test_a_run_whose_processes_survive_loses_its_sandbox_and_contributes_nothing(
    world: World,
) -> None:
    """A run whose processes survive loses its sandbox and contributes nothing."""
    world.sandboxes.proposers = {"p1": writes(notes="first")}
    run_increment(world.increment())
    name = world.settings.sandbox("p1")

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
