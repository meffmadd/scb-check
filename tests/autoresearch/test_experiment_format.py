"""The candidate format contract, the thresholds file and per-problem rates."""

import tomllib
from dataclasses import replace
from pathlib import Path

import pytest
from experiment_support import candidate
from scorer_support import RULE_A
from scorer_support import Bench
from scorer_support import code

from autoresearch.scorer.rates import mean_rate
from autoresearch.scorer.rates import native_lines
from autoresearch.scorer.settings import DEFAULT_CONFIG
from autoresearch.scorer.settings import PRESETS
from autoresearch.scorer.settings import load_settings
from autoresearch.scorer.state import ExperimentState
from autoresearch.scorer.store import build
from autoresearch.scorer.store import load_corpus
from autoresearch.scorer.submissions import format_problems
from autoresearch.scorer.submissions import read_submission


def _problems(folder: Path) -> tuple[str, ...]:
    return format_problems(
        read_submission(folder),
        max_rule_lines=30,
        min_positive=2,
        min_negative=2,
    )


@pytest.mark.usefixtures("fakes")
def test_a_well_formed_candidate_has_no_problems(tmp_path: Path) -> None:
    """A well-formed candidate has no problems."""
    assert _problems(candidate(tmp_path, "ok", "auto-ok")) == ()


@pytest.mark.usefixtures("fakes")
@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"rule_id": "plain-id"}, "must start with 'auto-'"),
        ({"positives": 1}, "at least 2 positive"),
        ({"negatives": 0}, "at least 2 negative"),
        ({"positive_text": "x = 1\n"}, "positive fixture p0.py has no match"),
        (
            {"negative_text": "x = 1  # hit:auto-x\n"},
            "negative fixture n0.py has a match",
        ),
        ({"extra": "files:\n  - 'a/*.py'\n"}, "path globs are not supported"),
        ({"extra": "severity: error\n"}, "severity must be one of"),
        ({"extra": "\n" * 30}, "longer than 30 lines"),
        (
            {
                "extra": "---\nid: auto-y\nlanguage: python\nrule:\n  pattern: y\n"
            },
            "exactly one rule",
        ),
    ],
)
def test_a_malformed_candidate_names_its_problem(
    tmp_path: Path, options: dict[str, object], expected: str
) -> None:
    """A malformed candidate names its problem."""
    rule_id = str(options.pop("rule_id", "auto-x"))
    folder = candidate(tmp_path, "c", rule_id, **options)  # ty: ignore[invalid-argument-type]

    assert any(expected in problem for problem in _problems(folder))


@pytest.mark.usefixtures("fakes")
@pytest.mark.parametrize(
    "text", ["", "---\n", "# nothing\n", "id: [unclosed\n"]
)
def test_a_rule_file_without_a_usable_rule_is_malformed(
    tmp_path: Path, text: str
) -> None:
    """A rule file without a usable rule is malformed."""
    folder = candidate(tmp_path, "c", "auto-x")
    (folder / "rule.yml").write_text(text, encoding="utf-8")

    assert _problems(folder)


