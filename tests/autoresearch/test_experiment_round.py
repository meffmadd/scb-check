"""Round evaluation: gates, their order, merging, resubmission and the ledger."""

import json
import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from experiment_support import Run
from experiment_support import build_experiment
from experiment_support import candidate
from experiment_support import write_settings
from scorer_support import RULE_A
from scorer_support import Fakes

from autoresearch.scorer.binding import BindingError
from autoresearch.scorer.ledger import ACCEPTED
from autoresearch.scorer.ledger import Ledger
from autoresearch.scorer.roles import ROLES
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.rounds import run_round
from autoresearch.scorer.settings import Settings
from autoresearch.scorer.settings import settings_record
from autoresearch.scorer.state import ExperimentState
from autoresearch.scorer.state import StateBusyError
from autoresearch.scorer.store import StoreError
from scb_check.models import AstGrepHit


@pytest.mark.parametrize(
    ("rule_id", "options", "expected"),
    [
        ("auto-good", {}, ACCEPTED),
        ("auto-good", {"positives": 1}, "format"),
        ("auto-copycat", {}, "novelty"),
        ("auto-common", {}, "clean-ratio"),
        ("auto-rare", {}, "support"),
        ("auto-falling", {}, "trend"),
    ],
)
def test_a_candidate_built_to_fail_one_gate_gets_that_gates_name(
    run: Run, rule_id: str, options: dict[str, int], expected: str
) -> None:
    """A candidate built to fail one gate gets that gate's name."""
    run.add("cand", rule_id, **options)

    assert run.round()["verdicts"] == {"cand": expected}


def test_a_candidate_failing_two_gates_gets_the_earlier_one(run: Run) -> None:
    """A candidate failing two gates gets the earlier one."""
    run.add("both", "auto-both")

    result = run.round()

    assert result["verdicts"] == {"both": "novelty"}
    gates = run.records("evaluation")[0]["gates"]
    assert (gates["novelty"]["pass"], gates["trend"]["pass"]) == (False, False)


def test_rates_are_means_over_problems_and_projects(run: Run) -> None:
    """Rates are means over problems and projects."""
    run.add("common", "auto-common")

    run.round()

    clean = run.records("evaluation")[0]["gates"]["clean-ratio"]
    # Per project: big 0/400 and small 5/10, so the mean is 0.25. Pooled
    # lines (5/410) would let the rule pass at 2 * 0.0122 < 0.0333.
    assert clean["clean_rates"] == {"big": 0.0, "small": 0.5}
    assert clean["clean_rate"] == pytest.approx(0.25)
    assert clean["validation_rate"] == pytest.approx(6 / 180)
    assert clean["pass"] is False


def test_zero_clean_hits_pass_the_clean_ratio(run: Run) -> None:
    """Zero clean hits pass the clean ratio."""
    run.add("good", "auto-good")

    run.round()

    clean = run.records("evaluation")[0]["gates"]["clean-ratio"]
    assert (clean["clean_rate"], clean["ratio"], clean["pass"]) == (
        0.0,
        None,
        True,
    )


def test_the_stronger_of_two_overlapping_candidates_is_accepted(
    run: Run,
) -> None:
    """The stronger of two overlapping candidates is accepted."""
    run.add("strong", "auto-strong")
    run.add("weak", "auto-weak")

    result = run.round()

    assert result["verdicts"] == {"strong": ACCEPTED, "weak": "novelty"}
    assert result["accepted"] == ["auto-strong"]


def test_the_weaker_candidate_alone_is_accepted(run: Run) -> None:
    """The weaker candidate alone is accepted."""
    run.add("weak", "auto-weak")

    assert run.round()["verdicts"] == {"weak": ACCEPTED}


def test_novelty_counts_rules_accepted_in_earlier_rounds(run: Run) -> None:
    """Novelty counts rules accepted in earlier rounds."""
    run.add("strong", "auto-strong")
    run.round()
    shutil.rmtree(run.candidates)
    run.add("weak", "auto-weak")

    assert run.round()["verdicts"] == {"weak": "novelty"}


