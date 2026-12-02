# AGENTS.md

`scb-check` is a Python CLI that implements various code-quality metrics to explore how code changes over time. It measures source snapshots, compares their results, and plots ordered checkpoints. Entrypoints: `scb-check check PATH`, `scb-check diff TREE_A TREE_B`, and `scb-check report PATH...` → [`src/scb_check/cli.py`](src/scb_check/cli.py).

See [README.md](README.md) for project purpose, checkout installation, and quick usage. Detailed user guides and reference live in [docs/index.md](docs/index.md).

See [docs/index.md](docs/index.md) for maintainer guides:

- [Architecture](docs/architecture.md): pipeline shape, module boundaries, vocabulary, and scoring-sensitive invariants.
- [Metric index](docs/metrics.md): implementation links; metric docstrings own definitions, counting policies, limitations, and sources.
- [Add or extend a metric](docs/adding-a-metric.md): behavioral tests, extracted facts, and report composition.
- [Tree walking](docs/tree-walking.md): how source becomes IR, directives, semantic context, and rule inputs.
- [Development](docs/development.md): current implementation status and common change approaches.

Keep these docs up to date. When behavior, scoring, CLI contracts, source directives, tree walking, structural rules, reporting, or extension points change, update the relevant guide in the same commit.

## Gotchas (read first)

- **`ty` is the type checker, not mypy.** Run `uv run ty check .`.
- **ast-grep subprocess**: `run_sg` tries a global `sg` binary first, then falls back to package-managed ast-grep executables next to Python if global `sg` is missing or fails. Tests monkeypatch `scb_check.pipeline.run_sg` (where it's imported) to avoid this — follow that pattern instead of invoking `sg` in tests. Python ast-grep rules run only on Python files.
- **Verbosity is a union**, not a sum. Clone lines ∪ ast-grep lines per file, intersected with SLOC lines. Don't double-count. `verbosity.ast_grep_score` is the clone- and structural-free second headline (ast-grep SLOC lines / total SLOC). Non-Python languages currently contribute clone LOC only.
- **Reports are read-only data.** `AnalysisResult` is the pipeline output; `Report` and `MetricResult` are mapping aliases with flat `int | float | None` values. Metric classes in `metrics/` subclass `Metric` and own calculations, fields, units, and headline fields; reporting explicitly composes them. See the [report-comparison interface](docs/architecture.md#report-comparison-interface) when changing reporting contracts and the [JSON report schema](docs/report-fields.md#check-json-report-fields) for canonical fields.
- **Diff compares full check reports.** Commands run independent `analyze` calls with one config and equal options; `compute_diff_report` composes `before` / `after` / `diff` reports. Deltas are signed later minus earlier, not churn. Only absent dotted per-language syntax fields zero-fill; explicit `None` propagates and missing required fields are errors. Each side needs successfully parsed eligible files; failures skip independently, and zero-SLOC files remain valid. Keep standalone-check parity and known-delta CLI coverage current in `tests/test_diff_cli.py`.
- **Ordered HTML reports** accept positional directories or a TOML `--manifest` of named series aligned by declared steps, plotting each metric's headline values (every field with `--full`) with Kendall τ-b trend summaries. Validate all explicit paths before analysis; omitted steps are gaps. Commands own path/config validation, snapshot analysis, and atomic artifact IO; reporting owns trend composition and rendering. Apply one configuration and equal analysis flags to every input. `--reuse PREVIOUS.html` takes snapshots from an earlier report only when its embedded provenance (version, flags, config identity) matches, refusing otherwise before analysis; it trusts that report's contents. Generation exits `0`/`2`, regardless of findings. See [CLI defaults](docs/cli.md#plot-reports) and [reporting boundaries](docs/architecture.md#ordered-plot-reports) when changing this feature.
- **Dataclasses are `frozen=True, slots=True`** (see [`src/scb_check/models.py`](src/scb_check/models.py)). Pass tuples across module boundaries, not lists.

## Workflow (every change)

1. Write **behavioral** tests — assert observable behavior, not rendering strings or call order.
2. Implement the changes.
3. Follow the workflow:
```bash
uv run ruff check --fix .
uv run ty check .
uv run pytest
uv run scb-check check .            # ty/ruff like reporting
uv run vulture
```

4. Update affected documentation and AGENTS.md files. Keep README and `docs/` synchronized with current behavior and approaches.

Single test: `uv run pytest tests/test_cli.py::test_name`. Tests run in parallel (`-n auto` from `pyproject.toml`); add `-n 0` for one process, which `-s` and a debugger need.

## Layout

The package separates these responsibilities. Before editing in one, read its `AGENTS.md` — those rules win over anything inferred from surrounding code.

- [`src/scb_check/`](src/scb_check/AGENTS.md): Main module for the codebase.
- [`src/scb_check/analysis/`](src/scb_check/analysis/AGENTS.md): source → findings (clones, astgrep, shared source IO)
- [`src/scb_check/metrics/`](src/scb_check/metrics/AGENTS.md): extracted facts → measurements and units
- [`src/scb_check/reporting/`](src/scb_check/reporting/AGENTS.md): report composition, comparison, serialization, and rendering
- [`src/scb_check/commands`](src/scb_check/commands/AGENTS.md): the command implementations for the CLI.
- [`docs/`](docs/AGENTS.md): maintainer guides for architecture, tree walking, development status, and change approaches.
- [`autoresearch/`](autoresearch/AGENTS.md): rule-discovery experiment tooling (#38), outside the package; imports scb-check as a library and never changes `src/`.

- Top level (boundaries): [`cli.py`](src/scb_check/cli.py), [`pipeline.py`](src/scb_check/pipeline.py), [`config.py`](src/scb_check/config.py), [`walker.py`](src/scb_check/walker.py), [`logging.py`](src/scb_check/logging.py); shared dataclasses in [`models.py`](src/scb_check/models.py).

Tests mirror this layout: [`tests/analysis/`](tests/analysis/), [`tests/metrics/`](tests/metrics/), [`tests/reporting/`](tests/reporting/), and boundary tests at `tests/` root.

# Philosophy

Pydantic AI is meant to be a light-weight library that any Python developer who wants to work with LLMs and agents (whether simple or complex) should feel no hesitation to pull into their project. It's not meant to be everything to everyone, but it should enable people to build just about anything.

As such, we prefer strong primitives, powerful abstractions, and general solutions and extension points that enable people to build things that we hadn't even thought of, over narrow solutions for specific use cases, opinionated solutions that push a particular approach to agent design that hasn't yet stood the test of time, or generally "every single possible battery included" solutions that make the library unnecessarily bloated.

# Coding Guidelines

When generating or reviewing code anywhere in this repo, always read [agent_docs/index.md](agent_docs/index.md) and follow/enforce those guidelines. Don't forget to read the linked "topic guides" when appropriate.

Additionally, always read the directory-specific instructions when working in those directories:

- [docs/AGENTS.md](docs/AGENTS.md)
- [pydantic_ai_slim/pydantic_ai/AGENTS.md](pydantic_ai_slim/pydantic_ai/AGENTS.md)
- [pydantic_ai_slim/pydantic_ai/builtin_tools/AGENTS.md](pydantic_ai_slim/pydantic_ai/builtin_tools/AGENTS.md)
- [pydantic_ai_slim/pydantic_ai/models/AGENTS.md](pydantic_ai_slim/pydantic_ai/models/AGENTS.md)
- [tests/AGENTS.md](tests/AGENTS.md)