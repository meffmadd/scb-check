from __future__ import annotations

import json
import re
from contextlib import contextmanager
from importlib import import_module
from importlib import metadata
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any

import pytest
from typer.testing import CliRunner

from scb_check.cli import main
from scb_check.logging import get_logger
from scb_check.models import AstGrepHit
from scb_check.reporting.plot import read_report_data

if TYPE_CHECKING:
    from collections.abc import Iterator

    from click.testing import Result


HEADLINES = [
    "verbosity.score",
    "verbosity.ast_grep_score",
    "erosion.score",
    "cog_erosion.score",
    "cbo.mean",
    "cbo.max",
    "rfc.mean",
    "rfc.max",
    "mpc.mean",
    "mpc.max",
    "callers.mean",
    "callers.max",
    "dac.mean",
    "dac.max",
    "cic.mean",
    "cic.max",
    "ric.mean",
    "ric.max",
    "ca.mean",
    "ca.max",
    "ce.mean",
    "ce.max",
    "module_call_dependencies.incoming_mean",
    "module_call_dependencies.incoming_max",
    "module_call_dependencies.outgoing_mean",
    "module_call_dependencies.outgoing_max",
    "churn.rework_share",
]
CHURN_FIELDS = (
    "rework_share",
    "churned_loc_share",
    "deleted_loc_share",
    "files_churned_share",
    "churned_to_deleted_ratio",
    "total_loc",
    "churned_loc",
    "added_loc",
    "changed_loc",
    "deleted_loc",
    "file_count",
    "files_churned",
)


def _invoke(paths: tuple[Path, ...], *options: str) -> Result:
    """Run in-process unless `--jobs` is given: monkeypatches never reach workers."""
    jobs = () if "--jobs" in options else ("--jobs", "1")
    return CliRunner().invoke(
        main, ["report", *(str(path) for path in paths), *options, *jobs]
    )


def _document(output: Path) -> dict[str, Any]:
    match = re.search(
        r'<script id="report-data" type="application/json">(.*?)</script>',
        output.read_text("utf-8"),
        re.DOTALL,
    )
    assert match
    return json.loads(match[1])


def _payload(output: Path) -> dict[str, Any]:
    return _document(output)["runs"][0]


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, ...]:
    """Use independently known SLOC counts and deterministic external tooling."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "scb_check.pipeline.run_sg", lambda _files, _rules_path: ()
    )
    paths = tuple(tmp_path / name for name in ("first", "second", "third"))
    for path, lines in zip(paths, (1, 3, 2), strict=True):
        path.mkdir()
        (path / "sample.py").write_text("value = 1\n" * lines, encoding="utf-8")
    return paths


@pytest.fixture
def flagged_roots(
    roots: tuple[Path, ...], monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, ...]:
    """Flag each snapshot's first SLOC line, so verbosity is 1/1, 1/3, then 1/2."""
    monkeypatch.setattr(
        "scb_check.pipeline.run_sg",
        lambda files, _rules: tuple(
            AstGrepHit(file, 1, 1, 0, 1, "list-dict-keys", "value")
            for file in files
        ),
    )
    return roots


@pytest.mark.parametrize("full", [False, True])
def test_complete_snapshot_and_adjacent_diff_parity(
    roots: tuple[Path, ...], *, full: bool
) -> None:
    """Plotted fields match standalone check/diff; embedded reports stay complete."""
    output = Path("report.html")
    result = _invoke(roots, *(["--full"] if full else []))
    assert result.exit_code == 0, result.output
    assert str(output.resolve()) in result.stdout
    payload = _payload(output)
    assert payload["paths"] == [str(path.resolve()) for path in roots]
    for index, path in enumerate(roots):
        check = CliRunner().invoke(
            main, ["check", str(path), "--output-format", "json"]
        )
        assert check.exit_code in (0, 1)
        assert payload["snapshots"][index] == json.loads(check.stdout)
        if index:
            diff = CliRunner().invoke(
                main,
                [
                    "diff",
                    str(roots[index - 1]),
                    str(path),
                    "--output-format",
                    "json",
                ],
            )
            assert diff.exit_code == 0, diff.output
            assert (
                payload["comparisons"][index] == json.loads(diff.stdout)["diff"]
            )
            assert payload["churn"][index] == json.loads(diff.stdout)["churn"]
    assert payload["churn"][0] is None
    for item in payload["series"]:
        group, _, field = item["metric"].partition(".")
        if group == "churn":
            assert item["values"] == [
                None,
                *(churn[field] for churn in payload["churn"][1:]),
            ]
            assert item["differences"] == [None, None, None]
            continue
        assert item["values"] == [
            snapshot[group][field] for snapshot in payload["snapshots"]
        ]
        assert item["differences"] == [
            None,
            *(change[group][field] for change in payload["comparisons"][1:]),
        ]
    series = {series["metric"]: series for series in payload["series"]}
    if not full:
        assert list(series) == HEADLINES
        return
    assert series["verbosity.total_loc"]["values"] == [1, 3, 2]
    assert series["verbosity.total_loc"]["differences"] == [None, 2, -1]
    assert set(series) == {
        f"{group}.{field}"
        for report in payload["snapshots"]
        for group, fields in report.items()
        for field in fields
    } | {f"churn.{field}" for field in CHURN_FIELDS}
    assert "syntax.python.node_count" in series


