"""Scoring rule subsets and candidate rule files."""

import shutil

import pytest
from scorer_support import RULE_A
from scorer_support import RULE_B
from scorer_support import RULE_C
from scorer_support import Bench
from scorer_support import Fakes
from scorer_support import code
from scorer_support import lines
from scorer_support import trend_bench

from autoresearch.scorer.astgrep import AstGrepUnavailableError
from autoresearch.scorer.commands import score
from autoresearch.scorer.store import StoreError
from autoresearch.scorer.store import build


def _overlap_store(bench: Bench) -> None:
    text = lines(
        f"a = 1  # hit:{RULE_A} hit:{RULE_B}",
        f"b = 2  # hit:{RULE_A}",
        f"c = 3  # hit:{RULE_B}",
        f"d = [  # hit:{RULE_C}+2",
        "",
        "]",
        "e = 5",
    )
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": text})}}
    )
    build(bench.store, (manifest,), bench.config, jobs=1, role="validation")


def _flagged(bench: Bench, spec: str) -> int:
    return score(bench.store, spec)["series"][0]["flagged_loc"][0]


@pytest.mark.usefixtures("fakes")
def test_overlapping_rules_count_lines_once(bench: Bench) -> None:
    """Overlapping rules count lines once."""
    _overlap_store(bench)

    assert _flagged(bench, f"{RULE_A},{RULE_B}") == 3
    assert _flagged(bench, RULE_A) == 2
    assert _flagged(bench, RULE_B) == 2
    # The span covers a blank line, which is not SLOC.
    assert _flagged(bench, RULE_C) == 2
    assert _flagged(bench, "native") == 5
    assert _flagged(bench, "none") == 0


@pytest.mark.usefixtures("fakes")
def test_removing_a_rule_removes_only_lines_no_other_rule_covers(
    bench: Bench,
) -> None:
    """Removing a rule removes only lines no other rule covers."""
    _overlap_store(bench)

    assert _flagged(bench, f"native,-{RULE_B}") == 4
    assert _flagged(bench, f"native,-{RULE_A}") == 4
    assert _flagged(bench, f"native,-{RULE_A},-{RULE_B}") == 2


@pytest.mark.usefixtures("fakes")
def test_candidate_scores_exactly_like_the_same_native_rule(
    bench: Bench,
) -> None:
    """Candidate scores exactly like the same native rule."""
    build(
        bench.store, trend_bench(bench), bench.config, jobs=1, role="validation"
    )
    candidate = bench.candidate("cand", RULE_A)

    assert score(bench.store, str(candidate)) == score(bench.store, RULE_A) | {
        "rule_set": str(candidate)
    }


@pytest.mark.usefixtures("fakes")
def test_candidates_combine_with_native_rules_and_each_other(
    bench: Bench,
) -> None:
    """Candidates combine with native rules and each other."""
    _overlap_store(bench)
    cand_a = bench.candidate("cand_a", RULE_A)
    cand_b = bench.candidate("cand_b", RULE_B)

    assert _flagged(bench, f"{RULE_A},{cand_b}") == 3
    assert _flagged(bench, f"{cand_a},{cand_b}") == 3
    assert _flagged(bench, f"{RULE_C},{cand_a}") == 4
    # A candidate hit spanning a blank line counts SLOC lines only.
    assert _flagged(bench, str(bench.candidate("cand_c", RULE_C))) == 2


@pytest.mark.usefixtures("fakes")
def test_new_candidate_rule_is_scored_alone(bench: Bench) -> None:
    """New candidate rule is scored alone."""
    text = lines("x = 1  # hit:auto-new", "y = 2", f"z = 3  # hit:{RULE_A}")
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": text})}}
    )
    build(bench.store, (manifest,), bench.config, jobs=1, role="validation")
    candidate = bench.candidate("auto", "auto-new")

    assert _flagged(bench, str(candidate)) == 1
    assert _flagged(bench, f"{candidate},native") == 2


