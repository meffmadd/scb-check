from __future__ import annotations

import json
import math
from pathlib import Path
from shutil import copytree
from typing import TYPE_CHECKING, Any, Literal

import pytest
from typer.testing import CliRunner

from scb_check.cli import main
from scb_check.logging import get_logger
from scb_check.models import AstGrepHit

if TYPE_CHECKING:
    from click.testing import Result


def _invoke_diff(trees: tuple[Path, Path], *options: str) -> Result:
    return CliRunner().invoke(
        main,
        ["diff", *(str(tree) for tree in trees), *options],
    )


def _json_diff(trees: tuple[Path, Path], *options: str) -> dict[str, Any]:
    result = _invoke_diff(trees, "--output-format", "json", *options)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _json_check(tree: Path, *options: str) -> dict[str, Any]:
    result = CliRunner().invoke(
        main,
        ["check", str(tree), "--output-format", "json", *options],
    )
    assert result.exit_code in (0, 1), result.output
    return json.loads(result.stdout)


@pytest.fixture
def trees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Create two plain trees with shared config and controlled optional tooling."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "scb_check.pipeline.run_sg", lambda _files, _rules_path: ()
    )
    (tmp_path / "scb-check.toml").write_text("", encoding="utf-8")
    tree_a = tmp_path / "earlier"
    tree_b = tmp_path / "later"
    tree_a.mkdir()
    tree_b.mkdir()
    return tree_a, tree_b


@pytest.mark.parametrize("reverse", [False, True])
def test_module_call_dependency_signed_and_zero_deltas_with_check_parity(
    trees: tuple[Path, Path], *, reverse: bool,
) -> None:
    """One extra directional neighbor adds one incidence, regardless of site count."""
    for tree in trees:
        (tree / "target.py").write_text("def work():\n    return 1\n")
        (tree / "source.py").write_text("from target import work\n")
    (trees[1] / "source.py").write_text("from target import work\nwork()\nwork()\n")
    ordered = trees[::-1] if reverse else trees
    payload = _json_diff(ordered)
    assert payload["before"] == _json_check(ordered[0])
    assert payload["after"] == _json_check(ordered[1])
    assert _json_check(trees[0])["module_call_dependencies"] == {
        "measured_modules": 2, "unavailable_modules": 0,
        "incoming_sum": 0, "incoming_mean": 0.0, "incoming_max": 0,
        "outgoing_sum": 0, "outgoing_mean": 0.0, "outgoing_max": 0,
    }
    sign = -1 if reverse else 1
    assert payload["diff"]["module_call_dependencies"] == {
        "measured_modules": 0, "unavailable_modules": 0,
        "incoming_sum": sign, "incoming_mean": sign * 0.5, "incoming_max": sign,
        "outgoing_sum": sign, "outgoing_mean": sign * 0.5, "outgoing_max": sign,
    }
    assert set(_json_diff((trees[1], trees[1]))["diff"]["module_call_dependencies"].values()) == {0}
    rendered = _invoke_diff(ordered)
    assert rendered.exit_code == 0
    assert "module_call_dependencies.outgoing_sum" in rendered.stdout
    assert f"{sign:+} module-neighbor incidences" in rendered.stdout


@pytest.mark.parametrize("supported", ["neither", "before", "after", "mixed"])
def test_module_call_dependency_unavailable_deltas_preserve_check_parity(
    trees: tuple[Path, Path], supported: Literal["neither", "before", "after", "mixed"],
) -> None:
    """Unsupported extraction stays null, even against measured empty dependencies."""
    for index, tree in enumerate(trees):
        (tree / "sample.ts").write_text("export const value = 1;\n")
        if supported in {"mixed", "before" if index == 0 else "after"}:
            (tree / "empty.py").write_text("")
    payload = _json_diff(trees)
    assert payload["before"] == _json_check(trees[0])
    assert payload["after"] == _json_check(trees[1])
    for side in ("before", "after"):
        group = payload[side]["module_call_dependencies"]
        measured = supported in (side, "mixed")
        assert group == {
            "measured_modules": int(measured), "unavailable_modules": 1,
            "incoming_sum": 0 if measured else None,
            "incoming_mean": 0.0 if measured else None,
            "incoming_max": 0 if measured else None,
            "outgoing_sum": 0 if measured else None,
            "outgoing_mean": 0.0 if measured else None,
            "outgoing_max": 0 if measured else None,
        }
    difference = payload["diff"]["module_call_dependencies"]
    assert difference["incoming_sum"] == (0 if supported == "mixed" else None)
    assert difference["outgoing_sum"] == (0 if supported == "mixed" else None)


def test_diff_compares_full_check_reports(trees: tuple[Path, Path]) -> None:
    """Snapshot values match check; deltas are signed later-minus-earlier values."""
    tree_a, tree_b = trees
    (tree_a / "sample.py").write_text("value = 1\n", encoding="utf-8")
    (tree_b / "sample.py").write_text(
        "value = 2\nother = 3\n", encoding="utf-8"
    )

    payload = _json_diff(trees)

    assert payload.keys() == {"tree_a", "tree_b", "before", "after", "diff", "churn"}
    assert payload["tree_a"] == str(tree_a.resolve())
    assert payload["tree_b"] == str(tree_b.resolve())
    assert payload["before"] == _json_check(tree_a)
    assert payload["after"] == _json_check(tree_b)
    assert payload["diff"] == {
        "verbosity": {
            "score": 0.0,
            "ast_grep_score": 0.0,
            "files_scanned": 0,
            "total_loc": 1,
            "flagged_loc": 0,
            "clone_loc": 0,
            "ast_grep_flagged_loc": 0,
            "structural_rule_loc": 0,
            "structural_rule_findings": 0,
        },
        "erosion": {
            "score": 0.0,
            "total_functions": 0,
            "high_cc_functions": 0,
            "total_mass": 0.0,
            "high_cc_mass": 0.0,
        },
        "cog_erosion": {
            "score": 0.0,
            "total_functions": 0,
            "high_cog_functions": 0,
            "total_cog_mass": 0.0,
            "high_cog_mass": 0.0,
        },
        "syntax": {
            "tree_count": 0,
            "node_count": 5,
            "python.tree_count": 0,
            "python.node_count": 5,
        },
        "cbo": {
            "measured_classes": 0, "unavailable_classes": 0,
            "sum": None, "mean": None, "max": None,
        },
        "rfc": {
            "measured_classes": 0, "unavailable_classes": 0,
            "sum": None, "mean": None, "max": None,
        },
        "mpc": {
            "measured_classes": 0, "unavailable_classes": 0,
            "sum": None, "mean": None, "max": None,
        },
        "callers": {
            "measured_callables": 0, "unavailable_callables": 0,
            "sum": None, "mean": None, "max": None,
            "same_module_sum": None, "cross_module_sum": None,
        },
        "dac": {
            "measured_classes": 0, "unavailable_classes": 0,
            "sum": None, "mean": None, "max": None,
        },
        "cic": {
            "measured_classes": 0, "unavailable_classes": 0,
            "sum": None, "mean": None, "max": None,
        },
        "ric": {
            "measured_pairs": 0, "unavailable_pairs": 0,
            "mean": None, "max": None,
        },
        "ca": {
            "measured_categories": 0, "unavailable_categories": 0,
            "sum": None, "mean": None, "max": None,
        },
        "ce": {
            "measured_categories": 0, "unavailable_categories": 0,
            "sum": None, "mean": None, "max": None,
        },
        "module_call_dependencies": {
            "measured_modules": 0, "unavailable_modules": 0,
            "incoming_sum": 0, "incoming_mean": 0.0, "incoming_max": 0,
            "outgoing_sum": 0, "outgoing_mean": 0.0, "outgoing_max": 0,
        },
    }
    reverse = _json_diff((tree_b, tree_a))
    assert reverse["before"] == payload["after"]
    assert reverse["after"] == payload["before"]
    assert reverse["diff"]["verbosity"]["total_loc"] == -1
    assert reverse["diff"]["syntax"]["node_count"] == -5