def test_default_headlines_match_full_series_and_keep_unavailable_gaps(
    flagged_roots: tuple[Path, ...],
) -> None:
    """Selection hides supporting fields without changing values, changes or nulls."""
    assert _invoke(flagged_roots).exit_code == 0
    assert _invoke(flagged_roots, "--full", "--output", "full.html").exit_code == 0
    headline, full = _payload(Path("report.html")), _payload(Path("full.html"))
    series = {item["metric"]: item for item in headline["series"]}

    assert list(series) == HEADLINES
    assert not {"verbosity.total_loc", "cbo.measured_classes", "syntax.node_count"} & set(series)
    assert series["verbosity.score"]["values"] == pytest.approx([1, 1 / 3, 1 / 2])
    assert series["verbosity.score"]["differences"] == [
        None,
        pytest.approx(-2 / 3),
        pytest.approx(1 / 6),
    ]
    assert series["cbo.mean"]["values"] == [None, None, None]
    assert series["cbo.mean"]["differences"] == [None, None, None]
    assert series == {
        item["metric"]: item for item in full["series"] if item["metric"] in series
    }
    assert headline["snapshots"] == full["snapshots"]
    assert headline["comparisons"] == full["comparisons"]


def test_default_headlines_plot_coupling_values_beside_unsupported_extraction(
    roots: tuple[Path, ...],
) -> None:
    """Measured means and maxima keep their values; unsupported classes stay gaps."""
    unsupported, low, high = roots
    (unsupported / "sample.py").unlink()
    (unsupported / "sample.ts").write_text("class Empty {}\n", encoding="utf-8")
    calls_inherited = (
        "class Root:\n    def work(self): return 1\n"
        "class Child(Root):\n    def run(self):\n        self.work()\n"
    )
    (low / "sample.py").write_text(calls_inherited, encoding="utf-8")
    (high / "sample.py").write_text(
        calls_inherited + "        return self.work\n", encoding="utf-8"
    )
    assert _invoke(roots).exit_code == 0
    payload = _payload(Path("report.html"))
    series = {item["metric"]: item for item in payload["series"]}

    assert payload["snapshots"][0]["cic"]["unavailable_classes"] == 1
    assert series["cic.mean"]["values"] == [None, 0.5, 1.0]
    assert series["cic.mean"]["differences"] == [None, None, 0.5]
    assert series["cic.max"]["values"] == [None, 1, 2]
    assert series["cic.max"]["differences"] == [None, None, 1]


