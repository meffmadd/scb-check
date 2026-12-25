# CLI reference

## Commands

```bash
scb-check check PATH                       # location-level findings
scb-check check PATH --output-format json  # numerical metric report
scb-check check PATH --report              # shortcut for JSON output
scb-check check PATH -v                    # info logging; -vv for debug
scb-check check PATH --config FILE         # explicit configuration
scb-check check PATH --include-all         # include normally suppressed findings and gitignored files
scb-check check PATH --disable-sg          # skip ast-grep subprocess findings
scb-check check PATH --min-duplicate-lines N  # minimum duplicated SLOC for displayed groups
scb-check rule RULE_ID                     # bundled YAML or structural rule metadata
scb-check diff TREE_A TREE_B               # before / after / signed differences, then churn
scb-check diff TREE_A TREE_B --output-format json
scb-check report TREE_A TREE_B TREE_C      # offline report.html, with churn between steps
scb-check report TREE_A TREE_B TREE_C --output changes.html
scb-check report TREE_A TREE_B TREE_C --full  # plot every field, not only headlines
```

Every command accepts `--help`. See [comparing snapshots](comparing-snapshots.md) for a task-oriented guide, [configuration](configuration.md) for settings and source directives, and the [JSON reference](report-fields.md) for numerical output.

## Source discovery

For `check`, `PATH` may be a file or directory; `diff` and `report` accept directories only. Directories are walked for supported source files:

| Language | Suffixes |
| --- | --- |
| Python | `.py`, `.pyw` |
| Rust | `.rs` |
| JavaScript | `.js`, `.mjs`, `.cjs` |
| TypeScript | `.ts` |
| Zig | `.zig` |
| Haskell | `.hs` |
| C++ | `.cpp`, `.cc`, `.cxx`, `.c++`, `.hpp`, `.hh`, `.hxx` |

Directory discovery respects `.gitignore` globs by default. `--include-all` includes gitignored supported files plus ignored, lower-severity, and boundary-suppressed findings. Configured excludes and default excluded directories still apply.

