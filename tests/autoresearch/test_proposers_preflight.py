"""The preflight tool and the brief's contract with the sandbox layout."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from experiment_support import candidate
from proposer_support import World
from proposer_support import make_world
from scorer_support import RULE_A
from scorer_support import Fakes

from autoresearch.proposers import layout as sandbox
from autoresearch.proposers.increment import BRIEF
from autoresearch.proposers.increment import BRIEFS
from autoresearch.proposers.increment import run_increment
from autoresearch.proposers.preflight import main
from autoresearch.proposers.preflight import report
from autoresearch.scorer.settings import PRESETS


def _source(*hits: tuple[str, ...]) -> str:
    """Ten lines; line i carries the markers in hits[i]."""
    rows = []
    for index in range(10):
        tags = hits[index] if index < len(hits) else ()
        suffix = "  # " + " ".join(f"hit:{t}" for t in tags) if tags else ""
        rows.append(f"v{index} = {index}{suffix}")
    return "\n".join(rows) + "\n"


@pytest.fixture
def sandbox_root(tmp_path: Path, fakes: Fakes) -> Path:  # noqa: ARG001 - activates the fake
    """A sandbox working directory with training code, nox and an accepted rule."""
    root = tmp_path / "sandbox"
    for step in (1, 2, 3):
        folder = root / "train" / "mvvault" / "glm" / f"checkpoint_{step}"
        folder.mkdir(parents=True)
        # The candidate flags lines 1..step; the native rule flags line 1,
        # an accepted auto rule line 2.
        hits = [
            ("auto-cand", RULE_A),
            ("auto-cand", "auto-acc"),
            ("auto-cand",),
        ]
        (folder / "m.py").write_text(_source(*hits[:step]))
    other = root / "train" / "mvvault" / "ds" / "checkpoint_1"
    other.mkdir(parents=True)
    (other / "m.py").write_text(_source() + "# ds\n")
    nox = root / "clean" / "nox" / "nox"
    nox.mkdir(parents=True)
    (nox / "__init__.py").write_text(
        "a = 1\nb = 2  # hit:auto-cand\nc = 3\nd = 4\n"
    )
    candidate(root / "accepted", "auto-acc", "auto-acc")
    return root


@pytest.fixture
def run_report(sandbox_root: Path, tmp_path: Path) -> Callable[[Path], str]:
    """Report on a candidate folder with this sandbox's data."""
    config = tmp_path / "scb-check.toml"
    config.write_text('exclude = ["**/vendor/**"]\n', encoding="utf-8")

    def run(folder: Path) -> str:
        return report(folder, sandbox_root, tmp_path / "cache", config)

    return run


def test_preflight_reports_format_coverage_rates_and_checkpoint_shares(
    sandbox_root: Path, run_report: Callable[[Path], str]
) -> None:
    """Preflight reports format, coverage, rates and checkpoint shares."""
    folder = candidate(sandbox_root / "outbox", "1", "auto-cand")

    text = run_report(folder)

    assert "format: passes" in text
    # Six flagged lines over the three glm contents; line 1 (native) and
    # line 2 (accepted) are covered: 1 + 2 + 2 = 5 of 6.
    assert (
        "Lines flagged in train/mvvault/ (each distinct file counted once): 6"
        in text
    )
    assert "5 of 6 (83%)" in text
    # One problem: 6 flagged of 40 code lines; nox: 1 of 4.
    assert "Rate in train/mvvault/: 15.00% of code lines" in text
    assert "Rate in clean/nox/: 25.00% of code lines" in text
    assert (
        "glm: checkpoint_1 10.00% (1/10), checkpoint_2 20.00% (2/10), checkpoint_3 30.00% (3/10)"
        in text
    )
    assert "ds: checkpoint_1 0.00% (0/10)" in text
    assert "τ" not in text
    assert "tau" not in text.lower()


def test_preflight_names_format_problems_and_taken_ids(
    sandbox_root: Path, run_report: Callable[[Path], str]
) -> None:
    """Preflight names format problems and taken ids."""
    broken = candidate(sandbox_root / "outbox", "1", "auto-cand", negatives=1)
    taken = candidate(sandbox_root / "outbox", "2", "auto-acc")
    native = candidate(sandbox_root / "outbox", "3", RULE_A)

    assert "needs at least 2 negative" in run_report(broken)
    assert "rule id 'auto-acc' is already used" in run_report(taken)
    native_text = run_report(native)
    assert "format: FAILS" in native_text
    assert "Behaviour not shown" in native_text


