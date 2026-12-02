"""Parity of the scorer with reports written by `scb-check report`."""

from pathlib import Path

import pytest
from scorer_support import Bench
from scorer_support import code
from scorer_support import trend_bench
from typer.testing import CliRunner

from autoresearch.scorer.cli import app as scorer_app
from autoresearch.scorer.parity import parity
from autoresearch.scorer.store import build
from scb_check.cli import main as scb_check_app


def _report(bench: Bench, manifest: Path, *options: str) -> Path:
    output = bench.root / f"{manifest.stem}.html"
    result = CliRunner().invoke(
        scb_check_app,
        [
            "report",
            "--manifest",
            str(manifest),
            "--config",
            str(bench.config),
            "--output",
            str(output),
            "--jobs",
            "1",
            *options,
        ],
    )
    assert result.exit_code == 0, result.output
    return output


@pytest.mark.usefixtures("fakes")
def test_reports_of_every_manifest_pass_parity(bench: Bench) -> None:
    """Reports of every manifest pass parity."""
    manifests = trend_bench(bench)
    build(bench.store, manifests, bench.config, jobs=1)
    reports = tuple(
        _report(bench, manifest, "--include-all") for manifest in manifests
    )

    result = parity(bench.store, reports)

    assert result["ok"], result
    assert [
        (item["manifest"], item["snapshots"]) for item in result["reports"]
    ] == [
        ("first", 6),
        ("second", 2),
    ]


@pytest.mark.usefixtures("fakes")
def test_parity_names_the_snapshot_that_differs_from_the_store(
    bench: Bench,
) -> None:
    """Parity names the snapshot that differs from the store."""
    first, _ = trend_bench(bench)
    build(bench.store, (first,), bench.config, jobs=1)
    changed = bench.root / "snapshots" / "first-beta-2"
    (changed / "m.py").write_text(code(rule_a=9), encoding="utf-8")
    report = _report(bench, first, "--include-all")

    result = parity(bench.store, (report,))

    assert not result["ok"]
    failures = result["reports"][0]["failures"]
    assert any(str(changed) in failure for failure in failures), failures
    assert any("ast_grep_flagged_loc" in failure for failure in failures)
    unchanged = bench.root / "snapshots" / "first-beta-1"
    assert not any(f"{unchanged} " in failure for failure in failures)


@pytest.mark.usefixtures("fakes")
def test_parity_rejects_reports_made_with_suppressed_findings(
    bench: Bench,
) -> None:
    """Parity rejects reports made with suppressed findings."""
    first, _ = trend_bench(bench)
    build(bench.store, (first,), bench.config, jobs=1)

    result = parity(bench.store, (_report(bench, first),))

    assert not result["ok"]
    assert any(
        failure.startswith("provenance include_all")
        for failure in result["reports"][0]["failures"]
    )


@pytest.mark.usefixtures("fakes")
def test_parity_command_exits_nonzero_on_failure(bench: Bench) -> None:
    """Parity command exits nonzero on failure."""
    first, second = trend_bench(bench)
    build(bench.store, (first,), bench.config, jobs=1)
    other = _report(bench, second, "--include-all")

    result = CliRunner().invoke(
        scorer_app, ["parity", "--store", str(bench.store), str(other)]
    )

    assert result.exit_code == 1
    assert "match no stored manifest" in result.output
