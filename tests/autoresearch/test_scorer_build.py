"""Building stores: agreement with scb-check, incremental builds, invalidation."""

import fcntl
from importlib import metadata
from pathlib import Path

import pytest
from scorer_support import RULE_A
from scorer_support import RULE_B
from scorer_support import Bench
from scorer_support import Fakes
from scorer_support import code
from scorer_support import lines

from autoresearch.scorer.astgrep import AstGrepUnavailableError
from autoresearch.scorer.commands import score
from autoresearch.scorer.store import StoreError
from autoresearch.scorer.store import build
from scb_check.config import load_config
from scb_check.pipeline import analyze
from scb_check.reporting.score import compute_report


def _mixed_manifest(bench: Bench) -> Path:
    shared = lines("def helper():", f"    return 1  # hit:{RULE_A}")
    first = {
        "pkg/core.py": lines(
            f"x = 1  # hit:{RULE_A} hit:{RULE_B}",
            "",
            f"# hit:{RULE_B} on a comment is not SLOC",
            f"y = [  # hit:{RULE_B}+3",
            "    1,",
            "",
            "]",
        ),
        "pkg/shared.py": shared,
        "pkg/empty.py": "",
        "pkg/broken.py": "def bad(:\n",
        "web/app.js": "const a = 1;\nconst b = 2;\n",
        "vendor/lib.py": f"z = 1  # hit:{RULE_A}\n",
    }
    second = {"pkg/shared.py": shared, "pkg/more.py": code(rule_a=2, rule_b=1)}
    return bench.manifest(
        "mixed",
        ["1", "2", "3"],
        {
            "alpha": {
                "1": bench.snapshot("alpha-1", first),
                "3": bench.snapshot("alpha-3", second),
            },
            "beta": {
                "2": bench.snapshot("beta-2", second | {"extra.py": "e = 1\n"})
            },
        },
    )


@pytest.mark.usefixtures("fakes")
def test_snapshot_values_equal_scb_checks_own_report_computation(
    bench: Bench,
) -> None:
    """Snapshot values equal scb checks own report computation."""
    manifest = _mixed_manifest(bench)
    build(bench.store, (manifest,), bench.config, jobs=1)

    result = score(bench.store, "native")

    config = load_config(bench.config, bench.root)
    snapshots = {
        "alpha": {0: "alpha-1", 2: "alpha-3"},
        "beta": {1: "beta-2"},
    }
    for series in result["series"]:
        for step, name in snapshots[series["series"]].items():
            expected = compute_report(
                analyze(
                    bench.root / "snapshots" / name, config, include_all=True
                )
            )["verbosity"]
            assert series["total_loc"][step] == expected["total_loc"]
            assert (
                series["flagged_loc"][step] == expected["ast_grep_flagged_loc"]
            )
            assert series["values"][step] == expected["ast_grep_score"]
        assert sum(value is None for value in series["values"]) == 3 - len(
            snapshots[series["series"]]
        )


@pytest.mark.usefixtures("fakes")
def test_second_build_analyses_nothing_and_new_snapshots_only_themselves(
    bench: Bench,
) -> None:
    """Second build analyses nothing and new snapshots only themselves."""
    steps = {"1": bench.snapshot("s1", {"m.py": code(1)})}
    manifest = bench.manifest("run", ["1", "2"], {"alpha": steps})

    assert build(bench.store, (manifest,), bench.config, jobs=1).analysed == 1
    assert build(bench.store, (manifest,), bench.config, jobs=1).analysed == 0

    steps["2"] = bench.snapshot("s2", {"m.py": code(2)})
    manifest = bench.manifest("run", ["1", "2"], {"alpha": steps})
    result = build(bench.store, (manifest,), bench.config, jobs=1)

    assert (result.analysed, result.stored, result.reset) == (1, 2, False)
    assert score(bench.store)["series"][0]["flagged_loc"] == [1, 2]


@pytest.mark.usefixtures("fakes")
def test_changed_configuration_makes_store_stale_and_forces_rebuild(
    bench: Bench,
) -> None:
    """Changed configuration makes store stale and forces rebuild."""
    steps = {
        "1": bench.snapshot("s1", {"m.py": code(1), "gen/g.py": code(3)}),
        "2": bench.snapshot("s2", {"m.py": code(2)}),
    }
    manifest = bench.manifest("run", ["1", "2"], {"alpha": steps})
    build(bench.store, (manifest,), bench.config, jobs=1)

    bench.config.write_text('exclude = ["**/gen/**"]\n', encoding="utf-8")

    with pytest.raises(StoreError, match="stale"):
        score(bench.store)
    result = build(bench.store, (manifest,), bench.config, jobs=1)
    assert (result.analysed, result.reset) == (2, True)
    assert score(bench.store)["series"][0]["flagged_loc"] == [1, 2]


def test_build_refuses_to_run_without_working_ast_grep(
    bench: Bench, fakes: Fakes
) -> None:
    """Build refuses to run without working ast grep."""
    fakes.scorer.working = False
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": code(1)})}}
    )

    with pytest.raises(AstGrepUnavailableError):
        build(bench.store, (manifest,), bench.config, jobs=1)
    assert fakes.pipeline.scanned == []