def test_candidates_flagging_identical_lines_share_one_evaluation(
    run: Run,
) -> None:
    """Candidates flagging identical lines share one evaluation."""
    run.add("twin-a", "auto-twin-a")
    run.add("twin-b", "auto-twin-b")

    result = run.round()

    assert result["verdicts"] == {"twin-a": ACCEPTED, "twin-b": ACCEPTED}
    evaluations = run.records("evaluation")
    assert len(evaluations) == 1
    assert evaluations[0]["candidates"] == ["twin-a", "twin-b"]
    assert len(evaluations[0]["digests"]) == 2
    assert len(result["accepted"]) == 1
    assert result["evaluated_total"] == 2


def test_identical_rule_contents_are_evaluated_once(run: Run) -> None:
    """Identical rule contents are evaluated once."""
    run.add("first", "auto-good")
    run.add("second", "auto-good")

    result = run.round()

    assert result["verdicts"] == {"first": ACCEPTED, "second": ACCEPTED}
    assert len(run.records("evaluation")) == 1
    assert result["evaluated_total"] == 1


@pytest.mark.parametrize(
    ("rule_id", "expected"),
    [("auto-falling", "trend"), ("auto-good", ACCEPTED)],
)
def test_a_resubmitted_rule_gets_its_recorded_verdict_without_evaluation(
    run: Run, rule_id: str, expected: str
) -> None:
    """A resubmitted rule gets its recorded verdict without evaluation."""
    run.add("original", rule_id)
    run.round()
    shutil.rmtree(run.candidates)
    run.add("again", rule_id)

    result = run.round()

    assert result["verdicts"] == {"again": expected}
    assert result["answered_from_ledger"] == ["again"]
    assert result["evaluated_this_round"] == 0
    assert result["evaluated_total"] == 1
    assert len(run.records("evaluation")) == 1
    assert len(run.records("round")) == 2


def test_rejection_is_final_even_when_the_rule_would_now_pass(
    run: Run,
) -> None:
    """Rejection is final even when the rule would now pass."""
    run.add("weak", "auto-weak")
    run.add("strong", "auto-strong")
    run.round()
    # Novelty rejected `weak`; resubmitting it alone, where it would pass,
    # still returns the recorded verdict.
    shutil.rmtree(run.candidates)
    run.add("weak", "auto-weak")

    assert run.round()["verdicts"] == {"weak": "novelty"}


def test_a_format_failure_is_recorded_but_not_evaluated(run: Run) -> None:
    """A format failure is recorded but not evaluated."""
    run.add("broken", "auto-good", negatives=0)

    result = run.round()

    assert result["verdicts"] == {"broken": "format"}
    assert result["evaluated_total"] == 0
    assert run.records("evaluation") == []
    (record,) = run.records("format")
    assert record["candidates"] == ["broken"]
    assert any("negative" in problem for problem in record["problems"])


def test_the_same_inputs_give_the_same_verdicts_and_ledger_values(
    run: Run, tmp_path: Path
) -> None:
    """The same inputs give the same verdicts and ledger values."""
    names = [
        ("good", "auto-good"),
        ("weak", "auto-weak"),
        ("strong", "auto-strong"),
        ("falling", "auto-falling"),
        ("twin-a", "auto-twin-a"),
        ("twin-b", "auto-twin-b"),
        ("rare", "auto-rare"),
    ]
    for name, rule_id in names:
        run.add(name, rule_id)
    other = Run(
        run.experiment,
        ExperimentState(tmp_path / "other-state"),
        tmp_path / "other-candidates",
    )
    for name, rule_id in reversed(names):
        candidate(other.candidates, name, rule_id)

    first, second = run.round(), other.round()

    assert first["verdicts"] == second["verdicts"]

    def without_time(state: ExperimentState) -> list[dict[str, object]]:
        return [
            {key: value for key, value in record.items() if key != "time"}
            for record in state.ledger.records()
        ]

    assert without_time(run.state) == without_time(other.state)


