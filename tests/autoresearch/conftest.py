"""Fixtures for the autoresearch scorer tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from experiment_support import Experiment
from experiment_support import Run
from experiment_support import build_experiment
from scorer_support import Bench
from scorer_support import FakeSg
from scorer_support import Fakes

from autoresearch.scorer.state import ExperimentState


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Fakes:
    """Replace ast-grep in scb-check's pipeline and in the scorer."""
    monkeypatch.delenv("SCB_CHECK_EXTRA_SLOP_RULES", raising=False)
    result = Fakes(pipeline=FakeSg(), scorer=FakeSg())
    monkeypatch.setattr("scb_check.pipeline.run_sg", result.pipeline)
    monkeypatch.setattr("autoresearch.scorer.astgrep.run_sg", result.scorer)
    return result


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    """An empty benchmark directory with a config that excludes vendored code."""
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "scb-check.toml"
    config.write_text('exclude = ["**/vendor/**"]\n', encoding="utf-8")
    return Bench(root=tmp_path, config=config, store=tmp_path / "store")


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Experiment:
    """Role stores of the generated experiment, built once per test module."""
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("SCB_CHECK_EXTRA_SLOP_RULES", raising=False)
        patch.setattr("scb_check.pipeline.run_sg", FakeSg())
        patch.setattr("autoresearch.scorer.astgrep.run_sg", FakeSg())
        return build_experiment(tmp_path_factory.mktemp("experiment"))


@pytest.fixture
def run(tmp_path: Path, fakes: Fakes, built: Experiment) -> Run:  # noqa: ARG001 - activates the fake
    """A fresh state and candidates directory over the shared stores."""
    return Run(
        built, ExperimentState(tmp_path / "state"), tmp_path / "candidates"
    )
