"""Fixtures for the autoresearch scorer tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from scorer_support import Bench
from scorer_support import FakeSg
from scorer_support import Fakes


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
