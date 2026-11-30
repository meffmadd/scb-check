"""The final evaluation, its success criterion and the test lock."""

from pathlib import Path

import pytest
from experiment_support import Experiment
from experiment_support import Run
from experiment_support import build_experiment
from experiment_support import falling_on_test

from autoresearch.scorer.commands import score
from autoresearch.scorer.ledger import FinalLockError
from autoresearch.scorer.roles import open_role
from autoresearch.scorer.state import ExperimentState
from autoresearch.scorer.store import StoreLockedError


def _accept_good(run: Run) -> None:
    run.add("good", "auto-good")
    assert run.round()["verdicts"] == {"good": "accepted"}


def _fresh(tmp_path: Path, experiment: Experiment) -> Run:
    return Run(experiment, ExperimentState(tmp_path / "state"), tmp_path / "c")


def test_a_rising_rule_absent_from_clean_code_succeeds(run: Run) -> None:
    """A rising rule absent from clean code succeeds."""
    _accept_good(run)

    result = run.final()

    assert result["success"] == {
        "interval_above_zero": True,
        "rate_ratio_met": True,
        "success": True,
    }
    auto = result["auto"]
    assert auto["mean_tau"] == pytest.approx(1.0)
    assert set(auto["intervals"]) == {"0.9", "0.95"}
    assert auto["clean_rate"] == 0.0
    assert result["replication_share"] == 1.0
    (row,) = result["rules"]
    assert row["rule_id"] == "auto-good"
    # t1 to t3 share their three contents, so 1 + 2 + 3 distinct lines.
    assert (row["series_fired"], row["lines_flagged"]) == (3, 6)
    assert row["own_tau_validation"] == pytest.approx(1.0)
    assert row["own_tau_test"] == pytest.approx(1.0)
    assert "hit:auto-good" in row["example"]
    assert result["auto_vs_native"]["b"] == "native"
    assert result["native_plus_auto_vs_native"]["a"] == "native+auto"
    assert Path(result["report"]).is_file()


@pytest.mark.usefixtures("fakes")
def test_a_rule_falling_on_test_fails_on_the_interval(tmp_path: Path) -> None:
    """A rule falling on test fails on the interval."""
    run = _fresh(
        tmp_path, build_experiment(tmp_path / "x", test_counts=falling_on_test)
    )
    _accept_good(run)

    result = run.final()

    assert result["success"] == {
        "interval_above_zero": False,
        "rate_ratio_met": True,
        "success": False,
    }
    assert result["replication_share"] == 0.0


@pytest.mark.usefixtures("fakes")
def test_a_rule_common_in_final_clean_code_fails_on_the_ratio(
    tmp_path: Path,
) -> None:
    """A rule common in final clean code fails on the ratio."""
    flagged = "".join(
        f"f{i} = {i}" + ("  # hit:auto-good\n" if i % 2 else "\n")
        for i in range(50)
    )
    run = _fresh(
        tmp_path, build_experiment(tmp_path / "x", final_clean=flagged)
    )
    _accept_good(run)

    result = run.final()

    assert result["success"] == {
        "interval_above_zero": True,
        "rate_ratio_met": False,
        "success": False,
    }
    assert result["auto"]["clean_rate"] == pytest.approx(0.5)


def test_a_second_final_run_is_refused(run: Run) -> None:
    """A second final run is refused."""
    _accept_good(run)
    run.final()

    with pytest.raises(FinalLockError):
        run.final()
    assert len(run.records("final")) == 1


def test_a_round_after_the_final_run_is_refused(run: Run) -> None:
    """A round after the final run is refused."""
    _accept_good(run)
    run.final()
    run.add("other", "auto-other")

    with pytest.raises(FinalLockError):
        run.round()


def test_an_interrupted_final_run_still_spends_the_test_block(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupted final run still spends the test block."""
    _accept_good(run)

    def crash(*_: object) -> None:
        raise RuntimeError

    monkeypatch.setattr("autoresearch.scorer.final._evaluate", crash)
    with pytest.raises(RuntimeError):
        run.final()
    monkeypatch.undo()

    with pytest.raises(FinalLockError):
        run.final()


def test_a_final_run_without_accepted_rules_is_refused_before_the_lock(
    run: Run,
) -> None:
    """A final run without accepted rules is refused before the lock."""
    with pytest.raises(ValueError, match="no accepted"):
        run.final()

    assert run.state.ledger.final_started() is False


@pytest.mark.parametrize("role", ["test", "final"])
def test_held_out_stores_cannot_be_scored_outside_the_final_command(
    run: Run, role: str
) -> None:
    """Held-out stores cannot be scored outside the final command."""
    layout = run.experiment.layout

    with pytest.raises(StoreLockedError):
        score(layout.store(role), "native")
    with pytest.raises(StoreLockedError):
        open_role(layout, role)


def test_validation_and_gate_stores_hold_only_their_roles(run: Run) -> None:
    """Validation and gate stores hold only their roles."""
    layout = run.experiment.layout

    validation = open_role(layout, "validation")
    gate = open_role(layout, "gate")

    assert sorted({s.name for s in validation.series}) == [
        "v1",
        "v2",
        "v3",
        "v4",
    ]
    assert sorted(s.key for s in validation.series if s.name == "v1") == [
        "ds:v1",
        "glm:v1",
    ]
    assert sorted(s.name for s in gate.series) == ["big", "small"]
