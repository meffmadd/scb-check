"""Paired comparison, the problem bootstrap, and the native-rule ablation."""

import csv
from pathlib import Path

import pytest
from scorer_support import RULE_A
from scorer_support import RULE_B
from scorer_support import Bench
from scorer_support import Fakes
from scorer_support import code
from scorer_support import trend_bench

from autoresearch.scorer.bootstrap import paired_bootstrap
from autoresearch.scorer.commands import BootstrapSettings
from autoresearch.scorer.commands import ablate
from autoresearch.scorer.commands import compare
from autoresearch.scorer.store import build
from autoresearch.scorer.store import native_rule_ids


@pytest.fixture
def trend_store(bench: Bench, fakes: Fakes) -> Path:  # noqa: ARG001 - activates the fake
    """A store built from the trend benchmark."""
    build(bench.store, trend_bench(bench), bench.config, jobs=1)
    return bench.store


def test_identical_rule_sets_differ_by_exactly_zero(trend_store: Path) -> None:
    """Identical rule sets differ by exactly zero."""
    result = compare(trend_store, "native", f"{RULE_B},native")

    assert result["difference"] == 0.0
    bootstrap = result["bootstrap"]
    assert (bootstrap["low"], bootstrap["high"]) == (0.0, 0.0)
    assert bootstrap["share_positive"] == 0.0


def test_comparison_reports_both_summaries_and_their_difference(
    trend_store: Path,
) -> None:
    """Comparison reports both summaries and their difference."""
    result = compare(trend_store, RULE_A, RULE_B)

    assert result["a"]["summary"]["flat_adjusted_mean"] == pytest.approx(1.0)
    assert result["b"]["summary"]["flat_adjusted_mean"] == pytest.approx(-2 / 3)
    assert result["difference"] == pytest.approx(5 / 3)
    assert result["bootstrap"]["share_positive"] == 1.0
    assert result["bootstrap"]["low"] > 0


def test_fixed_seed_gives_a_fixed_interval(trend_store: Path) -> None:
    """Fixed seed gives a fixed interval."""
    settings = BootstrapSettings(resamples=300, seed=7, confidence=0.9)

    first = compare(
        trend_store, "native", f"native,-{RULE_A}", settings=settings
    )
    again = compare(
        trend_store, "native", f"native,-{RULE_A}", settings=settings
    )

    assert first["bootstrap"] == again["bootstrap"]
    assert first["bootstrap"]["seed"] == 7
    assert first["bootstrap"]["resamples"] == 300


def test_series_of_one_problem_are_always_resampled_together() -> None:
    """Series of one problem are always resampled together."""
    # Within problem p the per-series differences cancel (+1, -1); q has none.
    # Resampling p's series independently would give nonzero differences.
    interval = paired_bootstrap(
        ["p", "p", "q"],
        [1.0, 0.0, 0.5],
        [0.0, 1.0, 0.5],
        resamples=500,
        seed=1,
        confidence=0.95,
    )

    assert (interval.low, interval.high, interval.share_positive) == (
        0.0,
        0.0,
        0.0,
    )


def test_bootstrap_resamples_problems_with_replacement() -> None:
    """Bootstrap resamples problems with replacement."""
    interval = paired_bootstrap(
        ["p", "q"],
        [1.0, 0.0],
        [0.0, 0.0],
        resamples=2000,
        seed=3,
        confidence=0.95,
    )

    # Drawing (q, q) gives 0, (p, p) gives 1, mixed draws give 1/2.
    assert (interval.low, interval.high) == (0.0, 1.0)
    assert interval.share_positive == pytest.approx(0.75, abs=0.03)


