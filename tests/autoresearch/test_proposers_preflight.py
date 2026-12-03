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
from scorer_support import FakeSg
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


# The level briefs' text: level `function` approved by the experimenter on
# 2026-12-01, level `line` on 2026-12-02 (the issue's text with two changes:
# the gate sentence names the extra matches, and a sentence on clause lines
# joins the consequences). A change of wording changes the brief file and
# this table together.
_LOOKING_END = "and is rare in well-reviewed code."
_TOLD = (
    "You are told `accepted` or the name of the first gate that failed, "
    "and nothing else."
)
_PREFLIGHT_END = "and the flagged share at each checkpoint."
_CONSEQUENCE_ANCHOR = " Two series of six checkpoints"
_PASSAGES = {
    "function": (
        "The rules will be used to judge a single edit to a file, so a rule "
        "must be decidable from one function alone: it may not depend on "
        "other functions, on where the code sits in the module, or on how "
        "large the file is.",
        "`locality`: its matches are still found, and no new ones appear, "
        "when each function is scanned on its own with the rest of the file "
        "blanked out.",
        "A rule that compares a function with another one, or that looks at "
        "the position in the module, will fail `locality`.",
        "and whether its matches are still found when the function is "
        "scanned on its own.",
    ),
    "line": (
        "The rules will be used to judge a single edited line, so a rule must "
        "be decidable from the line it flags: it may not depend on the lines "
        "around it, on other functions, or on the size of the file.",
        "`locality`: each match covers one line, is still found when that "
        "line is scanned on its own, and no new matches appear when every "
        "line is scanned on its own.",
        "A rule that needs the statement before or after, the enclosing "
        "function, or another function will fail `locality`. A rule that "
        "matches an `elif`, `else` or `except` line will also fail, because "
        "such a line does not parse alone.",
        "and whether each match is still found when its line is scanned on "
        "its own.",
    ),
}


# Levels `function` (from 2026-12-02) and `line` (from 2026-12-03): the
# sentence that told proposers to hold weak candidates back is replaced,
# because their own screening on one training problem kept rules from the
# hidden gates. The file-level brief keeps it.
_HOLD_BACK = (
    "Submitting fewer than five strong candidates is better than five weak "
    "ones."
)
_SUBMIT_FREELY_TEXT = (
    "You cannot measure the trend yourself, so do not hold back a rule only "
    "because the code you see has few matches. A rejected rule costs "
    "nothing, and its verdict tells you something."
)
_SUBMIT_FREELY = {"function": _SUBMIT_FREELY_TEXT, "line": _SUBMIT_FREELY_TEXT}


# Two sentences #41 added to `brief.md`, approved for level `file` only: the
# level briefs are the brief without them (the brief of 767dc1e).
_FILE_LEVEL_ONLY = (
    " A rule may not depend on how large the file is or on how far down the "
    "file the code sits.",
    " A new rule that reuses the mechanism of an accepted rule with a "
    "different pattern adds little. Look for a different kind of problem "
    "instead.",
)


@pytest.mark.parametrize("level", ["function", "line"])
def test_a_level_brief_is_the_brief_with_its_passages(level: str) -> None:
    """A level's brief is `brief.md` with exactly the issue's passages.

    `brief.md` loses the two sentences approved for level `file` only. Then
    a sentence ends "What we are looking for"; `locality` is gate 2 and the
    later gates move down; a sentence joins the consequences; proposers are
    told every failed gate; preflight's list gains the locality check.
    """
    looking, gate, consequence, preflight = _PASSAGES[level]
    expected = BRIEF.read_text("utf-8")
    for sentence in _FILE_LEVEL_ONLY:
        assert expected.count(sentence) == 1, sentence
        expected = expected.replace(sentence, "")
    for old, new in (
        (_LOOKING_END, f"{_LOOKING_END} {looking}"),
        ("5. `trend`", "6. `trend`"),
        ("4. `support`", "5. `support`"),
        ("3. `clean-ratio`", "4. `clean-ratio`"),
        ("2. `novelty`", f"2. {gate}\n3. `novelty`"),
        (_CONSEQUENCE_ANCHOR, f" {consequence}{_CONSEQUENCE_ANCHOR}"),
        (
            _TOLD,
            "You are told `accepted` or the names of all gates that failed, "
            "and nothing else.",
        ),
        (
            _PREFLIGHT_END,
            "the flagged share at each checkpoint, " + preflight,
        ),
    ):
        assert expected.count(old) == 1, old
        expected = expected.replace(old, new)
    if level in _SUBMIT_FREELY:
        assert expected.count(_HOLD_BACK) == 1
        expected = expected.replace(_HOLD_BACK, _SUBMIT_FREELY[level])

    assert BRIEFS[level].read_text("utf-8") == expected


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