def test_candidate_scans_each_distinct_python_content_once(
    bench: Bench, fakes: Fakes
) -> None:
    """Candidate scans each distinct python content once."""
    shared = code(rule_a=1)
    contents = {
        "s1": {"a.py": shared, "b.py": code(rule_b=1), "c.js": "let c = 1;\n"},
        "s2": {"a.py": shared, "copy.py": shared, "d.py": code(2, 1)},
        "s3": {"a.py": shared},
    }
    manifest = bench.manifest(
        "run",
        ["1", "2", "3"],
        {
            "alpha": {
                str(step): bench.snapshot(name, files)
                for step, (name, files) in enumerate(contents.items(), start=1)
            }
        },
    )
    build(bench.store, (manifest,), bench.config, jobs=1, role="validation")
    cand_a = bench.candidate("cand_a", RULE_A)
    cand_b = bench.candidate("cand_b", RULE_B)

    score(bench.store, str(cand_a))

    assert sorted(fakes.scorer.contents()) == sorted(
        {shared, code(rule_b=1), code(2, 1)}
    )

    score(bench.store, str(cand_b))
    scanned = len(fakes.scorer.scanned)
    score(bench.store, f"{cand_a},{cand_b}")
    score(bench.store, str(cand_a))

    assert len(fakes.scorer.scanned) == scanned


def test_candidate_scan_without_working_ast_grep_raises(
    bench: Bench, fakes: Fakes
) -> None:
    """Candidate scan without working ast grep raises."""
    _overlap_store(bench)
    fakes.scorer.working = False

    with pytest.raises(AstGrepUnavailableError):
        score(bench.store, str(bench.candidate("cand", RULE_A)))


@pytest.mark.usefixtures("fakes")
@pytest.mark.parametrize(
    "text", ["", "  \n\n", "---\n", "---\n---\n", "# only a comment\n"]
)
def test_a_candidate_without_any_rule_is_an_error(
    bench: Bench, text: str
) -> None:
    """A candidate without any rule is an error."""
    _overlap_store(bench)
    candidate = bench.root / "empty.yaml"
    candidate.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match="contains no rule"):
        score(bench.store, str(candidate))


@pytest.mark.usefixtures("fakes")
@pytest.mark.parametrize("key", ["files", "ignores"])
def test_a_candidate_with_path_globs_is_an_error(
    bench: Bench, key: str
) -> None:
    """A candidate with path globs is an error."""
    _overlap_store(bench)
    candidate = bench.candidate("globbed", RULE_A)
    candidate.write_text(
        candidate.read_text("utf-8") + f"{key}:\n  - 'src/**/*.py'\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="path globs are not supported"):
        score(bench.store, str(candidate))


@pytest.mark.usefixtures("fakes")
def test_candidate_scan_with_a_missing_content_copy_raises(
    bench: Bench,
) -> None:
    """Candidate scan with a missing content copy raises."""
    _overlap_store(bench)
    shutil.rmtree(bench.store / "contents")
    candidate = bench.candidate("cand", RULE_A)

    with pytest.raises(StoreError, match="content copies missing"):
        score(bench.store, str(candidate))
    with pytest.raises(StoreError, match="content copies missing"):
        score(bench.store, str(candidate))


@pytest.mark.usefixtures("fakes")
def test_series_subset_restricts_output_and_summary(bench: Bench) -> None:
    """Series subset restricts output and summary."""
    build(
        bench.store, trend_bench(bench), bench.config, jobs=1, role="validation"
    )

    result = score(bench.store, RULE_A, series=("second:alpha", "first:beta"))

    assert [
        (item["manifest"], item["series"]) for item in result["series"]
    ] == [
        ("first", "beta"),
        ("second", "alpha"),
    ]
    assert result["summary"]["series"] == 2
    assert result["summary"]["flat_adjusted_mean"] == pytest.approx(1.0)
    assert result["series"][1]["values"] == [2 / 12, None, 4 / 12]


@pytest.mark.usefixtures("fakes")
def test_unknown_rule_or_series_is_an_error(bench: Bench) -> None:
    """Unknown rule or series is an error."""
    build(
        bench.store, trend_bench(bench), bench.config, jobs=1, role="validation"
    )

    with pytest.raises(ValueError, match="unknown native rule"):
        score(bench.store, "no-such-rule")
    with pytest.raises(ValueError, match="unknown series"):
        score(bench.store, series=("first:gamma",))