def test_ablation_table_attributes_trends_to_rules(
    trend_store: Path, bench: Bench
) -> None:
    """Ablation table attributes trends to rules."""
    settings = BootstrapSettings(resamples=200, seed=5)

    result = ablate(trend_store, bench.root / "ablation", settings=settings)

    with Path(str(result["csv"])).open(encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["rule_id"] for row in rows].count(RULE_A) == 1
    assert {row["rule_id"] for row in rows} == set(native_rule_ids())
    assert Path(str(result["markdown"])).is_file()
    by_rule = {row["rule_id"]: row for row in rows}

    rule_a = by_rule[RULE_A]
    assert (int(rule_a["flagged_loc"]), int(rule_a["series_fired"])) == (18, 3)
    assert float(rule_a["solo_tau_all"]) == pytest.approx(1.0)
    assert float(rule_a["solo_tau_fires"]) == pytest.approx(1.0)
    # Full set: flat, rising, flat → 1/3. Without A: falling, flat, falling → -2/3.
    assert float(rule_a["loo_delta"]) == pytest.approx(1.0)

    rule_b = by_rule[RULE_B]
    assert (int(rule_b["flagged_loc"]), int(rule_b["series_fired"])) == (13, 3)
    assert float(rule_b["solo_tau_all"]) == pytest.approx(-2 / 3)
    assert float(rule_b["loo_delta"]) == pytest.approx(-2 / 3)

    silent = next(row for row in rows if row["rule_id"] not in {RULE_A, RULE_B})
    assert (silent["series_fired"], silent["loo_delta"]) == ("0", "0.0")
    assert float(silent["solo_tau_all"]) == 0.0
    assert silent["solo_tau_fires"] == ""

    deltas = [float(row["loo_delta"]) for row in rows]
    assert deltas == sorted(deltas, reverse=True)

    paired = compare(
        trend_store, "native", f"native,-{RULE_A}", settings=settings
    )
    assert float(rule_a["loo_low"]) == paired["bootstrap"]["low"]
    assert float(rule_a["loo_high"]) == paired["bootstrap"]["high"]


@pytest.mark.usefixtures("fakes")
def test_compare_resamples_the_series_of_one_problem_together(
    bench: Bench,
) -> None:
    """Compare resamples the series of one problem together."""

    # In `first`, RULE_A rises and RULE_B falls; in `second` it is the other
    # way round, so A - B is +2 and -2 within problem alpha and cancels
    # in every resample that keeps the two series together.
    def series(name: str, *, rising_a: bool) -> dict[str, str]:
        return {
            str(step): bench.snapshot(
                f"{name}-{step}",
                {
                    "m.py": code(step, 4 - step)
                    if rising_a
                    else code(4 - step, step)
                },
            )
            for step in (1, 2, 3)
        }

    first = bench.manifest(
        "first", ["1", "2", "3"], {"alpha": series("f", rising_a=True)}
    )
    second = bench.manifest(
        "second", ["1", "2", "3"], {"alpha": series("s", rising_a=False)}
    )
    build(bench.store, (first, second), bench.config, jobs=1)

    result = compare(
        bench.store,
        RULE_A,
        RULE_B,
        settings=BootstrapSettings(resamples=200, seed=3, confidence=0.95),
    )

    assert result["difference"] == 0.0
    bootstrap = result["bootstrap"]
    assert (bootstrap["low"], bootstrap["high"]) == (0.0, 0.0)
    assert bootstrap["share_positive"] == 0.0


@pytest.mark.usefixtures("fakes")
def test_ablation_counts_a_snapshot_shared_by_two_series_once(
    bench: Bench,
) -> None:
    """Ablation counts a snapshot shared by two series once."""
    shared = bench.snapshot("shared", {"m.py": code(2)})
    manifest = bench.manifest(
        "run",
        ["1", "2"],
        {
            "alpha": {
                "1": shared,
                "2": bench.snapshot("a2", {"m.py": code(3)}),
            },
            "beta": {"1": shared},
        },
    )
    build(bench.store, (manifest,), bench.config, jobs=1)

    result = ablate(
        bench.store,
        bench.root / "ablation",
        settings=BootstrapSettings(resamples=50),
    )

    with Path(str(result["csv"])).open(encoding="utf-8") as stream:
        rows = {row["rule_id"]: row for row in csv.DictReader(stream)}
    assert rows[RULE_A]["flagged_loc"] == "5"