def test_verdict_files_hold_names_and_verdicts_only(run: Run) -> None:
    """Verdict files hold names and verdicts only."""
    for name, rule_id in (
        ("good", "auto-good"),
        ("falling", "auto-falling"),
        ("copycat", "auto-copycat"),
    ):
        run.add(name, rule_id)
    run.add("broken", "auto-rare", positives=0)

    result = run.round()

    text = Path(result["verdict_file"]).read_text("utf-8")
    assert re.search(r"\d", text) is None
    assert json.loads(text) == [
        {"candidate": "broken", "verdict": "format"},
        {"candidate": "copycat", "verdict": "novelty"},
        {"candidate": "falling", "verdict": "trend"},
        {"candidate": "good", "verdict": ACCEPTED},
    ]


def test_every_evaluation_records_all_gate_values_settings_and_seed(
    run: Run,
) -> None:
    """Every evaluation records all gate values, settings and seed."""
    run.add("falling", "auto-falling")

    run.round()

    (record,) = run.records("evaluation")
    assert set(record["gates"]) == {
        "novelty",
        "clean-ratio",
        "support",
        "trend",
    }
    assert record["gates"]["support"]["series_fired"] == 5
    assert record["gates"]["trend"]["mean_tau"] == pytest.approx(-1.0)
    assert record["gates"]["trend"]["share_positive"] == 0.0
    assert record["config_sha256"] == run.experiment.settings.sha256
    assert record["seed"] == run.experiment.settings.seed
    assert record["verdict"] == "trend"


def test_accepted_rules_are_kept_with_their_fixtures(run: Run) -> None:
    """Accepted rules are kept with their fixtures."""
    run.add("good", "auto-good")

    run.round()

    (rule,) = run.state.accepted_rules()
    assert rule.rule_id == "auto-good"
    assert len(list((rule.folder / "positive").glob("*.py"))) == 2
    assert len(list((rule.folder / "negative").glob("*.py"))) == 2


def test_a_rule_id_shared_by_two_new_rules_fails_format(run: Run) -> None:
    """A rule id shared by two new rules fails format."""
    run.add("one", "auto-good")
    run.add("two", "auto-good", extra="note: a different rule text\n")

    assert run.round()["verdicts"] == {"one": "format", "two": "format"}


def test_a_native_rule_id_cannot_be_reused(run: Run) -> None:
    """A native rule id cannot be reused."""
    run.add("native", RULE_A)

    assert run.round()["verdicts"] == {"native": "format"}


class _Interrupted(BaseException):
    """Stands in for a kill or Ctrl-C."""


def _interrupted_round(run: Run, *, after_commit: bool) -> None:
    """Run a round that is killed just before or just after its commit."""
    original = Ledger.append

    def append(self: Ledger, records: list[dict[str, object]]) -> None:
        if after_commit:
            original(self, records)
        raise _Interrupted

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Ledger, "append", append)
        with pytest.raises(_Interrupted):
            run.round()


def test_a_round_interrupted_before_its_commit_leaves_nothing(
    run: Run,
) -> None:
    """A round interrupted before its commit leaves nothing."""
    run.add("good", "auto-good")
    _interrupted_round(run, after_commit=False)

    result = run.round()

    assert result["round"] == 1
    assert result["verdicts"] == {"good": ACCEPTED}
    assert result["answered_from_ledger"] == []
    assert [rule.rule_id for rule in run.state.accepted_rules()] == [
        "auto-good"
    ]
    assert sorted(p.name for p in run.state.rules_dir.iterdir()) == [
        "auto-good"
    ]


