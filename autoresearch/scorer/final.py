"""The final evaluation: the frozen auto set, scored once on held-out data.

This is the only code that opens the locked `test` and `final` stores. It
refuses to run when the ledger already holds a final record, checks every
precondition (thresholds, split and stores as bound by the state's first
record, stores fresh, ast-grep working, accepted rules matching the ledger,
a non-empty set), then marks the `test` and `final` stores as used
and appends a `final-start` record before scoring anything, so that even an
interrupted run spends the test block. The mark lives in the stores, so no
later final evaluation can score them again, whatever its state directory.
It ends with a `final` record holding every number below.

Success, fixed in advance (`[final]` in the configuration), means both:

- the auto set's flat-adjusted mean τ on the test block has a bootstrap
  interval (problems resampled, `confidence`) that lies above zero;
- its mean per-problem rate on test is at least `clean_ratio` times its mean
  per-project rate on the final clean projects (a clean rate of zero passes).

Reported without affecting success: the interval at `reported_confidence`,
auto against native, native plus auto against native, a per-rule table, and
the share of accepted rules whose own mean τ over the test series where
they fire is positive.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from autoresearch.scorer.astgrep import require_ast_grep
from autoresearch.scorer.binding import current_binding
from autoresearch.scorer.binding import require_binding
from autoresearch.scorer.bootstrap import Interval
from autoresearch.scorer.bootstrap import difference_interval
from autoresearch.scorer.bootstrap import resample_weights
from autoresearch.scorer.gates import own_trend
from autoresearch.scorer.rates import clean_mean_rate
from autoresearch.scorer.rates import line_count
from autoresearch.scorer.rates import mean_rate
from autoresearch.scorer.rates import passes_ratio
from autoresearch.scorer.rates import ratio
from autoresearch.scorer.rates import rule_lines
from autoresearch.scorer.rates import union_lines
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.roles import open_role
from autoresearch.scorer.scoring import Evaluation
from autoresearch.scorer.scoring import RuleSet
from autoresearch.scorer.scoring import evaluate
from autoresearch.scorer.settings import Settings
from autoresearch.scorer.settings import settings_record
from autoresearch.scorer.splits import DEFAULT_SPLIT_FILE
from autoresearch.scorer.state import AcceptedRule
from autoresearch.scorer.state import ExperimentState
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.store import claim_for_final
from autoresearch.scorer.store import load_corpus
from autoresearch.scorer.store import write_bytes
from autoresearch.scorer.store import write_json

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray


def run_final(
    layout: DataLayout,
    state: ExperimentState,
    settings: Settings,
    split_file: Path = DEFAULT_SPLIT_FILE,
) -> dict[str, Any]:
    """Score the frozen auto set once on test and the final clean projects."""
    with state.exclusive("final evaluation"):
        return _run_final(layout, state, settings, split_file)


def _run_final(
    layout: DataLayout,
    state: ExperimentState,
    settings: Settings,
    split_file: Path,
) -> dict[str, Any]:
    ledger = state.ledger
    ledger.refuse_after_final("final evaluation")
    binding = current_binding(layout, settings, split_file)
    require_binding(ledger.records(), binding)
    state.recover()
    accepted = state.accepted_rules()
    if not accepted:
        raise ValueError("no accepted auto rules; nothing to evaluate")
    validation = open_role(layout, "validation")
    test = load_corpus(layout.store("test"), unlock=True)
    clean = load_corpus(layout.store("final"), unlock=True)
    require_ast_grep(test.store.canary_dir)
    clean_mean_rate(clean, {})
    started = _now()
    claim_for_final(
        (test.store.root, clean.store.root),
        {"state": str(state.root.resolve()), "time": started},
    )
    ledger.append(
        [
            {
                "kind": "final-start",
                "time": started,
                "accepted": sorted(rule.digest for rule in accepted),
                **binding,
                "seed": settings.seed,
            }
        ]
    )
    result = _evaluate(accepted, validation, test, clean, settings)
    ledger.append(
        [
            {
                "kind": "final",
                "time": _now(),
                **binding,
                "seed": settings.seed,
                **result,
            }
        ]
    )
    state.final_dir.mkdir(parents=True, exist_ok=True)
    write_json(state.final_dir / "final.json", result)
    write_bytes(
        state.final_dir / "final.md", final_markdown(result).encode("utf-8")
    )
    return {**result, "report": str(state.final_dir / "final.md")}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _evaluate(
    accepted: Sequence[AcceptedRule],
    validation: Corpus,
    test: Corpus,
    clean: Corpus,
    settings: Settings,
) -> dict[str, Any]:
    files = tuple(rule.rule_file for rule in accepted)
    native = frozenset(test.native_rule_ids)
    auto = evaluate(test, RuleSet(candidates=files, label="auto"), test.series)
    native_eval = evaluate(test, RuleSet(native, label="native"), test.series)
    both = evaluate(
        test, RuleSet(native, files, label="native+auto"), test.series
    )
    weights = resample_weights(
        [series.name for series in test.series],
        resamples=settings.resamples,
        seed=settings.seed,
    )
    zero = [None if c is None else 0.0 for c in auto.contributions]
    intervals = {
        level: difference_interval(
            weights,
            auto.contributions,
            zero,
            seed=settings.seed,
            confidence=level,
        )
        for level in (
            settings.final_confidence,
            settings.final_reported_confidence,
        )
    }
    test_lines = union_lines(rule_lines(test, file) for file in files)
    clean_lines = union_lines(rule_lines(clean, file) for file in files)
    bench_rate = mean_rate(test, test_lines)
    clean_rate = clean_mean_rate(clean, clean_lines)
    success_interval = intervals[settings.final_confidence]
    interval_ok = success_interval.low is not None and success_interval.low > 0
    ratio_ok = passes_ratio(bench_rate, clean_rate, settings.final_clean_ratio)
    rules = [
        _rule_row(rule, validation, test, clean, settings) for rule in accepted
    ]
    replicated = sum(
        row["own_tau_test"] is not None and row["own_tau_test"] > 0
        for row in rules
    )
    return {
        "accepted": [rule.rule_id for rule in accepted],
        "settings": settings_record(settings),
        "auto": {
            "mean_tau": auto.summary.flat_adjusted_mean,
            "series": auto.summary.series,
            "intervals": {
                str(level): _interval(interval)
                for level, interval in intervals.items()
            },
            "test_rate": bench_rate,
            "clean_rate": clean_rate,
            "rate_ratio": ratio(bench_rate, clean_rate),
        },
        "success": {
            "interval_above_zero": interval_ok,
            "rate_ratio_met": ratio_ok,
            "success": interval_ok and ratio_ok,
        },
        "auto_vs_native": _comparison(auto, native_eval, weights, settings),
        "native_plus_auto_vs_native": _comparison(
            both, native_eval, weights, settings
        ),
        "rules": rules,
        "replication_share": replicated / len(rules),
    }


def _interval(interval: Interval) -> dict[str, Any]:
    return {
        key: value
        for key, value in asdict(interval).items()
        if key in {"low", "high", "share_positive", "resamples", "confidence"}
    }


def _comparison(
    a: Evaluation,
    b: Evaluation,
    weights: NDArray[np.float64],
    settings: Settings,
) -> dict[str, Any]:
    mean_a = a.summary.flat_adjusted_mean
    mean_b = b.summary.flat_adjusted_mean
    return {
        "a": a.rule_set.label,
        "b": b.rule_set.label,
        "mean_a": mean_a,
        "mean_b": mean_b,
        "difference": None
        if mean_a is None or mean_b is None
        else mean_a - mean_b,
        "interval": _interval(
            difference_interval(
                weights,
                a.contributions,
                b.contributions,
                seed=settings.seed,
                confidence=settings.final_reported_confidence,
            )
        ),
    }


def _rule_row(
    rule: AcceptedRule,
    validation: Corpus,
    test: Corpus,
    clean: Corpus,
    settings: Settings,
) -> dict[str, Any]:
    files = (rule.rule_file,)
    lines = rule_lines(test, rule.rule_file)
    on_test = own_trend(test, files, settings)
    bench = mean_rate(test, lines)
    clean_rate = clean_mean_rate(clean, rule_lines(clean, rule.rule_file))
    return {
        "rule_id": rule.rule_id,
        "lines_flagged": line_count(lines),
        "series_fired": on_test.series_fired,
        "own_tau_validation": own_trend(validation, files, settings).mean_tau,
        "own_tau_test": on_test.mean_tau,
        "test_rate": bench,
        "clean_rate": clean_rate,
        "clean_ratio": ratio(bench, clean_rate),
        "example": _example(test, lines),
    }


def _example(corpus: Corpus, lines: dict[str, frozenset[int]]) -> str | None:
    """One flagged line: `series step path:line: text`, first in sorted order."""
    for series in corpus.series:
        for step, path in zip(
            _steps(corpus, series.manifest), series.paths, strict=True
        ):
            if path is None:
                continue
            for relative, cid in corpus.snapshots[path].files:
                if found := lines.get(cid):
                    line = min(found)
                    text = corpus.store.content_path(cid).read_text("utf-8")
                    source = text.splitlines()[line - 1].strip()
                    return (
                        f"{series.key} step {step} {relative}:{line}: {source}"
                    )
    return None


def _steps(corpus: Corpus, manifest: str) -> tuple[str, ...]:
    return next(m.steps for m in corpus.manifests if m.name == manifest)


def final_markdown(result: dict[str, Any]) -> str:
    """The final result as Markdown."""
    auto = result["auto"]
    verdict = "SUCCESS" if result["success"]["success"] else "FAILURE"
    lines = [
        "# Final evaluation of the auto rule set",
        "",
        f"**{verdict}**: interval above zero "
        f"{result['success']['interval_above_zero']}, rate ratio met "
        f"{result['success']['rate_ratio_met']}.",
        "",
        f"- Accepted rules: {len(result['accepted'])}",
        f"- Mean τ on test: {_num(auto['mean_tau'])} over {auto['series']} series",
    ]
    lines.extend(
        f"- {float(level):.0%} interval: [{_num(item['low'])}, {_num(item['high'])}]"
        for level, item in auto["intervals"].items()
    )
    lines += [
        f"- Test rate {_num(auto['test_rate'])}, final clean rate "
        f"{_num(auto['clean_rate'])}, ratio {_num(auto['rate_ratio'])}",
    ]
    for key in ("auto_vs_native", "native_plus_auto_vs_native"):
        item = result[key]
        lines.append(
            f"- {item['a']} - {item['b']}: {_num(item['difference'])} "
            f"[{_num(item['interval']['low'])}, {_num(item['interval']['high'])}]"
        )
    lines += [
        f"- Replication share (own τ on test > 0): "
        f"{_num(result['replication_share'])}",
        "",
        "| Rule | Lines | Series | Own τ validation | Own τ test | Clean ratio | Example |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    lines.extend(
        f"| `{row['rule_id']}` | {row['lines_flagged']} | {row['series_fired']} "
        f"| {_num(row['own_tau_validation'])} | {_num(row['own_tau_test'])} "
        f"| {_num(row['clean_ratio'])} | `{row['example'] or ''}` |"
        for row in result["rules"]
    )
    return "\n".join(lines) + "\n"


def _num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"
