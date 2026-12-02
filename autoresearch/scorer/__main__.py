"""Run the scorer CLI: `uv run python -m autoresearch.scorer --help`."""

from autoresearch.scorer.cli import app
from autoresearch.scorer.experiment_cli import register

register(app)
app()
