"""Check the scorer against a report written by `scb-check report --include-all`.

Snapshots and provenance come from scb-check's public reader
`read_report_data`. The report's own trend statistics (per-series τ and the
summary) are not exposed by that reader, so they are read from the same
embedded JSON payload.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import asdict
from importlib import metadata
from pathlib import Path
from typing import Any

from autoresearch.scorer.manifests import Manifest
from autoresearch.scorer.scoring import Evaluation
from autoresearch.scorer.scoring import RuleSet
from autoresearch.scorer.scoring import evaluate
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.store import load_corpus
from scb_check.reporting.plot import read_report_data

METRIC = "verbosity.ast_grep_score"
_TOLERANCE = 1e-12
_PAYLOAD = re.compile(
    r'<script id="report-data" type="application/json">(.*?)</script>',
    flags=re.DOTALL,
)


def parity(store_dir: Path, reports: Sequence[Path]) -> dict[str, Any]:
    """Compare every report with the scorer's full native rule set.

    Each report is matched to the stored manifest with the same series names
    and snapshot paths. Checks `total_loc`, `ast_grep_flagged_loc` and
    `ast_grep_score` per snapshot, τ per series and the summary per manifest,
    plus the report's provenance. Every failure names what differs.
    """
    corpus = load_corpus(store_dir)
    full = evaluate(
        corpus,
        RuleSet(frozenset(corpus.native_rule_ids), (), "native"),
        corpus.series,
    )
    results = [_check(corpus, full, report) for report in reports]
    return {
        "ok": all(not result["failures"] for result in results),
        "reports": results,
    }


def _check(corpus: Corpus, full: Evaluation, report: Path) -> dict[str, Any]:
    html = report.read_text("utf-8")
    # Churn is pairwise and not part of the scorer's parity check.
    provenance, snapshots, _churn = read_report_data(html)
    payload = _payload(html)
    runs = payload["runs"]
    manifest = _matching_manifest(corpus.manifests, runs)
    if manifest is None:
        return {
            "report": str(report),
            "manifest": None,
            "failures": ["report series and paths match no stored manifest"],
        }
    locations = {
        path: f"series {series.name!r} step {step!r}"
        for series in manifest.series
        for step, path in zip(manifest.steps, series.paths, strict=True)
        if path is not None
    }
    checked = dict(snapshots)
    report_summary = payload["summaries"][METRIC]
    scorer_summary = asdict(full.manifest_summaries()[manifest.name])
    failures = [
        *_provenance_failures(corpus, asdict(provenance)),
        *(
            failure
            for path, values in checked.items()
            for failure in _snapshot_failures(
                full, path, values, locations.get(path, "")
            )
        ),
        *_series_failures(full, manifest, runs),
        *(
            f"summary {field}: report {report_summary.get(field)!r} scorer {value!r}"
            for field, value in scorer_summary.items()
            if not _same(report_summary.get(field), value)
        ),
    ]
    return {
        "report": str(report),
        "manifest": manifest.name,
        "failures": failures,
        "snapshots": len(checked),
        "series": len(runs),
        "summary": {"report": report_summary, "scorer": scorer_summary},
    }


def _series_failures(
    full: Evaluation, manifest: Manifest, runs: Sequence[Mapping[str, Any]]
) -> list[str]:
    ours = {
        item.series.name: item.trend.tau
        for item in full.series
        if item.series.manifest == manifest.name
    }
    failures = []
    for run in runs:
        theirs = next(
            item for item in run["series"] if item["metric"] == METRIC
        )
        if not _same(theirs["tau"], ours[run["name"]]):
            failures.append(
                f"series {run['name']!r}: tau report {theirs['tau']!r} "
                f"scorer {ours[run['name']]!r}"
            )
    return failures


def _payload(html: str) -> dict[str, Any]:
    match = _PAYLOAD.search(html)
    if match is None:
        raise ValueError("no embedded report data")
    return json.loads(match[1])


def _matching_manifest(
    manifests: Sequence[Manifest], runs: Sequence[Mapping[str, Any]]
) -> Manifest | None:
    declared = [(run["name"], run["paths"]) for run in runs]
    return next(
        (
            manifest
            for manifest in manifests
            if declared
            == [
                (
                    series.name,
                    [None if p is None else str(p) for p in series.paths],
                )
                for series in manifest.series
            ]
        ),
        None,
    )


def _provenance_failures(
    corpus: Corpus, provenance: Mapping[str, object]
) -> list[str]:
    expected = {
        "include_all": True,
        "disable_sg": False,
        "config_sha256": corpus.identity.config_sha256,
        "scb_check_version": metadata.version("scb-check"),
    }
    return [
        f"provenance {field}: report {provenance.get(field)!r} expected {value!r}"
        for field, value in expected.items()
        if provenance.get(field) != value
    ]


def _snapshot_failures(
    full: Evaluation, path: Path, values: Mapping[str, Any], location: str
) -> list[str]:
    name = f"snapshot {path} ({location})" if location else f"snapshot {path}"
    ours = full.snapshots.get(path)
    if ours is None:
        return [f"{name}: not in the scorer's manifests"]
    verbosity = values["verbosity"]
    expected = {
        "total_loc": ours.total_loc,
        "ast_grep_flagged_loc": ours.flagged_loc,
        "ast_grep_score": ours.score,
    }
    return [
        f"{name}: {field} report {verbosity.get(field)!r} scorer {value!r}"
        for field, value in expected.items()
        if not _same(verbosity.get(field), value)
    ]


def _same(theirs: object, ours: object) -> bool:
    if isinstance(theirs, int | float) and isinstance(ours, int | float):
        return math.isclose(theirs, ours, rel_tol=0, abs_tol=_TOLERANCE)
    return theirs == ours