@pytest.mark.parametrize("reverse", [False, True])
def test_cbo_diff_counts_partners_with_standalone_parity(
    trees: tuple[Path, Path], *, reverse: bool,
) -> None:
    """One new undirected pair adds two class partner counts, not two use sites."""
    tree_a, tree_b = trees
    (tree_a / "sample.py").write_text("class A: pass\nclass B: pass\n")
    (tree_b / "sample.py").write_text(
        "class A:\n    value = 1\nclass B:\n"
        "    def run(self, other: A):\n        return other.value\n"
    )
    if reverse:
        trees = tree_b, tree_a
    payload = _json_diff(trees)
    assert payload["before"] == _json_check(trees[0])
    assert payload["after"] == _json_check(trees[1])
    assert payload["diff"]["cbo"] == {
        "measured_classes": 0, "unavailable_classes": 0,
        "sum": -2 if reverse else 2,
        "mean": -1.0 if reverse else 1.0,
        "max": -1 if reverse else 1,
    }
    assert _json_diff((tree_b, tree_b))["diff"]["cbo"]["sum"] == 0


@pytest.mark.parametrize("direction", [-1, 0, 1])
def test_category_coupling_known_deltas_and_standalone_check_parity(
    trees: tuple[Path, Path], direction: int,
) -> None:
    """Three outside clients and two outgoing sources do not collapse to file breadth."""
    earlier, later = trees
    fixtures = Path(__file__).parent / "fixtures" / "category_coupling"
    for tree in trees:
        copytree(fixtures, tree, dirs_exist_ok=True)
    (earlier / "clients.py").write_text("class FirstClient: pass\nclass SecondClient: pass\n", encoding="utf-8")
    (earlier / "other.py").write_text(
        "class Utility:\n    def work(self): return 3\nclass ThirdClient: pass\n", encoding="utf-8",
    )
    if direction == -1:
        earlier, later = later, earlier
    elif direction == 0:
        earlier = later
    payload = _json_diff((earlier, later))
    assert payload["before"] == _json_check(earlier)
    assert payload["after"] == _json_check(later)
    human = _invoke_diff((earlier, later))
    assert human.exit_code == 0, human.output
    for group, total, mean, maximum, unit in (
        ("ca", 4, 1.0, 3, "client classes"),
        ("ce", 3, 0.75, 2, "source classes"),
    ):
        high = {"sum": total, "mean": mean, "max": maximum}
        low = {"sum": 0, "mean": 0.0, "max": 0}
        first, second = (high, low) if direction == -1 else (low, high)
        if direction == 0:
            first = second = high
        assert payload["before"][group] == {
            "measured_categories": 4, "unavailable_categories": 0, **first,
        }
        assert payload["after"][group] == {
            "measured_categories": 4, "unavailable_categories": 0, **second,
        }
        assert payload["diff"][group] == {
            "measured_categories": 0, "unavailable_categories": 0,
            "sum": total * direction,
            "mean": mean * direction,
            "max": maximum * direction,
        }
        for field in high:
            assert any(line.startswith(f"{group}.{field} |") and unit in line and "%" not in line
                       for line in human.stdout.splitlines())


@pytest.mark.parametrize("unsupported_sides", [(True, True), (True, False), (False, True)])
def test_category_coupling_null_deltas_do_not_zero_fill(
    trees: tuple[Path, Path], unsupported_sides: tuple[bool, bool],
) -> None:
    """Unknown remains null against another unknown or a supported partial zero."""
    for tree, unsupported in zip(trees, unsupported_sides, strict=True):
        file, source = ("sample.ts", "class Unknown {}\n") if unsupported else ("sample.py", "class Known: pass\n")
        (tree / file).write_text(source, encoding="utf-8")
    payload = _json_diff(trees)
    assert payload["before"] == _json_check(trees[0])
    assert payload["after"] == _json_check(trees[1])
    human = _invoke_diff(trees)
    assert human.exit_code == 0, human.output
    for group in ("ca", "ce"):
        for snapshot, unsupported in zip(("before", "after"), unsupported_sides, strict=True):
            assert payload[snapshot][group] == {
                "measured_categories": 0 if unsupported else 1,
                "unavailable_categories": 1 if unsupported else 0,
                "sum": None if unsupported else 0,
                "mean": None if unsupported else 0.0,
                "max": None if unsupported else 0,
            }
        first, second = unsupported_sides
        assert payload["diff"][group] == {
            "measured_categories": int(first) - int(second),
            "unavailable_categories": int(second) - int(first),
            "sum": None, "mean": None, "max": None,
        }
        assert any(line.startswith(f"{group}.sum |") and line.endswith("unavailable")
                   for line in human.stdout.splitlines())


@pytest.mark.parametrize("mixed", [False, True])
def test_category_coupling_classless_and_mixed_coverage_snapshots(
    trees: tuple[Path, Path], *, mixed: bool,
) -> None:
    """Classless files add no categories; unsupported ones do not dilute measured means."""
    for tree in trees:
        (tree / "empty.py").write_text("value = 1\n", encoding="utf-8")
        if mixed:
            (tree / "known.py").write_text("class Known: pass\n", encoding="utf-8")
            (tree / "unknown.ts").write_text("class Unknown {}\n", encoding="utf-8")
    payload = _json_diff(trees)
    assert payload["before"] == _json_check(trees[0])
    assert payload["after"] == _json_check(trees[1])
    for group in ("ca", "ce"):
        assert payload["before"][group] == payload["after"][group] == {
            "measured_categories": int(mixed), "unavailable_categories": int(mixed),
            "sum": 0 if mixed else None,
            "mean": 0.0 if mixed else None,
            "max": 0 if mixed else None,
        }
        assert payload["diff"][group] == {
            "measured_categories": 0, "unavailable_categories": 0,
            "sum": 0 if mixed else None,
            "mean": 0.0 if mixed else None,
            "max": 0 if mixed else None,
        }


