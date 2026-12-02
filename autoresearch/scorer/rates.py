"""Flagged-line rates and line maps over a store.

A line map gives, per content id, the SLOC lines a rule (or rule set) flags.
A rate is flagged SLOC lines over SLOC lines. A problem's rate is computed
over the distinct contents of all its snapshots in all manifests; a clean
project's rate over its files (a clean project is a single-snapshot series,
named after the project, so the same function serves both). A block's or
role's rate is the mean of those per-problem rates, so that no single large
codebase decides it; benchmark problems without SLOC are left out, while a
clean project without SLOC, or a clean store without projects, is an error.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Mapping
from pathlib import Path

from autoresearch.scorer.candidates import candidate_lines
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.store import StoreError

type LineMap = Mapping[str, frozenset[int]]


def content_ids(corpus: Corpus) -> frozenset[str]:
    """Every content id of every snapshot in the store's manifests."""
    return frozenset(corpus.contents)


def problem_contents(corpus: Corpus) -> dict[str, frozenset[str]]:
    """Distinct content ids per problem (series name), over all its snapshots."""
    found: dict[str, set[str]] = {}
    for series in corpus.series:
        ids = found.setdefault(series.name, set())
        for path in series.paths:
            if path is not None:
                ids.update(cid for _, cid in corpus.snapshots[path].files)
    return {name: frozenset(ids) for name, ids in sorted(found.items())}


def rates(corpus: Corpus, lines: LineMap) -> dict[str, float]:
    """Rate per problem; problems without SLOC are left out."""
    result = {}
    for problem, ids in problem_contents(corpus).items():
        sloc = sum(len(corpus.contents[cid].sloc) for cid in ids)
        if sloc:
            flagged = sum(len(lines.get(cid, ())) for cid in ids)
            result[problem] = flagged / sloc
    return result


def clean_rates(corpus: Corpus, lines: LineMap) -> dict[str, float]:
    """Rate per clean project; raises `StoreError` on an empty project or store.

    A clean project without SLOC would otherwise drop out of the mean, and a
    store without any would make every rule pass `clean-ratio`.
    """
    projects = problem_contents(corpus)
    if not projects:
        raise StoreError(f"clean store at {corpus.store.root} has no projects")
    per_project = rates(corpus, lines)
    if empty := sorted(projects.keys() - per_project.keys()):
        raise StoreError(
            f"clean store at {corpus.store.root} has projects without SLOC: "
            f"{empty!r}"
        )
    return per_project


def clean_mean_rate(corpus: Corpus, lines: LineMap) -> float:
    """Mean of the per-project rates; raises on an empty project or store."""
    per_project = clean_rates(corpus, lines)
    return sum(per_project.values()) / len(per_project)


def mean_rate(corpus: Corpus, lines: LineMap) -> float | None:
    """Mean of the per-problem rates, `None` when no problem has SLOC."""
    per_problem = rates(corpus, lines)
    return sum(per_problem.values()) / len(per_problem) if per_problem else None


def rule_lines(corpus: Corpus, rule_file: Path) -> dict[str, frozenset[int]]:
    """Lines one candidate rule file flags on every content of the store."""
    return dict(candidate_lines(corpus, rule_file, content_ids(corpus)))


def native_lines(corpus: Corpus) -> dict[str, frozenset[int]]:
    """Lines any native rule flags, per content."""
    return {
        cid: lines
        for cid, record in corpus.contents.items()
        if (lines := frozenset().union(*record.rules.values()))
    }


def union_lines(maps: Iterable[LineMap]) -> dict[str, frozenset[int]]:
    """Per content, the union of the maps' lines."""
    result: dict[str, frozenset[int]] = {}
    for lines in maps:
        for cid, found in lines.items():
            result[cid] = result.get(cid, frozenset()) | found
    return result


def line_count(lines: LineMap) -> int:
    """Flagged lines summed over contents."""
    return sum(len(found) for found in lines.values())


def ratio(bench: float | None, clean: float | None) -> float | None:
    """Benchmark rate over clean rate; `None` when undefined (clean rate 0)."""
    if bench is None or not clean:
        return None
    return bench / clean


def passes_ratio(
    bench: float | None, clean: float | None, minimum: float
) -> bool:
    """Whether `bench >= minimum * clean`; a clean rate of zero passes."""
    return (bench or 0.0) >= minimum * (clean or 0.0)