@pytest.mark.usefixtures("fakes")
def test_a_rule_rejected_by_ast_grep_is_malformed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rule rejected by ast-grep is malformed."""
    folder = candidate(tmp_path, "c", "auto-x")
    monkeypatch.setattr("autoresearch.scorer.astgrep.run_sg", lambda *_: ())

    assert _problems(folder) == ("ast-grep rejected the rule",)


@pytest.mark.usefixtures("fakes")
def test_a_missing_rule_file_is_malformed(tmp_path: Path) -> None:
    """A missing rule file is malformed."""
    folder = candidate(tmp_path, "c", "auto-x")
    (folder / "rule.yml").unlink()

    assert _problems(folder) == ("missing or unreadable rule.yml",)


def test_the_committed_thresholds_are_the_agreed_defaults() -> None:
    """The committed thresholds are the agreed defaults."""
    settings = load_settings(DEFAULT_CONFIG)

    assert (
        settings.novelty_share,
        settings.clean_ratio,
        settings.min_series,
        settings.trend_share,
        settings.max_rule_lines,
        settings.min_positive,
        settings.min_negative,
        settings.final_confidence,
        settings.final_reported_confidence,
        settings.final_clean_ratio,
    ) == (0.5, 2.0, 5, 0.9, 30, 2, 2, 0.9, 0.95, 2.0)


def test_a_thresholds_file_with_a_missing_or_unknown_key_is_an_error(
    tmp_path: Path,
) -> None:
    """A thresholds file with a missing or unknown key is an error."""
    text = DEFAULT_CONFIG.read_text("utf-8")
    missing = tmp_path / "missing.toml"
    missing.write_text(text.replace("min_series = 5\n", ""), "utf-8")
    unknown = tmp_path / "unknown.toml"
    unknown.write_text(text + "\n[extra]\nx = 1\n", "utf-8")

    with pytest.raises(ValueError, match="min_series"):
        load_settings(missing)
    with pytest.raises(ValueError, match="unknown sections"):
        load_settings(unknown)


def test_the_settings_digest_follows_the_file(tmp_path: Path) -> None:
    """The settings digest follows the file."""
    changed = tmp_path / "changed.toml"
    changed.write_text(
        DEFAULT_CONFIG.read_text("utf-8").replace("seed = 0", "seed = 1"),
        "utf-8",
    )

    assert load_settings(changed).sha256 != load_settings(DEFAULT_CONFIG).sha256
    assert load_settings(changed).seed == 1


@pytest.mark.usefixtures("fakes")
def test_a_rate_is_the_mean_over_problems_of_distinct_contents(
    bench: Bench,
) -> None:
    """A rate is the mean over problems of distinct contents."""
    small = code(rule_a=5, total=10)
    manifest = bench.manifest(
        "run",
        ["1", "2"],
        {
            # Two snapshots with the same content count once.
            "small": {
                "1": bench.snapshot("small-1", {"m.py": small}),
                "2": bench.snapshot("small-2", {"m.py": small}),
            },
            "large": {
                "1": bench.snapshot("large-1", {"m.py": code(total=100)})
            },
        },
    )
    other = bench.manifest(
        "other",
        ["1"],
        {"small": {"1": bench.snapshot("small-o", {"m.py": code(total=10)})}},
    )
    build(bench.store, (manifest, other), bench.config, jobs=1)
    corpus = load_corpus(bench.store)

    # small: 5 flagged of 20 distinct SLOC lines (both manifests), large: 0.
    # Pooled lines would give 5 / 120.
    assert mean_rate(corpus, native_lines(corpus)) == pytest.approx(0.125)
    assert RULE_A in corpus.native_rule_ids


@pytest.mark.usefixtures("fakes")
@pytest.mark.parametrize(
    "rule_id",
    [
        "auto-x/y",
        "auto-../../../escaped",
        "auto-Good",
        "auto-snake_case",
        "auto--double",
        "auto-trailing-",
        "auto-dot.ted",
        "auto-",
    ],
)
def test_an_unsafe_rule_id_is_malformed(tmp_path: Path, rule_id: str) -> None:
    """An unsafe rule id is malformed."""
    folder = candidate(tmp_path, "c", "auto-x")
    rule = folder / "rule.yml"
    rule.write_text(
        rule.read_text("utf-8").replace("id: auto-x", f"id: '{rule_id}'"),
        encoding="utf-8",
    )

    assert any("rule id" in problem for problem in _problems(folder))


@pytest.mark.usefixtures("fakes")
def test_a_taken_rule_id_is_matched_without_regard_to_case(
    tmp_path: Path,
) -> None:
    """A taken rule id is matched without regard to case."""
    folder = candidate(tmp_path, "c", "auto-good")

    problems = format_problems(
        read_submission(folder),
        max_rule_lines=30,
        min_positive=2,
        min_negative=2,
        taken_ids=("AUTO-GOOD",),
    )

    assert problems == ("rule id 'auto-good' is already used",)


def test_an_unsafe_rule_id_is_never_used_as_a_folder(tmp_path: Path) -> None:
    """An unsafe rule id is never used as a folder."""
    folder = candidate(tmp_path / "c", "c", "auto-x")
    state = ExperimentState(tmp_path / "state")

    with pytest.raises(ValueError, match="safe folder name"):
        state.stage_accepted(
            replace(read_submission(folder), rule_id="auto-../../escaped")
        )

    assert sorted(p.name for p in tmp_path.iterdir()) == ["c"]


def test_the_presets_are_config_toml_plus_a_locality_table() -> None:
    """Outside `[locality]` the three settings files are equal, byte for byte."""
    base = DEFAULT_CONFIG.read_text("utf-8")

    assert load_settings(DEFAULT_CONFIG).level == "file"
    assert "[locality]" not in base
    for level, path in PRESETS.items():
        text = path.read_text("utf-8")
        assert text.startswith(base)
        assert tomllib.loads(text.removeprefix(base)) == {
            "verdicts": {"all_failed_gates": True},
            "locality": {
                "level": level,
                "min_survival": 0.95,
                "max_extra": 0.05,
                "max_match_lines": 1,
            },
        }
        settings = load_settings(path)
        assert settings.level == level
        assert settings.locality is not None
        assert settings.all_failed_gates is True
    assert load_settings(DEFAULT_CONFIG).all_failed_gates is False


def test_all_failed_gates_must_be_true_or_false(tmp_path: Path) -> None:
    """The `[verdicts]` switch takes a boolean and nothing else."""
    text = PRESETS["function"].read_text("utf-8")
    path = tmp_path / "config.toml"
    path.write_text(
        text.replace("all_failed_gates = true", "all_failed_gates = 1")
    )

    with pytest.raises(
        ValueError, match="all_failed_gates must be true or false"
    ):
        load_settings(path)


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ('level = "file"\n', "leave the table out"),
        ('level = "module"\n', "level must be one of"),
        ("extra = 1\n", "unknown keys in \\[locality\\]"),
        ("min_survival = 0\n", "min_survival must lie"),
        ("max_match_lines = 0\n", "max_match_lines must be at least 1"),
        ("max_match_lines = 1.5\n", "must be an integer"),
    ],
)
def test_a_malformed_locality_table_is_an_error(
    tmp_path: Path, table: str, message: str
) -> None:
    """Every key of `[locality]` is checked; the table is the file's last."""
    key = table.split(" ", 1)[0]
    lines = [
        line
        for line in PRESETS["line"].read_text("utf-8").splitlines()
        if not line.startswith(f"{key} = ")
    ]
    path = tmp_path / "config.toml"
    path.write_text("\n".join([*lines, table]), "utf-8")

    with pytest.raises(ValueError, match=message):
        load_settings(path)