def test_a_round_interrupted_after_its_commit_is_completed_by_the_next(
    run: Run,
) -> None:
    """A round interrupted after its commit is completed by the next."""
    run.add("good", "auto-good")
    _interrupted_round(run, after_commit=True)
    shutil.rmtree(run.candidates)
    run.add("other", "auto-other")

    result = run.round()

    assert result["round"] == 2
    assert result["verdicts"] == {"other": ACCEPTED}
    assert result["accepted"] == ["auto-good", "auto-other"]
    first = json.loads(run.state.verdict_file(1).read_text("utf-8"))
    assert first == [{"candidate": "good", "verdict": ACCEPTED}]
    assert sorted(p.name for p in run.state.rules_dir.iterdir()) == [
        "auto-good",
        "auto-other",
    ]


def test_rules_flagging_no_validation_line_are_evaluated_apart(
    run: Run,
) -> None:
    """Rules flagging no validation line are evaluated apart."""
    run.add("nowhere", "auto-nowhere")
    run.add("clean", "auto-clean-only")

    result = run.round()

    assert result["verdicts"] == {"clean": "clean-ratio", "nowhere": "support"}
    assert len(run.records("evaluation")) == 2


@pytest.mark.parametrize("broken_name", ["a-broken", "z-broken"])
def test_each_folder_of_one_rule_content_is_format_checked(
    run: Run, broken_name: str
) -> None:
    """Each folder of one rule content is format checked."""
    run.add("m-good", "auto-good")
    run.add(broken_name, "auto-good", negatives=1)

    result = run.round()

    assert result["verdicts"] == {"m-good": ACCEPTED, broken_name: "format"}
    (record,) = run.records("format")
    assert record["candidates"] == [broken_name]


def test_a_format_rejection_of_the_rule_file_is_final(run: Run) -> None:
    """A format rejection of the rule file is final."""
    run.add("loud", "auto-good", extra="severity: error\n")
    run.round()
    shutil.rmtree(run.candidates)
    run.add("loud-again", "auto-good", extra="severity: error\n")

    result = run.round()

    assert result["verdicts"] == {"loud-again": "format"}
    assert result["answered_from_ledger"] == ["loud-again"]
    assert result["evaluated_total"] == 0
    (record,) = run.records("format")
    assert record["final"] is True


@pytest.mark.parametrize(
    "first",
    [
        {"negatives": 1},
        {"positive_text": "x = 1\n"},
    ],
)
def test_a_format_rejection_of_the_fixtures_is_not_final(
    run: Run, first: dict[str, object]
) -> None:
    """A format rejection of the fixtures is not final."""
    run.add("draft", "auto-good", **first)
    run.round()
    shutil.rmtree(run.candidates)
    run.add("fixed", "auto-good")

    result = run.round()

    assert result["verdicts"] == {"fixed": ACCEPTED}
    assert result["answered_from_ledger"] == []
    assert run.records("format")[0]["final"] is False


def test_a_format_rejection_for_a_shared_id_is_not_final(run: Run) -> None:
    """A format rejection for a shared id is not final."""
    run.add("one", "auto-good")
    run.add("two", "auto-good", extra="note: a different rule text\n")
    run.round()
    shutil.rmtree(run.candidates)
    run.add("one", "auto-good")

    assert run.round()["verdicts"] == {"one": ACCEPTED}


@pytest.mark.usefixtures("fakes")
def test_a_clean_project_without_code_stops_the_round(tmp_path: Path) -> None:
    """A clean project without code stops the round."""
    experiment = build_experiment(tmp_path / "x", gate_extra="# nothing\n")
    hollow = Run(experiment, ExperimentState(tmp_path / "s"), tmp_path / "c")
    hollow.add("common", "auto-common")

    with pytest.raises(StoreError, match="without SLOC"):
        hollow.round()
    assert hollow.state.ledger.records() == ()


def test_every_record_carries_the_binding(run: Run) -> None:
    """Every record carries the binding."""
    run.add("good", "auto-good")
    run.add("broken", "auto-other", positives=0)

    run.round()

    records = run.state.ledger.records()
    assert {r["kind"] for r in records} == {"format", "evaluation", "round"}
    for record in records:
        assert record["config_sha256"] == run.experiment.settings.sha256
        assert len(record["split_sha256"]) == 64
        assert sorted(record["stores_sha256"]) == sorted(ROLES)


