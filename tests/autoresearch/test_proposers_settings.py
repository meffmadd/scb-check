"""Proposer settings: sandbox names the OpenShell gateway accepts (#41)."""

from __future__ import annotations

from pathlib import Path

import pytest

from autoresearch.proposers.settings import DEFAULT_PROPOSERS_CONFIG
from autoresearch.proposers.settings import MAX_SANDBOX_NAME
from autoresearch.proposers.settings import load_proposer_settings


def test_the_committed_settings_give_sandbox_names_openshell_accepts(
    tmp_path: Path,
) -> None:
    """Every sandbox name of the committed settings fits the gateway's limit."""
    settings = load_proposer_settings()

    names = [
        *(
            settings.sandbox(tmp_path / "state", name)
            for name in settings.names
        ),
        settings.check_sandbox,
    ]

    assert max(len(name) for name in names) <= MAX_SANDBOX_NAME


def test_a_prefix_that_makes_sandbox_names_too_long_is_refused(
    tmp_path: Path,
) -> None:
    """A prefix whose sandbox names exceed the limit fails at load, by name."""
    text = DEFAULT_PROPOSERS_CONFIG.read_text("utf-8")
    current = f'prefix = "{load_proposer_settings().sandbox_prefix}"'
    assert current in text
    config = tmp_path / "proposers.toml"
    config.write_text(
        text.replace(current, 'prefix = "autoresearch"'), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="prefix is too long"):
        load_proposer_settings(config)