def test_cbo_unavailable_diff_does_not_zero_fill(trees: tuple[Path, Path]) -> None:
    """Unsupported semantic extraction has no measured summary or fabricated zero."""
    for tree in trees:
        (tree / "sample.ts").write_text("class A {}\n")
    payload = _json_diff(trees)
    assert payload["before"] == _json_check(trees[0])
    assert payload["after"] == _json_check(trees[1])
    assert payload["before"]["cbo"] == {
        "measured_classes": 0, "unavailable_classes": 1,
        "sum": None, "mean": None, "max": None,
    }
    assert payload["diff"]["cbo"]["sum"] is None
    rendered = _invoke_diff(trees)
    assert rendered.exit_code == 0
    assert "cbo.sum" in rendered.stdout
    assert "unavailable" in rendered.stdout


def test_diff_preserves_check_parity_for_entity_discovery_corrections(
    trees: tuple[Path, Path],
) -> None:
    """Conditional declarations and duplicate basenames affect both commands equally."""
    tree_a, tree_b = trees
    (tree_a / "sample.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (tree_b / "api").mkdir()
    (tree_b / "jobs").mkdir()
    (tree_b / "api" / "sample.py").write_text(
        "if enabled:\n    def helper(value):\n        return value\n", encoding="utf-8",
    )
    (tree_b / "jobs" / "sample.py").write_text(
        "def helper():\n    return 1\n", encoding="utf-8",
    )

    payload = _json_diff(trees)

    assert payload["before"] == _json_check(tree_a)
    assert payload["after"] == _json_check(tree_b)
    assert payload["before"]["erosion"]["total_functions"] == 1
    assert payload["after"]["erosion"]["total_functions"] == 2
    assert payload["diff"]["erosion"]["total_functions"] == 1
    assert payload["diff"]["erosion"]["total_mass"] == pytest.approx(math.sqrt(2))
    assert payload["diff"]["cog_erosion"]["total_functions"] == 1
    assert payload["diff"]["verbosity"]["structural_rule_loc"] == 2
    assert payload["diff"]["verbosity"]["score"] == pytest.approx(0.4)


def test_text_evidence_edits_preserve_scores_exits_and_snapshot_parity(
    trees: tuple[Path, Path],
) -> None:
    """Retaining comments/docstrings does not include their lines in metric mass."""
    for tree, text in zip(trees, ("earlier evidence", "later evidence"), strict=True):
        (tree / "sample.py").write_text(
            f'# {text}\n"""{text}"""\n'
            f'def forward(value):\n    """{text}"""\n'
            f'    # {text}\n    return value\n',
            encoding="utf-8",
        )
    checks = [CliRunner().invoke(main, ["check", str(tree), "--output-format", "json"])
              for tree in trees]
    assert [check.exit_code for check in checks] == [1, 1]
    payload = _json_diff(trees)
    assert payload["before"] == json.loads(checks[0].stdout)
    assert payload["after"] == json.loads(checks[1].stdout)
    assert payload["before"] == payload["after"]
    assert payload["before"]["verbosity"]["total_loc"] == 2
    assert payload["before"]["verbosity"]["structural_rule_loc"] == 2
    assert payload["before"]["verbosity"]["score"] == 1.0
    assert payload["before"]["erosion"]["total_mass"] == pytest.approx(math.sqrt(2))
    for group, result in payload["diff"].items():
        for field, value in result.items():
            assert value == (None if payload["before"][group][field] is None else 0)


def test_diff_shows_ratio_decrease_despite_growing_flagged_count(
    trees: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Absolute score differences do not hide a growing flagged numerator."""
    tree_a, tree_b = trees
    (tree_a / "sample.py").write_text(
        "flagged = 1\nclean = 1\n", encoding="utf-8"
    )
    (tree_b / "sample.py").write_text(
        "flagged = 1\nflagged_again = 2\n" + "clean = 1\n" * 6,
        encoding="utf-8",
    )

    def hits(
        files: tuple[Path, ...], _rules_path: Path
    ) -> tuple[AstGrepHit, ...]:
        return tuple(
            AstGrepHit(file, line, line, 0, 1, "json-loads-read", text)
            for file in files
            for line, text in enumerate(
                file.read_text(encoding="utf-8").splitlines(), 1
            )
            if text.startswith("flagged")
        )

    monkeypatch.setattr("scb_check.pipeline.run_sg", hits)
    payload = _json_diff(trees)

    assert payload["before"] == _json_check(tree_a)
    assert payload["after"] == _json_check(tree_b)
    assert payload["before"]["verbosity"]["score"] == 0.5
    assert payload["after"]["verbosity"]["score"] == 0.25
    assert payload["diff"]["verbosity"]["score"] == pytest.approx(-0.25)
    assert payload["diff"]["verbosity"]["flagged_loc"] == 1
    assert payload["diff"]["verbosity"]["ast_grep_flagged_loc"] == 1
    assert payload["diff"]["verbosity"]["ast_grep_score"] == pytest.approx(-0.25)
    reverse = _json_diff((tree_b, tree_a))
    assert reverse["diff"]["verbosity"]["score"] == pytest.approx(0.25)
    result = _invoke_diff(trees, "-vv")
    assert result.exit_code == 0, result.output
    assert str(tree_a) in result.stdout
    assert str(tree_b) in result.stdout
    assert all(
        label in result.stdout
        for label in (
            "before",
            "after",
            "diff",
            "verbosity.score",
            "total_loc",
            "total_mass",
        )
    )
    assert "50.00%" in result.stdout
    assert "25.00%" in result.stdout
    assert "-25.00 percentage points" in result.stdout


def test_diff_compares_complexity_counts_and_masses(
    trees: tuple[Path, Path],
) -> None:
    """Complexity scores retain their thresholds, mass formula, and units."""
    tree_a, tree_b = trees
    (tree_a / "route.py").write_text(
        "def route(value):\n    return 0\n", encoding="utf-8"
    )
    branches = "".join(
        f"    if value == {index}:\n        return {index}\n"
        for index in range(11)
    )
    (tree_b / "route.py").write_text(
        f"def route(value):\n{branches}    return -1\n\ndef stable():\n    return 1\n",
        encoding="utf-8",
    )

    payload = _json_diff(trees)

    assert payload["before"] == _json_check(tree_a)
    assert payload["after"] == _json_check(tree_b)
    difference = payload["diff"]
    assert difference["verbosity"]["total_loc"] == 24
    assert difference["erosion"]["total_functions"] == difference["cog_erosion"]["total_functions"] == 1
    assert difference["erosion"]["high_cc_functions"] == difference["cog_erosion"]["high_cog_functions"] == 1
    assert difference["erosion"]["high_cc_mass"] == pytest.approx(58.78775382679627)
    assert difference["erosion"]["total_mass"] == pytest.approx(58.78775382679627)
    assert difference["cog_erosion"]["high_cog_mass"] == pytest.approx(53.88877434122992)
    assert difference["cog_erosion"]["total_cog_mass"] == pytest.approx(53.88877434122992)
    assert difference["erosion"]["score"] == pytest.approx(0.976508474)
    assert difference["cog_erosion"]["score"] == 1.0
    reverse = _json_diff((tree_b, tree_a))
    for group, result in difference.items():
        for name, value in result.items():
            assert reverse["diff"][group][name] == (None if value is None else pytest.approx(-value))
    human = _invoke_diff(trees)
    mass_rows = [row for row in human.stdout.splitlines() if "mass" in row]
    assert mass_rows
    assert all("%" not in row and "percentage" not in row for row in mass_rows)


def test_diff_keeps_full_tree_clone_context_and_source_directives(
    trees: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unchanged file joins an after-only clone; directive filtering stays normal."""
    tree_a, tree_b = trees
    source = "def compute(value):\n    total = value + 1\n    doubled = total * 2\n    tripled = doubled * 3\n    return tripled\n"
    for tree in trees:
        (tree / "original.py").write_text(source, encoding="utf-8")
        directive = "# scbc ignore[trivial-wrapper]\n" if tree == tree_b else ""
        (tree / "wrapper.py").write_text(
            f"{directive}def passthrough(value):\n    return value\n",
            encoding="utf-8",
        )
    (tree_b / "copy.py").write_text(source, encoding="utf-8")

    def hits(
        files: tuple[Path, ...], _rules_path: Path
    ) -> tuple[AstGrepHit, ...]:
        return tuple(
            AstGrepHit(file, 2, 2, 0, 1, "json-loads-read", "total = value + 1")
            for file in files
            if file.name == "original.py"
        )

    monkeypatch.setattr("scb_check.pipeline.run_sg", hits)
    payload = _json_diff(trees)

    assert payload["before"] == _json_check(tree_a)
    assert payload["after"] == _json_check(tree_b)
    assert payload["before"]["verbosity"]["clone_loc"] == 0  # Independent projects.
    assert payload["after"]["verbosity"]["clone_loc"] == 10
    assert payload["diff"]["verbosity"]["files_scanned"] == 1
    assert payload["diff"]["verbosity"]["clone_loc"] == 10
    assert payload["diff"]["verbosity"]["structural_rule_loc"] == -2
    assert payload["diff"]["verbosity"]["structural_rule_findings"] == -1
    assert payload["after"]["verbosity"]["flagged_loc"] == 10  # Clone/ast union.
    assert payload["diff"]["verbosity"]["flagged_loc"] == 7
    assert payload["diff"]["verbosity"]["ast_grep_flagged_loc"] == 0


def test_diff_preserves_three_way_verbosity_union(
    trees: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clone, ast-grep, and structural overlap counts once, excluding non-SLOC."""
    config = trees[0].parent / "scb-check.toml"
    config.write_text("[low-use-short-function]\nenabled = true\n", encoding="utf-8")
    source = (
        'def first(value):\n    """Docs."""\n    # notes\n    cleaned = value.strip()\n\n    return cleaned\n\n'
        'def second(value):\n    """Docs."""\n    cleaned = value.strip()\n\n    return cleaned\n\n'
        "def route(value):\n    return first(value) + second(value)\n"
    )
    for tree in trees:
        (tree / "sample.py").write_text(source, encoding="utf-8")

    def hits(files: tuple[Path, ...], _rules_path: Path) -> tuple[AstGrepHit, ...]:
        return tuple(
            AstGrepHit(file, start, end, 0, 1, "json-loads-read", "cleaned")
            for file in files
            for start, end in ((2, 4), (9, 10))
        )

    monkeypatch.setattr("scb_check.pipeline.run_sg", hits)
    payload = _json_diff(trees)

    assert payload["before"] == payload["after"] == _json_check(trees[0]) == _json_check(trees[1])
    assert payload["before"]["verbosity"] == {
        "score": 0.75,
        "ast_grep_score": 0.25,
        "files_scanned": 1,
        "total_loc": 8,
        "flagged_loc": 6,
        "clone_loc": 6,
        "ast_grep_flagged_loc": 2,
        "structural_rule_loc": 6,
        "structural_rule_findings": 2,
    }
    assert all(value == 0 for value in payload["diff"]["verbosity"].values())


@pytest.mark.parametrize(("branches", "high_cc", "high_cog"), [(9, 0, 0), (10, 1, 0), (11, 1, 1)])
def test_diff_uses_strict_complexity_thresholds(
    trees: tuple[Path, Path], branches: int, high_cc: int, high_cog: int,
) -> None:
    """Cyclomatic and cognitive thresholds are independently strictly above ten."""
    (trees[0] / "sample.py").write_text("", encoding="utf-8")
    body = "".join(f"    if value == {index}:\n        return {index}\n" for index in range(branches))
    (trees[1] / "sample.py").write_text(f"def route(value):\n{body}    return -1\n", encoding="utf-8")

    payload = _json_diff(trees)

    assert payload["before"] == _json_check(trees[0])
    assert payload["after"] == _json_check(trees[1])
    for group, count_field, expected in (("erosion", "high_cc_functions", high_cc), ("cog_erosion", "high_cog_functions", high_cog)):
        assert payload["after"][group][count_field] == payload["diff"][group][count_field] == expected
        assert payload["after"][group]["score"] == payload["diff"][group]["score"] == expected
        assert payload["after"][group]["total_functions"] == 1


@pytest.mark.parametrize("change", ["identical", "literal", "rename"])
def test_diff_zero_deltas_measure_metrics_not_edit_volume(
    trees: tuple[Path, Path],
    change: str,
) -> None:
    """Identical reports stay zero even when text or file names differ."""
    tree_a, tree_b = trees
    (tree_a / "sample.py").write_text("value = 1\n", encoding="utf-8")
    (tree_b / ("renamed.py" if change == "rename" else "sample.py")).write_text(
        "value = 2\n" if change == "literal" else "value = 1\n",
        encoding="utf-8",
    )

    payload = _json_diff(trees)

    assert (
        payload["before"]
        == payload["after"]
        == _json_check(tree_a)
        == _json_check(tree_b)
    )
    assert payload["diff"].keys() == payload["before"].keys()
    for group, result in payload["diff"].items():
        assert result.keys() == payload["before"][group].keys()
        for field, value in result.items():
            assert value == (None if payload["before"][group][field] is None else 0)
    result = _invoke_diff(trees)
    assert result.exit_code == 0
    assert "+0.00 percentage points" in result.stdout
    assert "syntax.python.node_count" in result.stdout


def test_diff_compares_language_union_without_changing_snapshot_maps(
    trees: tuple[Path, Path],
) -> None:
    """All supported languages contribute counts; only delta zero-fills missing ones."""
    tree_a, tree_b = trees
    (tree_a / "sample.py").write_text("value = 1\n", encoding="utf-8")
    samples = {
        "sample.rs": "fn value() -> i32 {\n    1\n}\n",
        "sample.js": "function value() {\n    return 1;\n}\n",
        "sample.ts": "function value(): number {\n    return 1;\n}\n",
        "sample.zig": "pub fn value() u32 {\n    return 1;\n}\n",
        "Sample.hs": "value :: Int\nvalue = 1\n",
        "sample.cpp": "int value() {\n    return 1;\n}\n",
    }
    for name, source in samples.items():
        (tree_b / name).write_text(source, encoding="utf-8")

    payload = _json_diff(trees)

    assert payload["before"] == _json_check(tree_a)
    assert payload["after"] == _json_check(tree_b)
    assert set(payload["before"]["syntax"]) == {
        "tree_count", "node_count", "python.tree_count", "python.node_count",
    }
    syntax = payload["diff"]["syntax"]
    assert list(syntax) == [
        "tree_count", "node_count",
        "cpp.tree_count", "cpp.node_count",
        "haskell.tree_count", "haskell.node_count",
        "javascript.tree_count", "javascript.node_count",
        "python.tree_count", "python.node_count",
        "rust.tree_count", "rust.node_count",
        "typescript.tree_count", "typescript.node_count",
        "zig.tree_count", "zig.node_count",
    ]
    assert syntax["python.tree_count"] == -1
    assert syntax["python.node_count"] == -6
    for language in ("cpp", "haskell", "javascript", "rust", "typescript", "zig"):
        assert payload["after"]["syntax"][f"{language}.tree_count"] == syntax[f"{language}.tree_count"] == 1
        assert payload["after"]["syntax"][f"{language}.node_count"] == syntax[f"{language}.node_count"] > 0
    assert "python.tree_count" not in payload["after"]["syntax"]
    assert payload["diff"]["verbosity"]["total_loc"] == 11
    assert payload["diff"]["verbosity"]["files_scanned"] == syntax["tree_count"] == 5
    reverse = _json_diff((tree_b, tree_a))
    assert reverse["diff"]["syntax"] == {name: -value for name, value in syntax.items()}


def test_diff_compares_shared_added_and_removed_languages(
    trees: tuple[Path, Path],
) -> None:
    """Language additions and removals do not hide changes in a shared language."""
    tree_a, tree_b = trees
    (tree_a / "sample.py").write_text("value = 1\n", encoding="utf-8")
    (tree_b / "sample.py").write_text(
        "value = 1\nother = 2\n", encoding="utf-8"
    )
    (tree_a / "removed.js").write_text("", encoding="utf-8")
    (tree_b / "added.rs").write_text("", encoding="utf-8")

    payload = _json_diff(trees)

    assert payload["before"] == _json_check(tree_a)
    assert payload["after"] == _json_check(tree_b)
    assert payload["diff"]["syntax"] == {
        "tree_count": 0,
        "node_count": 5,
        "javascript.tree_count": -1,
        "javascript.node_count": -1,
        "python.tree_count": 0,
        "python.node_count": 5,
        "rust.tree_count": 1,
        "rust.node_count": 1,
    }


def test_diff_is_deterministic_finite_and_resolves_tree_context(
    trees: tuple[Path, Path],
) -> None:
    """Controlled repeated comparisons emit identical JSON with resolved roots."""
    for tree in trees:
        (tree / "sample.py").write_text("value = 1\n" * 30, encoding="utf-8")
    relative_trees = (Path("earlier/../earlier"), Path("later"))
    first = _invoke_diff(relative_trees, "--output-format", "json")
    second = _invoke_diff(relative_trees, "--output-format", "json")

    assert first.exit_code == second.exit_code == 0
    assert first.stdout == second.stdout
    payload = json.loads(first.stdout)
    assert payload["tree_a"] == str(trees[0])
    assert payload["tree_b"] == str(trees[1])
    for name in ("before", "after", "diff"):
        assert all(
            value is None or math.isfinite(value)
            for result in payload[name].values()
            for value in result.values()
        )


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("include_all", [False, True])
def test_diff_shared_config_preserves_check_exclusions_and_rule_settings(
    trees: tuple[Path, Path],
    *,
    explicit: bool,
    include_all: bool,
) -> None:
    """One cwd/override config governs both trees without rebasing excludes."""
    tree_a, tree_b = trees
    config_path = tree_a.parent / (
        "override.toml" if explicit else "scb-check.toml"
    )
    config_path.write_text(
        'exclude = ["**/excluded.py", "earlier/local.py"]\n[low-use-short-function]\nenabled = true\n',
        encoding="utf-8",
    )
    if explicit:
        (tree_a.parent / "scb-check.toml").write_text(
            "unknown = true\n", encoding="utf-8"
        )
    (tree_a.parent / ".gitignore").write_text("ancestor.py\n", encoding="utf-8")
    for tree in trees:
        (tree / "scb-check.toml").write_text(
            "unknown = true\n", encoding="utf-8"
        )
        (tree / "keep.py").write_text(
            'def clean(value):\n    return value.strip()\n\ndef route(value):\n    cleaned = clean(value)\n    return f"<{cleaned}>"\n',
            encoding="utf-8",
        )
        for name in ("only-a.py", "only-b.py", "local.py", "ancestor.py"):
            (tree / name).write_text("value = 1\n", encoding="utf-8")
        (tree / "nested").mkdir()
        (tree / "nested/.gitignore").write_text(
            "ignored.py\n", encoding="utf-8"
        )
        (tree / "nested/ignored.py").write_text("value = 1\n", encoding="utf-8")
        for name in ("excluded.py", "README.md", "requirements.txt"):
            (tree / name).write_text("def bad(:\n", encoding="utf-8")
        for name in ("build", "node_modules"):
            (tree / name).mkdir()
            (tree / name / "noise.py").write_text(
                "def bad(:\n", encoding="utf-8"
            )
    (tree_a / ".gitignore").write_text("only-a.py\n", encoding="utf-8")
    (tree_b / ".gitignore").write_text("only-b.py\n", encoding="utf-8")
    options = (["--config", str(config_path)] if explicit else []) + (
        ["--include-all"] if include_all else []
    )

    payload = _json_diff(trees, *options)

    assert payload["before"] == _json_check(tree_a, *options)
    assert payload["after"] == _json_check(tree_b, *options)
    assert payload["before"]["verbosity"]["files_scanned"] == (5 if include_all else 2)
    assert payload["after"]["verbosity"]["files_scanned"] == (6 if include_all else 3)
    assert (
        payload["before"]["verbosity"]["structural_rule_findings"]
        == payload["after"]["verbosity"]["structural_rule_findings"]
        == 1
    )
    assert payload["diff"]["verbosity"]["files_scanned"] == payload["diff"]["verbosity"]["total_loc"] == 1


@pytest.mark.parametrize("include_all", [False, True])
def test_diff_include_all_has_full_check_suppression_semantics(
    trees: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    *,
    include_all: bool,
) -> None:
    """Include-all controls discovery, ignores, severity, and boundary suppression."""
    for tree in trees:
        (tree / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
        (tree / "ignored.py").write_text("value = 1\n", encoding="utf-8")
        (tree / "sample.py").write_text(
            "# scbc ignore[trivial-wrapper]\ndef wrapper(value):\n    return value\n\n"
            'def boundary(raw):\n    # scbc boundary\n    result = raw.get("a")\n    return result\n'
            "# scbc ignore[json-loads-read]\nignored = 1\ninfo = None\n",
            encoding="utf-8",
        )

    def hits(
        files: tuple[Path, ...], _rules_path: Path
    ) -> tuple[AstGrepHit, ...]:
        return tuple(
            AstGrepHit(file, line, line, 0, 1, rule_id, "value")
            for file in files
            if file.name == "sample.py"
            for line, rule_id in (
                (7, "json-loads-read"),
                (10, "json-loads-read"),
                (11, "redundant-return-none"),
            )
        )

    monkeypatch.setattr("scb_check.pipeline.run_sg", hits)
    options = ["--include-all"] if include_all else []
    payload = _json_diff(trees, *options)

    for group, tree in zip(("before", "after"), trees, strict=True):
        assert payload[group] == _json_check(tree, *options)
        assert payload[group]["verbosity"]["files_scanned"] == (2 if include_all else 1)
        assert payload[group]["verbosity"]["ast_grep_flagged_loc"] == (3 if include_all else 0)
        assert payload[group]["verbosity"]["structural_rule_findings"] == (1 if include_all else 0)
        assert payload[group]["verbosity"]["flagged_loc"] == (5 if include_all else 0)


@pytest.mark.parametrize("tooling", ["disabled", "unavailable"])
def test_diff_without_ast_grep_retains_other_measurements(
    trees: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    tooling: str,
) -> None:
    """Disabling or losing optional tooling still reports structural findings."""
    for tree in trees:
        (tree / "sample.py").write_text(
            "def wrapper(value):\n    return value\n", encoding="utf-8"
        )

    def no_tool(
        _files: tuple[Path, ...], _rules_path: Path
    ) -> tuple[AstGrepHit, ...]:
        if tooling == "disabled":
            pytest.fail("disabled ast-grep must not execute")
        get_logger(__name__).warning("ast-grep binary not found")
        return ()

    monkeypatch.setattr("scb_check.pipeline.run_sg", no_tool)
    options = ["--disable-sg"] if tooling == "disabled" else []
    result = _invoke_diff(trees, "--output-format", "json", *options)

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    for group, tree in zip(("before", "after"), trees, strict=True):
        assert payload[group] == _json_check(tree, *options)
        assert payload[group]["verbosity"]["ast_grep_flagged_loc"] == 0
        assert payload[group]["verbosity"]["structural_rule_findings"] == 1
        assert payload[group]["erosion"]["total_functions"] == 1
        assert payload[group]["cog_erosion"]["total_functions"] == 1
    if tooling == "unavailable":
        assert "ast-grep binary not found" in result.stderr


@pytest.mark.parametrize("failed_side", [0, 1])
@pytest.mark.parametrize("failure", ["read", "parse"])
def test_diff_warns_and_skips_failures_independently(
    trees: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    failed_side: int,
    failure: str,
) -> None:
    """A bad file does not remove its readable counterpart from the other report."""
    for tree in trees:
        (tree / "ok.py").write_text("stable = 1\n", encoding="utf-8")
        (tree / "problem.py").write_text("value = 1\n", encoding="utf-8")
    problem = trees[failed_side] / "problem.py"
    if failure == "parse":
        problem.write_text("def bad(:\n", encoding="utf-8")
    else:
        original_read_text = Path.read_text

        def read_text(
            file_path: Path,
            encoding: str | None = None,
            errors: str | None = None,
        ) -> str:
            if file_path == problem:
                raise PermissionError("cannot read source")
            return original_read_text(
                file_path, encoding=encoding, errors=errors
            )

        monkeypatch.setattr(Path, "read_text", read_text)
    result = _invoke_diff(trees, "--output-format", "json")

    assert result.exit_code == 0, result.output
    assert "failed to parse file" in result.stderr
    assert str(problem) in result.stderr
    payload = json.loads(result.stdout)
    for side, group in enumerate(("before", "after")):
        assert payload[group] == _json_check(trees[side])
        assert payload[group]["verbosity"]["files_scanned"] == (1 if side == failed_side else 2)
    assert payload["diff"]["verbosity"]["files_scanned"] == (1 if failed_side == 0 else -1)
    assert payload["diff"]["verbosity"]["total_loc"] == (1 if failed_side == 0 else -1)
    # The unparsed side lacks the file, so churn sees it as added or removed.
    churn = payload["churn"]
    assert (churn["churned_loc"], churn["deleted_loc"]) == ((1, 0) if failed_side == 0 else (0, 1))
    assert churn["files_churned"] == (1 if failed_side == 0 else 0)


@pytest.mark.parametrize("invalid_side", [0, 1])
def test_diff_preserves_utf8_replacement_behavior(
    trees: tuple[Path, Path], invalid_side: int
) -> None:
    """The shared reader warns for invalid UTF-8 but still analyzes valid code."""
    for side, tree in enumerate(trees):
        notes = b"# notes: \xff\n" if side == invalid_side else b"# notes\n"
        (tree / "sample.py").write_bytes(notes + b"value = 1\n")
    result = _invoke_diff(trees, "--output-format", "json")

    assert result.exit_code == 0, result.output
    assert "not valid UTF-8" in result.stderr
    payload = json.loads(result.stdout)
    assert payload["before"] == _json_check(trees[0])
    assert payload["after"] == _json_check(trees[1])
    assert payload["before"]["verbosity"]["files_scanned"] == payload["after"]["verbosity"]["files_scanned"] == 1
    assert payload["diff"]["verbosity"]["total_loc"] == 0


@pytest.mark.parametrize("invalid_side", [0, 1])
@pytest.mark.parametrize("path_kind", ["missing", "file"])
def test_diff_validates_both_directory_arguments_before_analysis(
    trees: tuple[Path, Path],
    invalid_side: int,
    path_kind: str,
) -> None:
    """Bad paths take precedence over analysis and never produce partial output."""
    for tree in trees:
        (tree / "sample.py").write_text(
            "# scbc ignore[unknown-rule]\nvalue = 1\n", encoding="utf-8"
        )
    invalid_path = trees[invalid_side] / (
        "missing" if path_kind == "missing" else "sample.py"
    )
    paths = (
        (invalid_path, trees[1])
        if invalid_side == 0
        else (trees[0], invalid_path)
    )

    result = _invoke_diff(paths, "--output-format", "json")

    assert result.exit_code == 2
    assert (
        "tree_a" if invalid_side == 0 else "tree_b"
    ) in result.stderr.lower()
    assert invalid_path.name in result.stderr
    assert ("exist" if path_kind == "missing" else "file") in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("empty_side", [0, 1])
@pytest.mark.parametrize(
    "contents", ["empty", "unsupported", "ignored", "broken"]
)
def test_diff_requires_successful_analysis_on_each_side(
    trees: tuple[Path, Path],
    empty_side: int,
    contents: str,
) -> None:
    """A missing measurement is not a zero report, even with a usable other tree."""
    (trees[1 - empty_side] / "ok.py").write_text(
        "value = 1\n", encoding="utf-8"
    )
    empty_tree = trees[empty_side]
    if contents == "unsupported":
        (empty_tree / "README.md").write_text("notes\n", encoding="utf-8")
    elif contents == "ignored":
        (empty_tree / ".gitignore").write_text("*.py\n", encoding="utf-8")
        (empty_tree / "sample.py").write_text("value = 1\n", encoding="utf-8")
    elif contents == "broken":
        (empty_tree / "sample.py").write_text("def bad(:\n", encoding="utf-8")

    result = _invoke_diff(trees, "--output-format", "json")

    assert result.exit_code == 2
    assert "no supported source files" in result.stderr
    assert str(empty_tree) in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    "contents", ["", "# comment only\n", '"""module docs"""\n']
)
def test_diff_accepts_parsed_zero_sloc_files(
    trees: tuple[Path, Path], contents: str
) -> None:
    """Zero SLOC is valid when files have been successfully parsed."""
    for tree in trees:
        (tree / "sample.py").write_text(contents, encoding="utf-8")
    payload = _json_diff(trees)

    assert payload["before"] == payload["after"] == _json_check(trees[0])
    assert payload["before"]["verbosity"]["files_scanned"] == 1
    assert payload["before"]["verbosity"]["total_loc"] == 0
    assert all(payload["before"][group]["score"] == 0 for group in ("verbosity", "erosion", "cog_erosion"))
    assert payload["diff"]["verbosity"]["files_scanned"] == payload["diff"]["verbosity"]["total_loc"] == 0


@pytest.mark.parametrize("invalid_side", [0, 1])
@pytest.mark.parametrize(
    "directive", ["# scbc ignore[unknown-rule]", "# scbc boundary"]
)
def test_diff_invalid_directives_fail_without_partial_payload(
    trees: tuple[Path, Path],
    invalid_side: int,
    directive: str,
) -> None:
    """Directive errors retain check's usage-error contract on either side."""
    for side, tree in enumerate(trees):
        (tree / "sample.py").write_text(
            (directive + "\n" if side == invalid_side else "") + "value = 1\n",
            encoding="utf-8",
        )

    result = _invoke_diff(trees, "--output-format", "json")

    assert result.exit_code == 2
    assert (
        "unknown rule id" if "ignore[" in directive else "scbc boundary"
    ) in result.stderr
    assert str(trees[invalid_side] / "sample.py") in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("config", ["exclude = 42\n", "not valid TOML"])
@pytest.mark.parametrize("explicit", [False, True])
def test_diff_reports_config_errors(
    trees: tuple[Path, Path], config: str, *, explicit: bool
) -> None:
    """Discovered and explicit invalid configs fail with stderr and no payload."""
    config_path = trees[0].parent / "scb-check.toml"
    config_path.write_text(config, encoding="utf-8")
    for tree in trees:
        (tree / "sample.py").write_text("value = 1\n", encoding="utf-8")
    options = ["--config", str(config_path)] if explicit else []

    result = _invoke_diff(trees, "--output-format", "json", *options)

    assert result.exit_code == 2
    assert str(config_path) in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    "options",
    [
        ["--report"],
        ["--threshold", "1"],
        ["--min-duplicate-lines", "5"],
        ["--output-format", "yaml"],
        ["--config", "missing.toml"],
    ],
)
def test_diff_rejects_invalid_options(
    trees: tuple[Path, Path], options: list[str]
) -> None:
    """Reject unsupported options, output formats, and missing config overrides."""
    result = _invoke_diff(trees, *options)

    assert result.exit_code == 2
    assert result.stderr
    assert result.stdout == ""


_CHURN_FIELDS = (
    "rework_share",
    "churned_loc_share", "deleted_loc_share", "files_churned_share",
    "churned_to_deleted_ratio", "total_loc", "churned_loc",
    "added_loc", "changed_loc", "deleted_loc",
    "file_count", "files_churned",
)


def _write_tree(tree: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _counts(churn: dict[str, Any]) -> tuple[int, int, int, int, int]:
    return (
        churn["total_loc"], churn["churned_loc"], churn["deleted_loc"],
        churn["file_count"], churn["files_churned"],
    )


_THREE = "a = 1\nx = 1\ny = 2\nz = 3\nc = 3\n"


@pytest.mark.parametrize(
    ("before", "after", "counts", "split"),
    [
        pytest.param(
            {"a.py": "x = 1\n"}, {"a.py": "x = 1\ny = 2\nz = 3\n"},
            (3, 2, 0, 1, 1), (2, 0), id="pure-addition",
        ),
        pytest.param(
            {"a.py": "x = 1\ny = 2\nz = 3\n"}, {"a.py": "x = 1\n"},
            (1, 0, 2, 1, 1), (0, 0), id="pure-deletion",
        ),
        pytest.param(
            {"a.py": "x = 1\ny = 2\n"}, {"a.py": "x = 1\ny = 3\n"},
            (2, 1, 0, 1, 1), (0, 1), id="changed-line-is-churned-only",
        ),
        pytest.param(
            {"a.py": "a = 1\nb = 2\nc = 3\n"}, {"a.py": _THREE},
            (5, 3, 0, 1, 1), (2, 1), id="one-replaced-by-three",
        ),
        pytest.param(
            {"a.py": _THREE}, {"a.py": "a = 1\nb = 2\nc = 3\n"},
            (3, 1, 2, 1, 1), (0, 1), id="three-replaced-by-one",
        ),
        pytest.param(
            {"a.py": "x = 1\n"}, {"a.py": "x = 1\n", "b.py": "y = 1\nz = 2\n"},
            (3, 2, 0, 2, 1), (2, 0), id="added-file",
        ),
        pytest.param(
            {"a.py": "x = 1\n", "b.py": "y = 1\nz = 2\n"}, {"a.py": "x = 1\n"},
            (1, 0, 2, 1, 0), (0, 0), id="removed-file",
        ),
        pytest.param(
            {"pkg/a.py": "x = 1\ny = 2\n"}, {"other/a.py": "x = 1\ny = 2\n"},
            (2, 2, 2, 1, 1), (2, 0), id="moved-file",
        ),
        pytest.param(
            {"a.py": "if x:\n    y = 1\n"}, {"a.py": "if x:\n        y = 1\n"},
            (2, 1, 0, 1, 1), (0, 1), id="indentation-only",
        ),
        pytest.param(
            {"a.ts": "const x = 1;\n"}, {"a.ts": "const x = 2;\nconst y = 3;\n"},
            (2, 2, 0, 1, 1), (1, 1), id="typescript",
        ),
    ],
)
def test_churn_counts_added_changed_and_deleted_sloc(
    trees: tuple[Path, Path],
    before: dict[str, str],
    after: dict[str, str],
    counts: tuple[int, int, int, int, int],
    split: tuple[int, int],
) -> None:
    """A changed line is churned once; deletions are only the surplus of old lines."""
    _write_tree(trees[0], before)
    _write_tree(trees[1], after)
    payload = _json_diff(trees)
    churn = payload["churn"]

    assert tuple(churn) == _CHURN_FIELDS
    assert _counts(churn) == counts
    total, churned, deleted, file_count, files_churned = counts
    assert churn["churned_loc_share"] == churned / total
    assert churn["deleted_loc_share"] == deleted / total
    assert churn["files_churned_share"] == files_churned / file_count
    assert churn["churned_to_deleted_ratio"] == (churned / deleted if deleted else None)
    added, changed = split
    assert (churn["added_loc"], churn["changed_loc"]) == split
    assert churned == added + changed
    assert churn["rework_share"] == (changed + deleted) / (added + changed + deleted)
    assert churn["total_loc"] == payload["after"]["verbosity"]["total_loc"]
    assert churn["file_count"] == payload["after"]["verbosity"]["files_scanned"]


@pytest.mark.parametrize("edit", ["identical", "comments-blanks-docstrings"])
def test_churn_ignores_lines_that_are_not_sloc(
    trees: tuple[Path, Path], edit: str,
) -> None:
    """Identical SLOC sequences have zero churn and an undefined churned/deleted ratio."""
    source = "def f():\n    return 1\n"
    _write_tree(trees[0], {"a.py": source})
    _write_tree(trees[1], {"a.py": (
        source if edit == "identical"
        else '"""Module doc."""\n# note\n\ndef f():\n    """Doc."""\n\n    return 1\n# end\n'
    )})

    churn = _json_diff(trees)["churn"]

    assert churn == {
        "rework_share": None,
        "churned_loc_share": 0.0, "deleted_loc_share": 0.0,
        "files_churned_share": 0.0, "churned_to_deleted_ratio": None,
        "total_loc": 2, "churned_loc": 0,
        "added_loc": 0, "changed_loc": 0, "deleted_loc": 0,
        "file_count": 1, "files_churned": 0,
    }


def test_churn_against_zero_sloc_later_tree_has_undefined_loc_shares(
    trees: tuple[Path, Path],
) -> None:
    """Without later-tree SLOC, the LOC shares are null rather than zero or infinite."""
    _write_tree(trees[0], {"a.py": "x = 1\n"})
    _write_tree(trees[1], {"a.py": "# nothing left\n"})

    assert _json_diff(trees)["churn"] == {
        "rework_share": 1.0,
        "churned_loc_share": None, "deleted_loc_share": None,
        "files_churned_share": 1.0, "churned_to_deleted_ratio": 0.0,
        "total_loc": 0, "churned_loc": 0,
        "added_loc": 0, "changed_loc": 0, "deleted_loc": 1,
        "file_count": 1, "files_churned": 1,
    }


def test_churn_is_not_symmetric_when_trees_swap(trees: tuple[Path, Path]) -> None:
    """The later tree is the measured version; swapping exchanges added and deleted roles."""
    _write_tree(trees[0], {"a.py": "a = 1\nb = 2\nc = 3\n", "gone.py": "g = 1\n"})
    _write_tree(trees[1], {"a.py": _THREE, "new.py": "n = 1\nm = 2\n"})

    forward = _json_diff(trees)["churn"]
    backward = _json_diff(trees[::-1])["churn"]

    assert _counts(forward) == (7, 5, 1, 2, 2)
    assert _counts(backward) == (4, 2, 4, 2, 2)
    assert forward["churned_to_deleted_ratio"] == 5.0
    assert backward["churned_to_deleted_ratio"] == 0.5
    assert (forward["added_loc"], forward["changed_loc"]) == (4, 1)
    assert (backward["added_loc"], backward["changed_loc"]) == (1, 1)
    assert (forward["rework_share"], backward["rework_share"]) == (2 / 6, 5 / 6)


def test_churn_leaves_snapshot_reports_and_check_unchanged(
    trees: tuple[Path, Path],
) -> None:
    """Churn is a separate pairwise block; snapshot reports keep standalone-check parity."""
    _write_tree(trees[0], {"a.py": "x = 1\n", "b.ts": "const b = 1;\n"})
    _write_tree(trees[1], {"a.py": "x = 2\n", "c.rs": "fn c() {}\n"})

    payload = _json_diff(trees)

    assert payload.keys() == {"tree_a", "tree_b", "before", "after", "diff", "churn"}
    for side, tree in zip(("before", "after"), trees, strict=True):
        assert payload[side] == _json_check(tree)
        assert "churn" not in payload[side]
    assert "churn" not in payload["diff"]
    assert payload["churn"]["file_count"] == payload["after"]["verbosity"]["files_scanned"] == 2
    assert payload["churn"]["total_loc"] == payload["after"]["verbosity"]["total_loc"]
    assert (payload["churn"]["churned_loc"], payload["churn"]["deleted_loc"]) == (2, 1)


def test_churn_human_output_lists_churn_fields(trees: tuple[Path, Path]) -> None:
    """Human diff output names every churn field after the comparison."""
    _write_tree(trees[0], {"a.py": "x = 1\n"})
    _write_tree(trees[1], {"a.py": "x = 2\n"})

    result = _invoke_diff(trees)

    assert result.exit_code == 0, result.output
    assert "verbosity.score" in result.stdout
    for field in _CHURN_FIELDS:
        assert f"churn.{field}" in result.stdout