def test_preflight_runs_from_the_command_line(
    sandbox_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Preflight runs from the command line."""
    config = tmp_path / "scb-check.toml"
    config.write_text("exclude = []\n", encoding="utf-8")
    # Logging set up under pytest's captured streams would outlive them.
    monkeypatch.setattr(
        "autoresearch.proposers.preflight.configure_logging", lambda _: None
    )
    monkeypatch.setenv("PREFLIGHT_ROOT", str(sandbox_root))
    monkeypatch.setenv("PREFLIGHT_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("PREFLIGHT_CONFIG", str(config))
    monkeypatch.chdir(sandbox_root)
    candidate(sandbox_root / "outbox", "1", "auto-cand")

    assert main(["--prepare"]) == 0
    assert main(["outbox/1"]) == 0
    assert "format: passes" in capsys.readouterr().out


@pytest.mark.parametrize("level", ["function", "line"])
def test_preflight_shows_locality_at_the_level_it_was_prepared_with(
    sandbox_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    level: str,
) -> None:
    """Prepared with a preset's settings, the report shows that level's counts."""
    config = tmp_path / "scb-check.toml"
    config.write_text("exclude = []\n", encoding="utf-8")
    monkeypatch.setattr(
        "autoresearch.proposers.preflight.configure_logging", lambda _: None
    )
    monkeypatch.setenv("PREFLIGHT_ROOT", str(sandbox_root))
    monkeypatch.setenv("PREFLIGHT_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("PREFLIGHT_CONFIG", str(config))
    monkeypatch.chdir(sandbox_root)
    candidate(sandbox_root / "outbox", "1", "auto-cand")
    text = PRESETS[level].read_text("utf-8")

    assert main(["--prepare", "--settings-text", text]) == 0
    assert main(["outbox/1"]) == 0
    restricted = capsys.readouterr().out
    assert main(["--prepare"]) == 0
    assert main(["outbox/1"]) == 0
    plain = capsys.readouterr().out

    assert f"locality (level {level}): it needs at least 95%" in restricted
    # Every glm checkpoint flags 1, 2 or 3 one-line statements; nox one.
    assert "train/mvvault/: 6 of 6 matches survive (100.00%), 0 extra" in (
        restricted
    )
    assert "clean/nox/: 1 of 1 matches survive" in restricted
    assert "locality (level" not in plain
    assert "τ" not in restricted


def test_preflight_refuses_settings_that_do_not_load(
    sandbox_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Broken settings stop the preparation; settings without it are refused."""
    monkeypatch.setattr(
        "autoresearch.proposers.preflight.configure_logging", lambda _: None
    )
    monkeypatch.setenv("PREFLIGHT_ROOT", str(sandbox_root))
    monkeypatch.setenv("PREFLIGHT_CACHE", str(tmp_path / "cache"))
    broken = PRESETS["line"].read_text("utf-8").replace('"line"', '"lines"')

    with pytest.raises(ValueError, match="level must be one of"):
        main(["--prepare", "--settings-text", broken])
    with pytest.raises(SystemExit):
        main(["--settings-text", broken, "outbox/1"])
    assert not (tmp_path / "cache" / "settings.toml").exists()


@pytest.mark.parametrize("level", ["function", "line"])
def test_a_level_brief_is_the_brief_plus_its_three_passages(level: str) -> None:
    """Outside its three passages a level's brief is `brief.md` word for word.

    One sentence is added to "What we are looking for" and one to
    "Consequences worth thinking about"; `locality` becomes gate 2 and the
    later gates move down by one.
    """
    base = BRIEF.read_text("utf-8").splitlines()
    brief = BRIEFS[level].read_text("utf-8").splitlines()
    gate = next(
        i for i, line in enumerate(brief) if line.startswith("2. `locality`:")
    )
    rest = brief[:gate] + brief[gate + 1 :]

    assert len(rest) == len(base)
    grown = []
    for old, new in zip(base, rest, strict=True):
        renumbered = re.sub(r"^([3-6])\. ", lambda m: f"{int(m[1]) - 1}. ", new)
        if renumbered == old:
            continue
        prefix = len(os.path.commonprefix([old, new]))
        suffix = len(os.path.commonprefix([old[::-1], new[::-1]]))
        assert prefix + suffix >= len(old), old
        grown.append(old.split(".", 1)[0])
    assert grown == [
        "**What we are looking for",
        "Consequences worth thinking about: a rule tied to this one problem's domain will fail `support`",
    ]
    assert "`locality`" in brief[gate]


def _brief_paths(brief: Path = BRIEF) -> list[str]:
    """Paths the brief lists under "What you can see"."""
    text = brief.read_text("utf-8")
    section = text.split("**What you can see.**")[1].split("**How rules")[0]
    return re.findall(r"^- `([^`]+)`:", section, flags=re.MULTILINE)


def test_every_path_the_brief_names_exists_in_a_freshly_synced_sandbox(
    tmp_path: Path,
) -> None:
    """Every path the brief names exists in a freshly synced sandbox."""
    world: World = make_world(tmp_path)
    run_increment(world.increment())
    workdir = world.sandbox("p1")

    paths = _brief_paths()
    assert len(paths) == 8
    for path in [*paths, "outbox/"]:
        assert (workdir / path).exists(), path
    assert (workdir / "docs" / "ast-grep").is_dir()
    for name in list(world.sandboxes.sandboxes):
        world.sandboxes.delete(name)


@pytest.mark.parametrize("level", sorted(BRIEFS))
def test_the_commands_the_brief_names_are_the_layouts_commands(
    level: str,
) -> None:
    """The commands every level's brief names are the layout's commands.

    That the image provides them is tested on the built image
    (`test_proposers_image.py`) and in a real sandbox (`check`).
    """
    brief = BRIEFS[level].read_text("utf-8")
    named = set(re.findall(r"`(ast-grep|preflight)[ `]", brief))

    assert named == set(sandbox.COMMANDS)
    assert _brief_paths(BRIEFS[level]) == _brief_paths()
