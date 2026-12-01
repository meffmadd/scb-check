"""The preflight tool and the brief's contract with the sandbox layout."""

from __future__ import annotations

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
from autoresearch.proposers.increment import run_increment
from autoresearch.proposers.preflight import main
from autoresearch.proposers.preflight import report

DOCKERFILE = (
    Path(__file__).resolve().parents[2]
    / "autoresearch"
    / "proposers"
    / "image"
    / "Dockerfile"
)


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


def _brief_paths() -> list[str]:
    """Paths the brief lists under "What you can see"."""
    text = BRIEF.read_text("utf-8")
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


def test_every_command_the_brief_names_is_provided_by_the_image() -> None:
    """Every command the brief names is provided by the image."""
    brief = BRIEF.read_text("utf-8")
    dockerfile = DOCKERFILE.read_text("utf-8")

    for command in sandbox.COMMANDS:
        assert f"`{command}" in brief
        assert f"/usr/local/bin/{command}" in dockerfile