@pytest.mark.parametrize("change", ["settings", "split", "store"])
def test_a_round_refuses_changed_thresholds_split_or_stores(
    run: Run, tmp_path: Path, change: str
) -> None:
    """A round refuses changed thresholds, split or stores."""
    run.add("good", "auto-good")
    run.round()
    experiment = run.experiment
    settings = experiment.settings
    split_file = experiment.split_file
    if change == "settings":
        settings = write_settings(tmp_path / "c.toml", bootstrap__seed=7)
    elif change == "split":
        split_file = tmp_path / "splits.toml"
        split_file.write_bytes(experiment.split_file.read_bytes() + b"\n")
    else:
        # Another validation store at the same place (a copy of the data).
        data = tmp_path / "data"
        shutil.copytree(experiment.layout.root, data)
        record = next((data / "stores" / "validation" / "snapshots").iterdir())
        record.write_text(record.read_text("utf-8") + " ", "utf-8")
        experiment = replace(experiment, layout=DataLayout(data))

    with pytest.raises(BindingError):
        run_round(
            run.candidates, experiment.layout, run.state, settings, split_file
        )
    assert len(run.records("round")) == 1


def test_a_rule_that_breaks_ast_grep_on_round_data_is_rejected_as_format(
    run: Run, fakes: Fakes
) -> None:
    """A rule that breaks ast-grep on round data is rejected as format."""

    def crashes_on_store_files(
        files: tuple[Path, ...], rules_path: Path
    ) -> tuple[AstGrepHit, ...]:
        if "auto-crashy" in rules_path.read_text("utf-8") and any(
            file.parent.name == "contents" for file in files
        ):
            return ()
        return fakes.scorer(files, rules_path)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "autoresearch.scorer.astgrep.run_sg", crashes_on_store_files
        )
        run.add("crashy", "auto-crashy")
        run.add("good", "auto-good")

        result = run.round()

    assert result["verdicts"] == {"crashy": "format", "good": ACCEPTED}
    (record,) = run.records("format")
    assert record["final"] is True


def test_a_round_does_not_start_while_another_holds_the_state(
    run: Run,
) -> None:
    """A round does not start while another holds the state."""
    run.add("good", "auto-good")

    with run.state.exclusive("test"), pytest.raises(StateBusyError):
        run.round()
    assert run.state.ledger.records() == ()


@pytest.mark.parametrize("link", ["rule", "fixture", "folder"])
def test_a_candidate_with_a_symbolic_link_is_rejected_as_format(
    run: Run, tmp_path: Path, link: str
) -> None:
    """A candidate with a symbolic link is rejected as format."""
    outside = candidate(tmp_path / "outside", "real", "auto-good")
    if link == "folder":
        run.candidates.mkdir()
        (run.candidates / "linked").symlink_to(outside)
    else:
        folder = run.add("linked", "auto-good")
        target = folder / ("rule.yml" if link == "rule" else "positive/p0.py")
        source = outside / ("rule.yml" if link == "rule" else "positive/p0.py")
        target.unlink()
        target.symlink_to(source)

    result = run.round()

    assert result["verdicts"] == {"linked": "format"}
    assert not run.state.rules_dir.exists()