def test_a_build_after_a_failed_ast_grep_check_succeeds(
    bench: Bench, fakes: Fakes
) -> None:
    """A build after a failed ast-grep check succeeds."""
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": code(1)})}}
    )
    fakes.scorer.working = False
    with pytest.raises(AstGrepUnavailableError):
        build(bench.store, (manifest,), bench.config, jobs=1)
    fakes.scorer.working = True

    assert build(bench.store, (manifest,), bench.config, jobs=1).analysed == 1


def test_build_refuses_bundled_rules_that_ast_grep_rejects(
    bench: Bench, fakes: Fakes
) -> None:
    """Build refuses bundled rules that ast-grep rejects."""
    fakes.scorer.rejects = frozenset({RULE_A})
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": code(1)})}}
    )

    with pytest.raises(AstGrepUnavailableError):
        build(bench.store, (manifest,), bench.config, jobs=1)
    assert fakes.pipeline.contents() == []


def test_a_failed_native_scan_stores_nothing_for_that_snapshot(
    bench: Bench, fakes: Fakes
) -> None:
    """A failed native scan stores nothing for that snapshot."""
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": code(1)})}}
    )
    fakes.pipeline.working = False

    with pytest.raises(AstGrepUnavailableError):
        build(bench.store, (manifest,), bench.config, jobs=1)

    with pytest.raises(StoreError, match="snapshot not in store"):
        score(bench.store)
    fakes.pipeline.working = True
    assert build(bench.store, (manifest,), bench.config, jobs=1).analysed == 1
    assert score(bench.store)["series"][0]["flagged_loc"] == [1]


@pytest.mark.usefixtures("fakes")
def test_build_refuses_extra_native_rules(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Build refuses extra native rules."""
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": code(1)})}}
    )
    monkeypatch.setenv(
        "SCB_CHECK_EXTRA_SLOP_RULES", str(bench.candidate("x", "x"))
    )

    with pytest.raises(StoreError, match="SCB_CHECK_EXTRA_SLOP_RULES"):
        build(bench.store, (manifest,), bench.config, jobs=1)


@pytest.mark.usefixtures("fakes")
def test_build_refuses_a_nonempty_directory_that_is_not_a_store(
    bench: Bench,
) -> None:
    """Build refuses a nonempty directory that is not a store."""
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": code(1)})}}
    )
    bench.store.mkdir()
    (bench.store / "keep.txt").write_text("mine", encoding="utf-8")

    with pytest.raises(StoreError, match="not a scorer store"):
        build(bench.store, (manifest,), bench.config, jobs=1)
    assert (bench.store / "keep.txt").is_file()


@pytest.mark.integration
def test_parallel_build_matches_sequential_build(bench: Bench) -> None:
    """Parallel build matches sequential build."""
    # Workers do not see monkeypatches, so this uses the real ast-grep.
    real = lines("def f(xs):", "    return list(map(lambda x: str(x), xs))")
    steps = {
        str(step): bench.snapshot(
            f"s{step}", {"m.py": real * step, "n.py": code()}
        )
        for step in (1, 2, 3)
    }
    manifest = bench.manifest("run", ["1", "2", "3"], {"alpha": steps})

    build(bench.root / "sequential", (manifest,), bench.config, jobs=1)
    build(bench.root / "parallel", (manifest,), bench.config, jobs=2)

    sequential = score(bench.root / "sequential")
    assert score(bench.root / "parallel") == sequential
    assert sequential["series"][0]["flagged_loc"][0] > 0


@pytest.mark.usefixtures("fakes")
def test_a_symlinked_manifest_resolves_paths_against_its_own_directory(
    bench: Bench,
) -> None:
    """A symlinked manifest resolves paths against its own directory."""
    target_dir = bench.root / "elsewhere"
    target_dir.mkdir()
    target = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": code(1)})}}
    ).rename(target_dir / "run.toml")
    link = bench.root / "run.toml"
    link.symlink_to(target)

    build(bench.store, (link,), bench.config, jobs=1)

    assert score(bench.store)["series"][0]["flagged_loc"] == [1]


@pytest.mark.usefixtures("fakes")
def test_a_second_concurrent_build_of_a_store_is_refused(bench: Bench) -> None:
    """A second concurrent build of a store is refused."""
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": code(1)})}}
    )
    build(bench.store, (manifest,), bench.config, jobs=1)
    lock = next(path for path in bench.store.iterdir() if "lock" in path.name)

    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(StoreError, match="another build"):
            build(bench.store, (manifest,), bench.config, jobs=1)
        fcntl.flock(handle, fcntl.LOCK_UN)

    assert build(bench.store, (manifest,), bench.config, jobs=1).analysed == 0


@pytest.mark.usefixtures("fakes")
def test_a_missing_ast_grep_package_is_a_store_error(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing ast-grep package is a store error."""
    manifest = bench.manifest(
        "run", ["1"], {"alpha": {"1": bench.snapshot("s1", {"m.py": code(1)})}}
    )
    real_version = metadata.version

    def version(name: str) -> str:
        if name == "ast-grep-cli":
            raise metadata.PackageNotFoundError(name)
        return real_version(name)

    monkeypatch.setattr("autoresearch.scorer.store.metadata.version", version)

    with pytest.raises(StoreError, match="ast-grep-cli"):
        build(bench.store, (manifest,), bench.config, jobs=1)