Ast-grep rules, structural rules, and source directives are Python-only. Other supported languages participate in SLOC totals, clone detection, cyclomatic erosion, and cognitive erosion. Semantic coupling measurements have [Python-first, partial coverage](metrics.md#partial-metric-interpretation).

Individual read/parse failures warn and skip within their own analysis. Each snapshot needs at least one successfully parsed eligible file; parsed zero-SLOC files are valid. Invalid directives fail the run unless `--include-all` is used. Optional ast-grep failures degrade without aborting analysis.

## Check findings

Human output shows location-level findings with source context. JSON output contains measurements rather than a findings list.

Clone detection only emits duplicated syntax blocks with at least two executable body statements. Function signatures, comments, blanks, and Python docstrings do not satisfy that threshold; displayed clone line counts and `--min-duplicate-lines` still use duplicated SLOC in the clone span.

`scb-check` tries a global `sg` executable first. If it is missing or fails, it falls back to the `ast-grep-cli` executable installed with the package. `--disable-sg` skips these subprocess findings, not clone detection or structural rules.

`SCB_CHECK_EXTRA_SLOP_RULES` accepts a `:`-separated list of YAML paths to layer local ast-grep rules on top of the bundled set.

## Comparing source trees

`scb-check diff TREE_A TREE_B` runs a full check analysis of each directory, including plain directories outside any Git repository. `TREE_A` is the earlier snapshot; `TREE_B` is the later snapshot. Every delta is **after minus before**, including negative and zero values. The default human summary shows both resolved roots and before/after/diff columns for all scores, underlying counts, complexity masses, and syntax counts.

One configuration applies to both analyses: discovered from the current working directory, or selected with `--config FILE`. Tree-local configs are not loaded separately. Discovery uses each tree's applicable `.gitignore` files and ordinary check exclusion semantics. `--include-all` has its full check meaning on both sides; `--disable-sg` disables ast-grep on both sides. Logging uses `-v` / `--verbosity` and `-vv` as with `check`.

There is no `--report` alias, duplicate-display option, or threshold gate. Failures skip independently within each analysis, without dropping the readable counterpart in the other tree. An unusable side fails the comparison without a partial payload on stdout.

After the comparison table, `diff` prints a churn block: the relative code churn of `TREE_B` against `TREE_A`, as shares of changed and deleted SLOC and of changed files. Unlike the before/after/diff columns, it pairs files: by path relative to each tree root, with no rename or move detection, so a moved file counts as one removed and one added file. It compares the two directories only; it reads no Git history. A file that fails to parse on one side counts as added or removed.

See [diff JSON fields](report-fields.md#diff-json-fields) for the output contract, including the [churn fields](report-fields.md#churn-fields), and [metric interpretation](metrics.md#interpreting-trajectories) for why snapshot differences are not churn and why neither is a quality judgment.

## Plot reports

`scb-check report PATH... [OPTIONS]` creates a self-contained HTML report from at least two source directories in supplied order. Inputs are source trees, not saved JSON or Git revisions; [`--reuse`](#reusing-a-previous-report) can take the already computed snapshots of those trees from an earlier report. Repeated paths remain separate positions; inputs are neither sorted nor deduplicated.

| Option | Behavior |
| --- | --- |
| `--manifest FILE` | TOML manifest of named series aligned by explicit steps; cannot be combined with positional paths. |
| `--output PATH` | HTML destination; defaults to `report.html` in the current directory. |
| `--config FILE` | Shared settings file; otherwise discover settings from the current directory. |
| `--include-all` | Include gitignored files and normally suppressed findings for every input. |
| `--disable-sg` | Skip ast-grep checks for every input. |
| `--full` | Plot every report field, including supporting measurements; by default only headline fields are plotted. |
| `--reuse FILE` | Take snapshots and churn from a previous report written by `scb-check report` where it holds them for the same directories, analysing only what is missing. See [reusing a previous report](#reusing-a-previous-report). |
| `--jobs N` | Analyse up to `N` snapshots at once in separate processes. Defaults to `0`, which uses every available CPU; `--jobs 1` analyses in the main process, one snapshot at a time. Results do not depend on `N`. See [parallel analysis](#parallel-analysis). |
| `-v` / `--verbosity` | Info logging; repeat as `-vv` for debug logging. |
| `--help` | Show usage. |

### Manifest

`scb-check report --manifest comparison.toml --output comparison.html` accepts one or more named series. A single-series manifest produces the same values and changes as equivalent positional inputs:

```toml
steps = ["1", "2", "3"]

[series.eve_industry]
"1" = "eve_industry/checkpoint_1/snapshot"
"2" = "eve_industry/checkpoint_2/snapshot"
"3" = "eve_industry/checkpoint_3/snapshot"
```

Multiple series share those exact step identifiers and their declared order:

```toml
steps = ["1", "2", "3"]

[series.problem-1]
"1" = "run/problem-1/checkpoint_1/snapshot"
"2" = "run/problem-1/checkpoint_2/snapshot"
"3" = "run/problem-1/checkpoint_3/snapshot"

[series.problem-2]
"1" = "run/problem-2/checkpoint_1/snapshot"
"3" = "run/problem-2/checkpoint_3/snapshot"
```

Relative source paths resolve against the manifest's directory, not the working directory. Steps must be a nonempty list of unique, nonempty strings; `series` must contain named tables mapping declared steps to nonempty directory paths. Omitted entries are missing snapshots, never zeros. Explicit invalid paths, undeclared steps, malformed TOML, and unknown top-level keys are errors before analysis. An explicitly configured snapshot must still contain usable source.

Missing snapshots interrupt plotted lines and are omitted from trend coefficients; they are never interpolated.

### Analysis and output

One configuration and equal analysis flags apply to every snapshot, with ordinary `check`/`diff` semantics. Tree-local configs are not loaded separately. By default, exclusions and suppressions apply and ast-grep runs normally. `--include-all` includes ignored, informational, and boundary-suppressed findings, but configured excludes and default excluded directories still apply.

#### Parallel analysis

By default, snapshots that need analysis are analysed in worker processes, one per available CPU (`--jobs 0`), or at most `N` with `--jobs N`; each directory is analysed once even when it repeats. A snapshot needs analysis unless it is [reused](#reusing-a-previous-report) together with the churn of every neighboring pair it belongs to. A pool is started only when at least two snapshots need analysis, and `--jobs 1` keeps all analysis in the main process. The report is byte-identical for every `N`: order, gaps, and comparisons follow the declared inputs, not completion order. If any snapshot is unusable, snapshots not yet started are cancelled, the earliest failing input in declared order is reported, and nothing is published. Each worker runs its own ast-grep process and holds one snapshot's analysis, so peak memory grows with `N`; lower `--jobs` if memory is tight. Worker log messages go to stderr directly and may interleave.

By default, each metric's declared [headline fields](report-fields.md#check-json-report-fields) get one line plot of their values; syntax has none. With `--full`, every field in the full check report, including populations, totals, sums, and per-language fields, gets a plot. Both modes apply the same selection to every series, and the embedded report data always contain complete snapshots, comparisons, and churn. The x-axis is evenly spaced, not elapsed time. Positional labels include index and directory basename; manifest labels are the declared steps. Hover shows the series, input label, plotted value with its unit, and the series' Kendall τ-b. Full resolved paths appear once in a collapsed **Source directories** list; there are no per-plot tables.

Metrics are organized into collapsible groups such as `cbo`, containing fields such as `cbo.mean`; with `--full`, the `syntax` group contains fields such as `syntax.python.node_count`. Groups start collapsed; click the group heading (or use the keyboard) to expand or collapse the whole group. These native disclosures work without JavaScript; charts still require it. Each metric plots one line per series without a legend.

After the snapshot groups, a `churn` group plots [relative code churn](report-fields.md#churn-fields) between neighboring steps. The value at a step is the churn of that step's directory against the directory at the previous declared step of the same series, counted exactly as `scb-check diff PREVIOUS CURRENT` with the same configuration and flags would report it; a path repeated at adjacent steps has zero churn. The first step has no churn. A missing snapshot leaves a churn gap at its own step and at the next one: churn is never measured against an earlier available snapshot. By default the group plots churn's headline field, `churn.rework_share`: of the lines a step added, changed, or deleted, the share that changed or deleted existing lines. `--full` plots all twelve churn fields, including the relative churn measures M1, M2, M3, and M7.

#### Trend summaries

Each plotted field, churn fields included, has a monotonic-trend summary using Kendall τ-b, correlating a series' values with declared step order. Summaries of headline fields appear beside the field name in the collapsed group heading, so they are readable without expanding the group; other fields plotted with `--full` show theirs in the plot heading. Missing observations are omitted; constant series and series with fewer than two observations have undefined τ, displayed as `N/A`. One series shows its own `τ`. Multiple series show:

- the signed, equally weighted **mean** and **median** of the defined coefficients, with the number of contributing series out of all declared series. Opposing trends can cancel;
- a **flat-adjusted mean and median** that also count constant series with at least two observations as zero, with their own contributor count. Series with fewer than two observations stay excluded.

These summaries are descriptive, not significance tests. The embedded report data carries the same numbers under `summaries`, alongside each series' raw values, adjacent differences, and coefficient. Churn series have no adjacent differences: churn already measures change between steps and is not subtracted again.

Unavailable values, including churn at the first step, are gaps, not zeros or interpolated lines; isolated observations remain dots. Language fields cover the union of inputs, but absent snapshot language counts remain unavailable. Explicit `null` propagates. Fractions display as percentages; counts, masses, and dimensionless ratios retain metric-owned units.

Plotly.js is embedded once, with no CDN or network requirement. Plots and hover require JavaScript; without it, the page explains this requirement and source directories remain accessible. Output is always HTML. `--full` is the only plot-selection option, and `--reuse` the only way to skip analysis: there is no per-metric selection, automatic cache, `--output-format`, `--report` alias, `--min-duplicate-lines`, threshold gate, Git traversal, or browser launch.

Every input needs successfully parsed eligible source; parsed zero-SLOC files are valid. Individual read/parse failures warn and skip normally, but an unusable snapshot is never silently dropped. Only complete HTML is published, atomically; failure preserves any existing artifact. The output parent must already exist. See [ordered plot reports](architecture.md#ordered-plot-reports) for reporting internals and partial-coverage limits.

### Reusing a previous report

`--reuse PREVIOUS.html` makes `report` take each snapshot from a report that `scb-check report` wrote earlier instead of analysing its directory again. Use it to re-render after template or plot changes, where every snapshot is reused and the run takes about a second, or to extend an ongoing benchmark, where only newly finished checkpoints are analysed:

```bash
scb-check report --manifest run.toml --include-all --output run.html
# later, after more checkpoints finish and are added to run.toml:
scb-check report --manifest run.toml --include-all --reuse run.html --output run.html
```

A snapshot is reused when its resolved directory path appears in the previous report with a snapshot; every other directory in the current inputs is analysed normally. Paths found only in the previous report are ignored, and omitted manifest steps stay missing snapshots. Reused snapshots pass the same completeness checks as freshly computed ones. Plot selection is independent: the embedded data always holds every field, so a headline report can be reused for a `--full` one. `--output` may name the reused file itself, because the new report is published atomically after rendering.

Churn is reused per pair of neighboring directories: a step's churn is taken from the previous report when that report holds churn for exactly the same earlier and later resolved paths. Otherwise it is computed, and a directory whose snapshot was reused is analysed again for that purpose, with the same configuration, flags, and completeness checks. Reusing a report with the same neighboring pairs therefore analyses nothing; reusing an older report without churn, or one in which a step's neighbor has changed, analyses just the directories whose churn it lacks. Missing churn in the previous report never becomes a gap.

Every report records its provenance in the embedded data: the scb-check version, the `--include-all` and `--disable-sg` flags, and a SHA-256 identity of the effective configuration (including the configuration's base directory, so running without a config file from another working directory counts as a different configuration). Reuse is refused with exit code `2`, before any analysis starts, when any of these differ from the current run; the message names each difference. Reports written before provenance was recorded, files without embedded report data, and malformed data are refused the same way. A refused report never falls back to analysing everything; run without `--reuse` to regenerate.

Reuse trusts the previous report. Snapshot contents are not fingerprinted, so neither a reused snapshot nor reused churn reflects files that changed inside a reused directory, and a version match cannot detect uncommitted changes to scb-check itself. Regenerate without `--reuse` after either.

## Exit codes

| Command | `0` | `1` | `2` |
| --- | --- | --- | --- |
| `check` | No findings | Any finding: clones, ast-grep hits, structural findings, or high-complexity functions | Usage, configuration, input, or directive errors |
| `rule` | Rule displayed | Not used | Usage or unknown rule errors |
| `diff` | Successful comparison, regardless of findings or delta signs | Not used | Invalid paths/config/options/directives or a side without successfully parsed eligible files |
| `report` | Successful generation, regardless of findings | Not used | Usage, input, configuration, or output errors, including refused `--reuse` reports |

Failures print to stderr. `diff` produces no partial comparison on failure; `report` preserves any existing output artifact.