@pytest.mark.parametrize("full", [False, True])
def test_manifest_relative_paths_alignment_and_positional_parity(
    flagged_roots: tuple[Path, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    full: bool,
) -> None:
    """Both input forms select identical fields, with manifest-relative sparse peers."""
    roots = flagged_roots
    options = ("--full",) if full else ()
    manifest = tmp_path / "comparison.toml"
    manifest.write_text(
        'steps = ["3", "1", "2"]\n[series.problem]\n"3" = "first"\n"1" = "second"\n"2" = "third"\n[series.sparse]\n"3" = "third"\n"2" = "first"\n',
        encoding="utf-8",
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    output = elsewhere / "manifest.html"
    result = _invoke(
        (),
        "--manifest",
        str(manifest),
        "--output",
        str(output),
        *options,
    )
    assert result.exit_code == 0, result.output
    document = _document(output)
    assert document["labels"] == ["3", "1", "2"]
    assert document["runs"][0]["paths"] == [str(path) for path in roots]
    problem, sparse = (
        [item["metric"] for item in run["series"]] for run in document["runs"]
    )
    assert problem == sparse
    if full:
        assert {*HEADLINES, "syntax.python.node_count"} <= set(problem)
    else:
        assert problem == HEADLINES
    metric = next(
        item
        for item in document["runs"][1]["series"]
        if item["metric"] == "verbosity.score"
    )
    assert metric["values"] == [0.5, None, 1.0]
    assert metric["differences"] == [None, None, None]
    positional = _invoke(roots, *options)
    assert positional.exit_code == 0, positional.output
    assert (
        document["runs"][0]["series"] == _payload(Path("report.html"))["series"]
    )
    assert set(document) == {"labels", "provenance", "runs", "summaries", "units"}


@pytest.mark.parametrize(
    ("content", "diagnostic"),
    [
        ("steps = [", "Invalid value"),
        ('steps = ["1", "1"]\n[series.a]\n', "unique strings"),
        ('steps = ["1"]\n[series.a]\n"2" = "first"', "undeclared steps"),
        ("steps = [1]\n[series.a]\n", "unique strings"),
        ("steps = []\n[series.a]\n", "unique strings"),
        ('steps = ["1"]\nseries = []', "nonempty table"),
        ('steps = ["1"]\n[series]\n', "nonempty table"),
        ('steps = ["1"]\n[series.a]\n"1" = 3', "nonempty directory path"),
        ('steps = ["1"]\n[series.a]\n"1" = ""', "nonempty directory path"),
        (
            'steps = ["1"]\n[series.a]\n"1" = "missing"',
            "invalid source directory",
        ),
        (
            'steps = ["1", "2"]\n[series.a]\n"1" = "first"\n"2" = "missing"',
            "invalid source directory",
        ),
        (
            'steps = ["1"]\n[series.a]\n"1" = "first/sample.py"',
            "invalid source directory",
        ),
        ('steps = ["1"]\nextra = true\n[series.a]\n', "requires exactly"),
    ],
)
def test_invalid_manifest_fails_before_analysis_and_preserves_output(
    roots: tuple[Path, ...],
    content: str,
    diagnostic: str,
) -> None:
    """Malformed manifests fail atomically before reading any configured source."""
    # If analysis starts, this directive would mask the manifest validation error.
    (roots[0] / "sample.py").write_text("# scbc ignore[unknown-rule]\nx = 1\n")
    check = CliRunner().invoke(main, ["check", str(roots[0]), "--disable-sg"])
    assert check.exit_code == 2
    assert "unknown-rule" in check.stderr
    Path("input.toml").write_text(content)
    Path("report.html").write_text("existing artifact")
    result = _invoke((), "--manifest", "input.toml")
    assert result.exit_code == 2
    assert diagnostic in result.stderr
    assert "unknown-rule" not in result.stderr
    assert Path("report.html").read_text() == "existing artifact"


@pytest.mark.parametrize(
    "options",
    [
        ("--manifest", "missing.toml"),
        ("--aggregate", "mean"),
    ],
)
def test_manifest_conflicts_and_unsupported_options_are_usage_errors(
    roots: tuple[Path, ...],
    options: tuple[str, ...],
) -> None:
    """Conflicting input forms and unsupported options fail without an artifact."""
    result = _invoke(roots, *options)
    assert result.exit_code == 2
    assert result.stderr
    assert not Path("report.html").exists()


@pytest.mark.usefixtures("roots")
@pytest.mark.parametrize("manifest", ["missing.toml", "first"])
def test_unreadable_manifest_is_a_usage_error(manifest: str) -> None:
    """Missing files and directories cannot be used as manifests."""
    result = _invoke((), "--manifest", manifest)
    assert result.exit_code == 2
    assert result.stderr
    assert not Path("report.html").exists()


def test_custom_output_reversal_and_repetition(roots: tuple[Path, ...]) -> None:
    """Repeated roots are separate points, and changes follow input order."""
    output = Path("changes.html")
    result = _invoke(
        (roots[2], roots[0], roots[0]), "--output", str(output), "--full"
    )
    assert result.exit_code == 0, result.output
    series = next(
        series
        for series in _payload(output)["series"]
        if series["metric"] == "verbosity.total_loc"
    )
    assert series["values"] == [2, 1, 1]
    assert series["differences"] == [None, -1, 0]


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("include_all", [False, True])
def test_shared_config_and_suppressions_match_check(
    roots: tuple[Path, ...],
    monkeypatch: pytest.MonkeyPatch,
    *,
    explicit: bool,
    include_all: bool,
) -> None:
    """One settings source applies exclusions and ordinary inclusion semantics everywhere."""
    config = Path("override.toml" if explicit else "scb-check.toml")
    config.write_text('exclude = ["**/excluded.py"]\n', encoding="utf-8")
    if explicit:
        Path("scb-check.toml").write_text("unknown = true\n", encoding="utf-8")
    for root in roots:
        (root / "scb-check.toml").write_text(
            "unknown = true\n", encoding="utf-8"
        )
        (root / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
        (root / "ignored.py").write_text("value = 1\n", encoding="utf-8")
        (root / "excluded.py").write_text("def bad(:\n", encoding="utf-8")
        (root / "sample.py").write_text(
            "# scbc ignore[trivial-wrapper]\ndef wrapper(value):\n    return value\n\n"
            'def boundary(raw):\n    # scbc boundary\n    result = raw.get("a")\n    return result\n'
            "# scbc ignore[json-loads-read]\nignored = 1\ninfo = None\n",
            encoding="utf-8",
        )

    def hits(files: tuple[Path, ...], _rules: Path) -> tuple[AstGrepHit, ...]:
        return tuple(
            AstGrepHit(file, line, line, 0, 1, rule, "value")
            for file in files
            if file.name == "sample.py"
            for line, rule in (
                (7, "json-loads-read"),
                (10, "json-loads-read"),
                (11, "redundant-return-none"),
            )
        )

    monkeypatch.setattr("scb_check.pipeline.run_sg", hits)
    options = (["--config", str(config)] if explicit else []) + (
        ["--include-all"] if include_all else []
    )
    result = _invoke(roots, *options)
    assert result.exit_code == 0, result.output
    for index, root in enumerate(roots):
        check = CliRunner().invoke(
            main, ["check", str(root), "--output-format", "json", *options]
        )
        assert check.exit_code == (1 if include_all else 0), check.output
        snapshot = _payload(Path("report.html"))["snapshots"][index]
        assert snapshot == json.loads(check.stdout)
        assert snapshot["verbosity"]["files_scanned"] == (
            2 if include_all else 1
        )
        assert snapshot["verbosity"]["ast_grep_flagged_loc"] == (
            3 if include_all else 0
        )
        assert snapshot["verbosity"]["structural_rule_findings"] == (
            1 if include_all else 0
        )


@pytest.mark.parametrize("disabled", [False, True])
def test_missing_or_disabled_ast_grep_retains_other_metrics(
    roots: tuple[Path, ...],
    monkeypatch: pytest.MonkeyPatch,
    *,
    disabled: bool,
) -> None:
    """Optional tooling loss is not a report failure, and findings never exit 1."""

    def no_tool(
        _files: tuple[Path, ...], _rules: Path
    ) -> tuple[AstGrepHit, ...]:
        if disabled:
            pytest.fail("disabled ast-grep must not execute")
        get_logger(__name__).warning("ast-grep binary not found")
        return ()

    monkeypatch.setattr("scb_check.pipeline.run_sg", no_tool)
    (roots[0] / "sample.py").write_text(
        "def wrapper(value):\n    return value\n", encoding="utf-8"
    )
    result = _invoke(roots, *(["--disable-sg"] if disabled else []))
    assert result.exit_code == 0, result.output
    snapshot = _payload(Path("report.html"))["snapshots"][0]
    assert snapshot["verbosity"]["ast_grep_flagged_loc"] == 0
    assert snapshot["verbosity"]["structural_rule_findings"] == 1
    if not disabled:
        assert "ast-grep binary not found" in result.stderr


@pytest.mark.parametrize("verbosity", ["-v", "--verbosity", "-vv"])
def test_logs_stay_out_of_artifact(
    roots: tuple[Path, ...],
    monkeypatch: pytest.MonkeyPatch,
    verbosity: str,
) -> None:
    """Verbose analysis logs go to stderr, not the HTML or success message."""

    def log_tool(
        _files: tuple[Path, ...], _rules: Path
    ) -> tuple[AstGrepHit, ...]:
        get_logger(__name__).info("report tool info")
        get_logger(__name__).debug("report tool debug")
        return ()

    monkeypatch.setattr("scb_check.pipeline.run_sg", log_tool)
    result = _invoke(roots, verbosity)
    assert result.exit_code == 0, result.output
    assert "report tool info" in result.stderr
    assert ("report tool debug" in result.stderr) == (verbosity == "-vv")
    assert result.stdout.startswith("Wrote ")
    assert (
        _payload(Path("report.html"))["snapshots"][0]["verbosity"]["total_loc"]
        == 1
    )


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("failure", ["empty", "broken", "directive"])
def test_unusable_snapshot_never_publishes_partial_report(
    roots: tuple[Path, ...],
    position: int,
    failure: str,
) -> None:
    """Every input is required; analysis failure preserves an existing artifact."""
    source = roots[position] / "sample.py"
    if failure == "empty":
        source.unlink()
    else:
        source.write_text(
            "def bad(:\n"
            if failure == "broken"
            else "# scbc ignore[unknown-rule]\nvalue = 1\n",
            encoding="utf-8",
        )
    output = Path("report.html")
    output.write_text("previous report", encoding="utf-8")
    result = _invoke(roots)
    assert result.exit_code == 2
    assert result.stderr
    assert result.stdout == ""
    assert output.read_text("utf-8") == "previous report"
    assert not list(Path.cwd().glob(".report.html.*.tmp"))


def test_invalid_late_root_precedes_earlier_directive_failure(
    roots: tuple[Path, ...],
) -> None:
    """Typer validates all roots before any source analysis."""
    (roots[0] / "sample.py").write_text(
        "# scbc ignore[unknown-rule]\nvalue = 1\n", encoding="utf-8"
    )
    result = _invoke((*roots, Path("missing-root")))
    assert result.exit_code == 2
    assert "missing-root" in result.stderr
    assert "unknown rule" not in result.stderr
    assert not Path("report.html").exists()


@pytest.mark.parametrize(
    "options",
    [
        ["--metric", "verbosity.score"],
        ["--mode", "values"],
        ["--output-format", "html"],
        ["--report"],
        ["--min-duplicate-lines", "5"],
        ["--config", "missing.toml"],
        ["--output", "missing/report.html"],
        ["--output", "."],
        ["--reuse", "missing.html"],
        ["--reuse", "."],
    ],
)
def test_invalid_options_or_output_do_not_create_artifact(
    roots: tuple[Path, ...], options: list[str]
) -> None:
    """The command has one HTML mode and fails cleanly before publication."""
    result = _invoke(roots, *options)
    assert result.exit_code == 2
    assert result.stderr
    assert not Path("report.html").exists()


@pytest.mark.parametrize("size", [0, 1])
def test_too_few_inputs(roots: tuple[Path, ...], size: int) -> None:
    """At least two directories are required even when one directory is usable."""
    result = _invoke(roots[:size])
    assert result.exit_code == 2
    assert result.stderr
    assert not Path("report.html").exists()


@pytest.mark.parametrize("explicit", [False, True])
def test_invalid_config_does_not_create_artifact(
    roots: tuple[Path, ...], *, explicit: bool
) -> None:
    """Invalid discovered or shared explicit settings retain the usage-error contract."""
    config = Path("scb-check.toml")
    config.write_text("exclude = 42\n", encoding="utf-8")
    result = _invoke(roots, *(["--config", str(config)] if explicit else []))
    assert result.exit_code == 2
    assert result.stderr
    assert not Path("report.html").exists()


def test_failed_files_are_skipped_but_zero_sloc_is_valid(
    roots: tuple[Path, ...],
) -> None:
    """Individual parse failures warn without dropping usable or zero-SLOC snapshots."""
    (roots[1] / "sample.py").write_text("# comment only\n", encoding="utf-8")
    (roots[1] / "broken.py").write_text("def bad(:\n", encoding="utf-8")
    result = _invoke(roots)
    assert result.exit_code == 0, result.output
    assert "failed to parse file" in result.stderr
    snapshot = _payload(Path("report.html"))["snapshots"][1]
    assert snapshot["verbosity"]["files_scanned"] == 1
    assert snapshot["verbosity"]["total_loc"] == 0


def test_atomic_replace_failure_preserves_artifact_and_cleans_temporary_file(
    roots: tuple[Path, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Publication failures never leave a truncated output or temporary sibling."""

    def fail_replace(_source: Path, _target: Path) -> Path:
        raise OSError("simulated replace failure")

    output = Path("report.html")
    output.write_text("previous report", encoding="utf-8")
    monkeypatch.setattr(Path, "replace", fail_replace)
    result = _invoke(roots)
    assert result.exit_code == 2
    assert "simulated replace failure" in result.stderr
    assert output.read_text("utf-8") == "previous report"
    assert not list(Path.cwd().glob(".report.html.*.tmp"))


def test_write_failure_cleans_partial_temporary_file(
    roots: tuple[Path, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A disk error after writing starts leaves neither output nor a temporary sibling."""

    @contextmanager
    def fail_write(**options: Any) -> Iterator[Any]:  # noqa: ANN401 - IO factory test adapter
        with NamedTemporaryFile(**options) as stream:
            original_write = stream.write

            def partial_write(html: str) -> None:
                original_write(html[:10])
                raise OSError("simulated disk full")

            stream.write = partial_write
            yield stream

    monkeypatch.setattr(
        import_module("scb_check.commands.report"),
        "NamedTemporaryFile",
        fail_write,
    )
    result = _invoke(roots)
    assert result.exit_code == 2
    assert "simulated disk full" in result.stderr
    assert not Path("report.html").exists()
    assert not list(Path.cwd().glob(".report.html.*.tmp"))


_REPORT_DATA = re.compile(
    r'(<script id="report-data" type="application/json">)(.*?)(</script>)',
    re.DOTALL,
)


@pytest.fixture
def analysed(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Record every directory the report command actually analyses."""
    module = import_module("scb_check.commands.report")
    calls: list[Path] = []
    analyze = module.analyze

    def recording(path: Path, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 - transparent spy
        calls.append(path)
        return analyze(path, *args, **kwargs)

    monkeypatch.setattr(module, "analyze", recording)
    return calls


def _edit_document(path: Path, change: Any) -> None:  # noqa: ANN401 - test callback
    """Rewrite the embedded data of an existing report in place."""
    html = path.read_text("utf-8")
    match = _REPORT_DATA.search(html)
    assert match
    document = json.loads(match[2])
    change(document)
    path.write_text(
        html[: match.start(2)] + json.dumps(document) + html[match.end(2) :],
        encoding="utf-8",
    )


def test_payload_records_analysis_provenance(roots: tuple[Path, ...]) -> None:
    """Every written report states the version, flags and effective config used."""
    assert _invoke(roots).exit_code == 0
    assert _invoke(roots, "--include-all", "--output", "all.html").exit_code == 0
    Path("scb-check.toml").write_text('exclude = ["x.py"]\n', encoding="utf-8")
    assert _invoke(roots, "--disable-sg", "--output", "cfg.html").exit_code == 0
    default, everything, configured = (
        _document(Path(name))["provenance"]
        for name in ("report.html", "all.html", "cfg.html")
    )
    assert default == {
        "scb_check_version": metadata.version("scb-check"),
        "include_all": False,
        "disable_sg": False,
        "config_sha256": default["config_sha256"],
    }
    assert re.fullmatch(r"[0-9a-f]{64}", default["config_sha256"])
    assert everything == {**default, "include_all": True}
    assert configured["disable_sg"] is True
    assert configured["config_sha256"] != default["config_sha256"]


def test_reuse_analyses_only_directories_missing_from_previous_report(
    flagged_roots: tuple[Path, ...], analysed: list[Path]
) -> None:
    """Snapshots already in the previous report are taken from it, not reanalysed."""
    roots = flagged_roots
    assert _invoke(roots, "--output", "fresh.html").exit_code == 0
    assert _invoke(roots[:2], "--output", "previous.html").exit_code == 0
    analysed.clear()
    result = _invoke(
        roots, "--reuse", "previous.html", "--output", "reused.html"
    )
    assert result.exit_code == 0, result.output
    # The reused second snapshot is analysed only for the new second-third churn pair.
    assert sorted(analysed) == [roots[1], roots[2]]
    assert _document(Path("reused.html")) == _document(Path("fresh.html"))


def test_full_reuse_analyses_nothing_and_reproduces_report(
    flagged_roots: tuple[Path, ...], analysed: list[Path]
) -> None:
    """Re-rendering from a complete previous report yields the same artifact."""
    assert _invoke(flagged_roots).exit_code == 0
    analysed.clear()
    result = _invoke(
        flagged_roots, "--reuse", "report.html", "--output", "again.html"
    )
    assert result.exit_code == 0, result.output
    assert analysed == []
    assert Path("again.html").read_bytes() == Path("report.html").read_bytes()


def test_reuse_trusts_previous_report_for_changed_directories(
    roots: tuple[Path, ...], analysed: list[Path]
) -> None:
    """Snapshot contents are not fingerprinted: a reused path keeps its old report."""
    assert _invoke(roots).exit_code == 0
    (roots[0] / "sample.py").write_text("value = 1\n" * 7, encoding="utf-8")
    analysed.clear()
    result = _invoke(
        roots, "--full", "--reuse", "report.html", "--output", "reused.html"
    )
    assert result.exit_code == 0, result.output
    assert analysed == []
    assert _payload(Path("reused.html"))["snapshots"][0]["verbosity"][
        "total_loc"
    ] == 1


def test_headline_report_can_be_reused_for_full_report(
    roots: tuple[Path, ...], analysed: list[Path]
) -> None:
    """Embedded data is always complete, so plot selection is independent of reuse."""
    assert _invoke(roots, "--full", "--output", "fresh.html").exit_code == 0
    assert _invoke(roots).exit_code == 0
    analysed.clear()
    result = _invoke(
        roots, "--full", "--reuse", "report.html", "--output", "full.html"
    )
    assert result.exit_code == 0, result.output
    assert analysed == []
    full = _document(Path("full.html"))
    assert full == _document(Path("fresh.html"))
    assert "syntax.python.node_count" in {
        item["metric"] for item in full["runs"][0]["series"]
    }


def test_reuse_can_overwrite_the_report_it_reads(
    roots: tuple[Path, ...], analysed: list[Path]
) -> None:
    """The previous report is read before the new one is atomically published."""
    assert _invoke(roots[:2]).exit_code == 0
    before = _payload(Path("report.html"))["snapshots"]
    analysed.clear()
    result = _invoke(roots, "--reuse", "report.html")
    assert result.exit_code == 0, result.output
    # The reused second snapshot is analysed only for the new second-third churn pair.
    assert sorted(analysed) == [roots[1], roots[2]]
    after = _payload(Path("report.html"))
    assert after["paths"] == [str(path) for path in roots]
    assert after["snapshots"][:2] == before
    assert not list(Path.cwd().glob(".report.html.*.tmp"))


def test_reuse_with_manifest_keeps_gaps_and_ignores_other_paths(
    roots: tuple[Path, ...], tmp_path: Path, analysed: list[Path]
) -> None:
    """Only current inputs are looked up; omitted steps stay missing snapshots."""
    assert _invoke(roots).exit_code == 0
    manifest = tmp_path / "comparison.toml"
    manifest.write_text(
        'steps = ["1", "2", "3"]\n[series.sparse]\n"1" = "first"\n"3" = "third"\n',
        encoding="utf-8",
    )
    analysed.clear()
    result = _invoke(
        (), "--manifest", str(manifest), "--reuse", "report.html", "--output", "m.html"
    )
    assert result.exit_code == 0, result.output
    assert analysed == []
    run = _payload(Path("m.html"))
    assert run["paths"] == [str(roots[0]), None, str(roots[2])]
    assert run["snapshots"][1] is None
    assert next(
        item for item in run["series"] if item["metric"] == "verbosity.score"
    )["values"] == [0, None, 0]


@pytest.mark.parametrize(
    ("mismatch", "diagnostic"),
    [
        ("include_all", "include_all"),
        ("disable_sg", "disable_sg"),
        ("config", "config"),
        ("version", "scb_check_version"),
    ],
)
def test_reuse_refuses_different_provenance_before_analysis(
    roots: tuple[Path, ...],
    analysed: list[Path],
    mismatch: str,
    diagnostic: str,
) -> None:
    """Snapshots produced under other settings or code are never mixed in."""
    assert _invoke(roots).exit_code == 0
    options: list[str] = []
    if mismatch == "include_all":
        options.append("--include-all")
    elif mismatch == "disable_sg":
        options.append("--disable-sg")
    elif mismatch == "config":
        Path("scb-check.toml").write_text('exclude = ["x.py"]\n', encoding="utf-8")
    else:
        _edit_document(
            Path("report.html"),
            lambda document: document["provenance"].update(
                scb_check_version="0.0.0"
            ),
        )
    Path("out.html").write_text("existing artifact", encoding="utf-8")
    analysed.clear()
    result = _invoke(
        roots, *options, "--reuse", "report.html", "--output", "out.html"
    )
    assert result.exit_code == 2
    assert diagnostic in result.stderr
    assert "report.html" in result.stderr
    assert analysed == []
    assert Path("out.html").read_text("utf-8") == "existing artifact"


def _drop_provenance(document: dict[str, Any]) -> None:
    del document["provenance"]


def _drop_required_field(document: dict[str, Any]) -> None:
    del document["runs"][0]["snapshots"][0]["verbosity"]["total_loc"]


def _flatten_group(document: dict[str, Any]) -> None:
    document["runs"][0]["snapshots"][0]["verbosity"] = [1, 2]


def _empty_document(document: dict[str, Any]) -> None:
    document.clear()


@pytest.mark.parametrize(
    ("damage", "diagnostic"),
    [
        (_drop_provenance, "provenance"),
        (_drop_required_field, "total_loc"),
        (_flatten_group, "verbosity"),
        (_empty_document, "provenance"),
        ("not a report", "no embedded report data"),
        (
            '<script id="report-data" type="application/json">{</script>',
            "malformed",
        ),
    ],
)
def test_reuse_refuses_unusable_previous_reports(
    roots: tuple[Path, ...],
    analysed: list[Path],
    damage: Any,  # noqa: ANN401 - document edit or replacement text
    diagnostic: str,
) -> None:
    """Pre-provenance, foreign and damaged files never fall back to full analysis."""
    previous = Path("previous.html")
    if isinstance(damage, str):
        previous.write_text(damage, encoding="utf-8")
    else:
        assert _invoke(roots, "--output", str(previous)).exit_code == 0
        _edit_document(previous, damage)
    analysed.clear()
    result = _invoke(roots, "--reuse", str(previous))
    assert result.exit_code == 2
    assert diagnostic in result.stderr
    assert "previous.html" in result.stderr
    assert analysed == []
    assert not Path("report.html").exists()


# Worker processes do not see monkeypatches, so parallel tests use real analysis
# with --disable-sg and compare against the in-process --jobs 1 artifact.


def _default_jobs(paths: tuple[Path, ...], *options: str) -> Result:
    return CliRunner().invoke(
        main, ["report", *(str(path) for path in paths), *options]
    )


@pytest.mark.parametrize("jobs", [None, "0", "2"])
def test_parallel_report_matches_sequential_report(
    roots: tuple[Path, ...], jobs: str | None
) -> None:
    """The default and explicit job counts publish the --jobs 1 artifact byte for byte."""
    inputs = (roots[2], roots[0], roots[1], roots[0])
    assert _invoke(inputs, "--disable-sg", "--full").exit_code == 0
    options = ("--disable-sg", "--full", "--output", "many.html")
    result = (
        _default_jobs(inputs, *options)
        if jobs is None
        else _invoke(inputs, *options, "--jobs", jobs)
    )
    assert result.exit_code == 0, result.output
    assert Path("many.html").read_bytes() == Path("report.html").read_bytes()
    assert _payload(Path("many.html"))["paths"] == [str(path) for path in inputs]


@pytest.mark.usefixtures("roots")
def test_parallel_manifest_keeps_declared_order_gaps_and_repetitions(
    tmp_path: Path,
) -> None:
    """Values, gaps and comparisons follow the manifest, not completion order."""
    manifest = tmp_path / "comparison.toml"
    manifest.write_text(
        'steps = ["a", "b", "c"]\n'
        '[series.full]\n"a" = "third"\n"b" = "first"\n"c" = "second"\n'
        '[series.sparse]\n"a" = "second"\n"c" = "second"\n',
        encoding="utf-8",
    )
    options = ("--manifest", str(manifest), "--disable-sg", "--full")
    assert _invoke((), *options, "--output", "one.html").exit_code == 0
    result = _default_jobs((), *options, "--output", "many.html")
    assert result.exit_code == 0, result.output
    assert Path("many.html").read_bytes() == Path("one.html").read_bytes()
    full, sparse = _document(Path("many.html"))["runs"]
    loc = {
        run["name"]: next(
            item for item in run["series"] if item["metric"] == "verbosity.total_loc"
        )
        for run in (full, sparse)
    }
    assert loc["full"]["values"] == [2, 1, 3]
    assert loc["full"]["differences"] == [None, -1, 2]
    assert loc["sparse"]["values"] == [3, None, 3]
    assert loc["sparse"]["differences"] == [None, None, None]


@pytest.mark.parametrize(
    ("failing", "reported"),
    [((0, 2), 0), ((1, 2), 1), ((2,), 2)],
)
def test_parallel_unusable_snapshot_reports_earliest_and_publishes_nothing(
    roots: tuple[Path, ...],
    failing: tuple[int, ...],
    reported: int,
) -> None:
    """The earliest unusable input in declared order fails the whole report."""
    for position in failing:
        source = roots[position] / "sample.py"
        if position == reported:
            source.unlink()
        else:
            source.write_text("# scbc ignore[unknown-rule]\nvalue = 1\n")
    output = Path("report.html")
    output.write_text("existing artifact", encoding="utf-8")
    result = _invoke(roots, "--disable-sg", "--jobs", "3")
    assert result.exit_code == 2
    assert str(roots[reported]) in result.stderr
    assert "unknown" not in result.stderr
    assert result.stdout == ""
    assert output.read_text("utf-8") == "existing artifact"
    assert not list(Path.cwd().glob(".report.html.*.tmp"))


def test_parallel_reuse_only_analyses_missing_snapshots(
    roots: tuple[Path, ...], tmp_path: Path
) -> None:
    """Reused paths keep their previous snapshot; the rest come from the pool."""
    fourth = tmp_path / "fourth"
    fourth.mkdir()
    (fourth / "sample.py").write_text("value = 1\n" * 4, encoding="utf-8")
    inputs = (*roots, fourth)
    assert _invoke(inputs, "--disable-sg", "--output", "fresh.html").exit_code == 0
    assert _invoke(roots[:2], "--disable-sg", "--output", "old.html").exit_code == 0
    # Not fingerprinted: a reused directory keeps its old report even if it changes.
    (roots[0] / "sample.py").write_text("value = 1\n" * 7, encoding="utf-8")
    result = _default_jobs(
        inputs, "--disable-sg", "--reuse", "old.html", "--output", "reused.html"
    )
    assert result.exit_code == 0, result.output
    assert Path("reused.html").read_bytes() == Path("fresh.html").read_bytes()


@pytest.mark.parametrize("jobs", ["-1", "many"])
def test_invalid_jobs_is_a_usage_error(roots: tuple[Path, ...], jobs: str) -> None:
    """Job counts must be nonnegative integers; nothing is published otherwise."""
    result = _invoke(roots, "--jobs", jobs)
    assert result.exit_code == 2
    assert "--jobs" in result.stderr
    assert not Path("report.html").exists()


# Churn of each tree against the previous one, counted by hand from the files.
_CHURN_TREES = {
    "one": {"a.py": "x = 1\ny = 2\n", "b.py": "z = 1\n"},
    # a.py: y changed and w added; b.py removed (1 deleted); c.py added (1 added).
    # So 2 added, 1 changed, 1 deleted: 3 churned, and a rework share of 2 / 4.
    "two": {"a.py": "x = 1\ny = 3\nw = 4\n", "c.py": "q = 1\n"},
    # a.py loses two lines; c.py is unchanged.
    "three": {"a.py": "x = 1\n", "c.py": "# only a comment changed\nq = 1\n"},
}
_CHURN_ONE_TWO = {
    "rework_share": 0.5,
    "churned_loc_share": 0.75,
    "deleted_loc_share": 0.25,
    "files_churned_share": 1.0,
    "churned_to_deleted_ratio": 3.0,
    "total_loc": 4,
    "churned_loc": 3,
    "added_loc": 2,
    "changed_loc": 1,
    "deleted_loc": 1,
    "file_count": 2,
    "files_churned": 2,
}
_CHURN_TWO_THREE = {
    "rework_share": 1.0,
    "churned_loc_share": 0.0,
    "deleted_loc_share": 1.0,
    "files_churned_share": 0.5,
    "churned_to_deleted_ratio": 0.0,
    "total_loc": 2,
    "churned_loc": 0,
    "added_loc": 0,
    "changed_loc": 0,
    "deleted_loc": 2,
    "file_count": 2,
    "files_churned": 1,
}


@pytest.fixture
def churn_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Path]:
    """Three trees whose adjacent churn is known independently of the tool."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("scb_check.pipeline.run_sg", lambda _files, _rules_path: ())
    roots = []
    for name, files in _CHURN_TREES.items():
        root = (tmp_path / name).resolve()
        root.mkdir()
        for file, text in files.items():
            (root / file).write_text(text, encoding="utf-8")
        roots.append(root)
    one, two, three = roots
    return one, two, three


def _churn_by_pair(output: Path) -> dict[tuple[Path, Path], dict[str, Any]]:
    _, _, churn = read_report_data(output.read_text("utf-8"))
    return {pair: dict(result) for pair, result in churn}


def test_report_churn_known_values_and_diff_parity(
    churn_roots: tuple[Path, Path, Path],
) -> None:
    """Each step's churn against the previous step equals `diff`'s churn block."""
    one, two, three = churn_roots
    result = _invoke(churn_roots, "--full")
    assert result.exit_code == 0, result.output

    assert _churn_by_pair(Path("report.html")) == {
        (one, two): _CHURN_ONE_TWO,
        (two, three): _CHURN_TWO_THREE,
    }
    payload = _payload(Path("report.html"))
    assert payload["churn"] == [None, _CHURN_ONE_TWO, _CHURN_TWO_THREE]
    for before, after in ((one, two), (two, three)):
        diff = CliRunner().invoke(
            main, ["diff", str(before), str(after), "--output-format", "json"]
        )
        assert diff.exit_code == 0, diff.output
        assert _churn_by_pair(Path("report.html"))[before, after] == json.loads(
            diff.stdout
        )["churn"]
    series = {item["metric"]: item for item in payload["series"]}
    assert series["churn.deleted_loc"]["values"] == [None, 1, 2]
    assert series["churn.deleted_loc"]["differences"] == [None, None, None]


def test_repeated_directory_has_zero_churn(
    churn_roots: tuple[Path, Path, Path],
) -> None:
    """A tree repeated at adjacent steps has churned and deleted nothing."""
    _, two, _ = churn_roots
    assert _invoke((two, two)).exit_code == 0
    assert _payload(Path("report.html"))["churn"] == [
        None,
        {
            "rework_share": None,
            "churned_loc_share": 0.0,
            "deleted_loc_share": 0.0,
            "files_churned_share": 0.0,
            "churned_to_deleted_ratio": None,
            "total_loc": 4,
            "churned_loc": 0,
            "added_loc": 0,
            "changed_loc": 0,
            "deleted_loc": 0,
            "file_count": 2,
            "files_churned": 0,
        },
    ]


@pytest.mark.usefixtures("churn_roots")
def test_manifest_gap_interrupts_churn_on_both_sides(tmp_path: Path) -> None:
    """Churn never bridges a missing snapshot to an earlier available one."""
    manifest = tmp_path / "comparison.toml"
    manifest.write_text(
        'steps = ["1", "2", "3", "4"]\n'
        '[series.gap]\n"1" = "one"\n"2" = "two"\n"4" = "three"\n'
        '[series.full]\n"2" = "one"\n"3" = "two"\n"4" = "three"\n',
        encoding="utf-8",
    )
    result = _invoke((), "--manifest", str(manifest))
    assert result.exit_code == 0, result.output
    gap, full = _document(Path("report.html"))["runs"]

    assert gap["churn"] == [None, _CHURN_ONE_TWO, None, None]
    assert full["churn"] == [None, None, _CHURN_ONE_TWO, _CHURN_TWO_THREE]
    share = next(
        item for item in gap["series"] if item["metric"] == "churn.rework_share"
    )
    assert share["values"] == [None, 0.5, None, None]


def test_reuse_of_identical_run_takes_churn_without_analysis(
    churn_roots: tuple[Path, Path, Path], analysed: list[Path]
) -> None:
    """Every adjacent pair is in the previous report, so nothing is analysed."""
    assert _invoke(churn_roots).exit_code == 0
    analysed.clear()
    result = _invoke(churn_roots, "--reuse", "report.html", "--output", "again.html")
    assert result.exit_code == 0, result.output
    assert analysed == []
    assert _churn_by_pair(Path("again.html")) == _churn_by_pair(Path("report.html"))
    assert _payload(Path("again.html"))["churn"] == [
        None,
        _CHURN_ONE_TWO,
        _CHURN_TWO_THREE,
    ]


def test_reuse_with_new_adjacent_pairs_still_measures_churn(
    churn_roots: tuple[Path, Path, Path], analysed: list[Path]
) -> None:
    """Pairs missing from the previous report are measured from the trees."""
    one, _, three = churn_roots
    assert _invoke((one, three), "--output", "previous.html").exit_code == 0
    analysed.clear()
    result = _invoke(churn_roots, "--reuse", "previous.html")
    assert result.exit_code == 0, result.output
    assert _payload(Path("report.html"))["churn"] == [
        None,
        _CHURN_ONE_TWO,
        _CHURN_TWO_THREE,
    ]
    # Two is analysed for its snapshot; one and three only for churn, once each.
    assert sorted(analysed) == sorted(churn_roots)


def test_reuse_of_report_without_churn_measures_every_pair(
    churn_roots: tuple[Path, Path, Path], analysed: list[Path]
) -> None:
    """A report written before churn was embedded still yields correct churn."""
    assert _invoke(churn_roots, "--output", "fresh.html").exit_code == 0
    assert _invoke(churn_roots, "--output", "previous.html").exit_code == 0

    def drop_churn(document: dict[str, Any]) -> None:
        for run in document["runs"]:
            del run["churn"]

    _edit_document(Path("previous.html"), drop_churn)
    analysed.clear()
    result = _invoke(churn_roots, "--reuse", "previous.html")
    assert result.exit_code == 0, result.output
    assert sorted(analysed) == sorted(churn_roots)
    assert _document(Path("report.html")) == _document(Path("fresh.html"))