_COPY_RULE = r"""id: auto-copied-literal
language: python
severity: info
message: A string copied from an earlier function drifts; name it once.
rule:
  kind: string
  pattern: $S
  regex: "^[\"'][^\"']{12,}[\"']$"
  inside:
    kind: function_definition
    stopBy: end
    follows:
      stopBy: end
      kind: function_definition
      has: {stopBy: end, pattern: $S}
"""
_PLAIN_RULE = """id: auto-none-equality
language: python
severity: info
message: Compare with None by identity, `is None`.
rule:
  pattern: $A == None
"""
_TRAIN_CODE = """def load(path):
    if path == None:
        raise ValueError("a path is required here")
    return path


def save(path):
    if path == None:
        raise ValueError("a path is required here")
    return path
"""


@pytest.mark.parametrize(
    ("rule", "positive", "negative", "expected"),
    [
        (
            _COPY_RULE,
            'def a():\n    return "a long shared text"\n\n\n'
            'def b():\n    return "a long shared text"\n',
            'def a():\n    return "a long shared text"\n',
            "train/mvvault/: 0 of 1 matches survive (0.00%), 0 extra",
        ),
        (
            _PLAIN_RULE,
            "flag = x == None\n",
            "flag = x is None\n",
            "train/mvvault/: 2 of 2 matches survive (100.00%), 0 extra",
        ),
    ],
    ids=["copy", "plain"],
)
def test_preflight_measures_locality_with_the_real_ast_grep(  # noqa: PLR0913 - the case and fixtures
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    rule: str,
    positive: str,
    negative: str,
    expected: str,
) -> None:
    """On real code the report shows what the gate will see at level function."""
    monkeypatch.delenv("SCB_CHECK_EXTRA_SLOP_RULES", raising=False)
    monkeypatch.setattr("scb_check.pipeline.run_sg", FakeSg())
    monkeypatch.setattr(
        "autoresearch.proposers.preflight.configure_logging", lambda _: None
    )
    root = tmp_path / "sandbox"
    checkpoint = root / "train" / "mvvault" / "glm" / "checkpoint_1"
    checkpoint.mkdir(parents=True)
    (checkpoint / "m.py").write_text(_TRAIN_CODE, encoding="utf-8")
    (root / "clean" / "nox" / "nox").mkdir(parents=True)
    (root / "clean" / "nox" / "nox" / "__init__.py").write_text("ok = 1\n")
    (root / "accepted").mkdir()
    folder = root / "outbox" / "1"
    for kind, text in (("positive", positive), ("negative", negative)):
        (folder / kind).mkdir(parents=True)
        for index in range(2):
            (folder / kind / f"{kind[0]}{index}.py").write_text(text)
    (folder / "rule.yml").write_text(rule, encoding="utf-8")
    config = tmp_path / "scb-check.toml"
    config.write_text("exclude = []\n", encoding="utf-8")
    monkeypatch.setenv("PREFLIGHT_ROOT", str(root))
    monkeypatch.setenv("PREFLIGHT_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("PREFLIGHT_CONFIG", str(config))
    monkeypatch.chdir(root)
    text = PRESETS["function"].read_text("utf-8")

    assert main(["--prepare", "--settings-text", text]) == 0
    assert main(["outbox/1"]) == 0

    report_text = capsys.readouterr().out
    assert "format: passes" in report_text
    assert expected in report_text