# What the code at 767dc1e (before the locality gate) writes at level `file`,
# fixed by running that commit's round on this module's experiment. The base
# branch (`autoresearch`, #41) keeps that scorer unchanged. Level `file` must
# keep writing exactly these shapes, so the base's code can read a state the
# new code continued.
_COMMON_767DC1E = {
    "config_sha256",
    "kind",
    "round",
    "seed",
    "split_sha256",
    "stores_sha256",
    "time",
}
_RECORDS_767DC1E = {
    "evaluation": _COMMON_767DC1E
    | {
        "candidates",
        "digest",
        "digests",
        "gates",
        "order",
        "rule_id",
        "verdict",
    },
    "format": _COMMON_767DC1E
    | {"candidates", "digest", "final", "problems", "verdict"},
    "round": _COMMON_767DC1E
    | {"accepted_total", "answered_from_ledger", "evaluated_total", "verdicts"},
}
_GATES_767DC1E = {
    "clean-ratio": {
        "clean_lines",
        "clean_rate",
        "clean_rates",
        "pass",
        "ratio",
        "validation_rate",
    },
    "novelty": {"flagged_lines", "novel_lines", "pass", "share"},
    "support": {"pass", "series_fired"},
    "trend": {
        "interval_confidence",
        "interval_high",
        "interval_low",
        "mean_tau",
        "pass",
        "resamples",
        "series_fired",
        "share_positive",
    },
}
_SETTINGS_767DC1E = {
    "clean_ratio",
    "final_clean_ratio",
    "final_confidence",
    "final_reported_confidence",
    "max_rule_lines",
    "min_negative",
    "min_positive",
    "min_series",
    "novelty_share",
    "resamples",
    "seed",
    "sha256",
    "trend_share",
}


def test_level_file_writes_what_the_code_before_the_gate_wrote(
    run: Run,
) -> None:
    """Ledger, verdict file, result and settings record keep 767dc1e's shapes."""
    run.add("good", "auto-good")
    run.add("fall", "auto-falling")
    run.add("bad", "auto-x", negatives=1)

    result = run.round()

    for record in run.state.ledger.records():
        assert set(record) == _RECORDS_767DC1E[record["kind"]]
        if record["kind"] == "evaluation":
            gates = {
                gate: set(values) for gate, values in record["gates"].items()
            }
            assert gates == _GATES_767DC1E
    assert json.loads(Path(result["verdict_file"]).read_text("utf-8")) == [
        {"candidate": "bad", "verdict": "format"},
        {"candidate": "fall", "verdict": "trend"},
        {"candidate": "good", "verdict": ACCEPTED},
    ]
    assert result["verdicts"] == {
        "bad": "format",
        "fall": "trend",
        "good": ACCEPTED,
    }
    assert set(settings_record(run.experiment.settings)) == _SETTINGS_767DC1E


def _restricted(root: Path) -> Settings:
    return write_settings(
        root / "config.function.toml",
        locality={
            "level": "function",
            "min_survival": 0.95,
            "max_extra": 0.05,
            "max_match_lines": 1,
        },
        all_failed_gates=True,
    )


def test_with_all_failed_gates_a_proposer_learns_every_failed_gate(
    run: Run, tmp_path: Path
) -> None:
    """The verdict lists every failed gate in gate order; the ledger keeps the first."""
    settings = _restricted(tmp_path)
    run.add("both", "auto-both")
    run.add("good", "auto-good")

    result = run.round(settings)

    assert result["verdicts"] == {
        "both": "novelty, trend",
        "good": ACCEPTED,
    }
    assert re.search(r"\d", json.dumps(result["verdicts"])) is None
    (record,) = [
        r for r in run.records("evaluation") if r["candidates"] == ["both"]
    ]
    assert record["verdict"] == "novelty"
    assert record["failed_gates"] == ["novelty", "trend"]
    entries = json.loads(Path(result["verdict_file"]).read_text("utf-8"))
    both = next(entry for entry in entries if entry["candidate"] == "both")
    assert (both["verdict"], both["failed_gates"]) == (
        "novelty",
        ["novelty", "trend"],
    )


def test_a_resubmission_learns_every_failed_gate_too(
    run: Run, tmp_path: Path
) -> None:
    """A rule answered from the ledger gets the same list."""
    settings = _restricted(tmp_path)
    run.add("both", "auto-both")
    run.round(settings)
    shutil.rmtree(run.candidates)
    run.add("again", "auto-both")
    run.add("broken", "auto-rare", positives=0)

    result = run.round(settings)

    assert result["verdicts"] == {"again": "novelty, trend", "broken": "format"}
    assert result["answered_from_ledger"] == ["again"]
