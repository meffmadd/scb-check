# JSON report reference

## Check JSON report fields

`scb-check check PATH --output-format json` returns a report object with fourteen metric groups. [Churn fields](#churn-fields), which measure one tree against another, are not among them. Each group is a flat object of numerical values or `null`, with no `data` wrapper or flat compatibility aliases.

| Metric group | Result fields | Headline fields |
| --- | --- | --- |
| `verbosity` | `score`, `ast_grep_score`, `files_scanned`, `total_loc`, `flagged_loc`, `clone_loc`, `ast_grep_flagged_loc`, `structural_rule_loc`, `structural_rule_findings` | `score`, `ast_grep_score` |
| `erosion` | `score`, `total_functions`, `high_cc_functions`, `total_mass`, `high_cc_mass` | `score` |
| `cog_erosion` | `score`, `total_functions`, `high_cog_functions`, `total_cog_mass`, `high_cog_mass` | `score` |
| `syntax` | `tree_count`, `node_count`, plus `<language>.tree_count` and `<language>.node_count` | (none) |
| `cbo` | `measured_classes`, `unavailable_classes`, `sum`, `mean`, `max` | `mean`, `max` |
| `rfc` | `measured_classes`, `unavailable_classes`, `sum`, `mean`, `max` | `mean`, `max` |
| `mpc` | `measured_classes`, `unavailable_classes`, `sum`, `mean`, `max` | `mean`, `max` |
| `callers` | `measured_callables`, `unavailable_callables`, `sum`, `mean`, `max`, `same_module_sum`, `cross_module_sum` | `mean`, `max` |
| `dac` | `measured_classes`, `unavailable_classes`, `sum`, `mean`, `max` | `mean`, `max` |
| `cic` | `measured_classes`, `unavailable_classes`, `sum`, `mean`, `max` | `mean`, `max` |
| `ric` | `measured_pairs`, `unavailable_pairs`, `mean`, `max` | `mean`, `max` |
| `ca` | `measured_categories`, `unavailable_categories`, `sum`, `mean`, `max` | `mean`, `max` |
| `ce` | `measured_categories`, `unavailable_categories`, `sum`, `mean`, `max` | `mean`, `max` |
| `module_call_dependencies` | `measured_modules`, `unavailable_modules`, `incoming_sum`, `incoming_mean`, `incoming_max`, `outgoing_sum`, `outgoing_mean`, `outgoing_max` | `incoming_mean`, `incoming_max`, `outgoing_mean`, `outgoing_max` |

Syntax counts cover parsed Tree-sitter trees and their nodes. Dotted per-language names such as `python.node_count` are single flat keys, not nested objects. Only languages present in that snapshot appear. Group, field, and language ordering is deterministic.

Each metric class declares its headline fields in the order shown; every other field is a supporting measurement. Headlines only select what [HTML reports](cli.md#plot-reports) plot by default. Check and diff JSON always contain every field. See [interpreting headlines](metrics.md#interpreting-headlines) for what headlines do and do not mean.

Verbosity `score` divides the union of clone, ast-grep, and structural-rule SLOC lines by `total_loc`; `ast_grep_score` divides `ast_grep_flagged_loc` alone by `total_loc`. Because ast-grep matches within one file's syntax tree, `ast_grep_score` can be measured for a lone file or code fragment passed to `check`.

Scores use fractional units. Counts and complexity masses retain their numerical units. Values are finite numbers or `null`; `null` means unavailable or undefined, not zero. Existing zero-denominator scores remain zero, including zero-SLOC verbosity and zero-mass erosion. Human check output remains location-level findings with source context.

### Coupling summaries

Population fields count measured and unavailable entities separately. Summary fields include measured zero values and exclude unavailable entities. With no measured population, every summary is `null`.

Except for RIC, `sum` adds per-entity counts, `mean` divides that sum by the measured population, and `max` selects the largest per-entity count. Directional module fields apply this separately to incoming and outgoing counts, as `incoming_*` and `outgoing_*`.

These summaries are partial even though their keys carry no `partial` prefix: they count supported static evidence and may omit unknown relationships, so an observed zero does not establish absence.

| Group | Population unit | Per-entity summary unit | Aggregation details |
| --- | --- | --- | --- |
| `cbo` | Classes | Partners per class | Sum counts class–partner incidences; each undirected pair contributes twice. |
| `rfc` | Classes | Methods | Sum counts class–response incidences. |
| `mpc` | Classes | Call sites | Sum adds per-class call-site counts. |
| `callers` | Functions/methods (`functions`) | Callers | Sum counts caller–destination pairs, not globally distinct callers. Same-/cross-module sums partition the total. |
| `dac` | Classes | Attributes | Sum adds per-class attribute counts. |
| `cic` | Classes | Occurrences | Sum adds per-class physical ancestor-member occurrence counts. |
| `ric` | Method/comparison-class pairs (`pairs`) | Dimensionless `ratio` | Mean/max summarize measured pair ratios, including zero-use pairs. No ratio sum or pooled ratio; ratios are not percentages. |
| `ca` | Class-bearing module categories | Client classes | Sum counts category–client incidences. |
| `ce` | Class-bearing module categories | Source classes | Sum counts category–source incidences. |
| `module_call_dependencies` | Modules | Neighbors per module | Sums count directional module–neighbor incidences. Measured directional sums can differ when known target modules are unavailable. |

Project aggregates are analyzer conventions. Structured per-entity diagnostics are separate from numerical JSON reports. RIC check/diff aggregates count zero-use pairs arithmetically without building the full diagnostic Cartesian product.

For per-entity counting, availability, and provenance, follow the implementation links in the [metric index](metrics.md). See [partial metric interpretation](metrics.md#partial-metric-interpretation) for the meaning of partial zero and unavailable results.

## Diff JSON fields

`scb-check diff TREE_A TREE_B --output-format json` returns:

- `tree_a`, `tree_b`: resolved directory paths, separate from measurements.
- `before`, `after`: each preserves the complete [check JSON report structure](#check-json-report-fields).
- `diff`: the same metric groups and fields with signed differences, including zeros, without per-field delta suffixes. Dotted syntax fields cover the sorted language union; only absent per-language counts contribute zero for subtraction. The snapshots remain unchanged and equal standalone check JSON with identical settings.
- `churn`: relative code churn between the two trees, described [below](#churn-fields).

If either operand is `null`, its difference is `null`, including two null operands. Missing required groups or fields are report-contract errors, not zeros. The comparison key is `diff`; there is no `delta` alias.

Scores and score deltas use fractional units in JSON. A score changing from `0.20` to `0.15` has delta `-0.05`. Human output displays scores as percentages and their differences as percentage points (`-5.00 percentage points`), not relative percentage changes. Counts and masses retain their existing units. Human output labels unavailable values explicitly rather than displaying them as zero.

### Churn fields

`churn` is a flat object of a rework share, the relative code churn measures M1, M2, M3, and M7 of Nagappan & Ball (2005), and their counts. Every SLOC line touched between the two trees is added (new, replacing nothing), changed (an existing line rewritten), or deleted (an existing line removed). `diff` reports it as a top-level object, and HTML reports plot it between neighboring steps. Unlike `diff`, which subtracts two reports and pairs no files, `churn` pairs files by path relative to each tree root and compares their SLOC lines. `TREE_A` is the baseline and `TREE_B` the new version; swapping them does not negate the values.

| Field | Meaning | Unit |
| --- | --- | --- |
| `rework_share` | `(changed_loc + deleted_loc) / (added_loc + changed_loc + deleted_loc)`: share of touched lines that rewrote or removed existing code | fraction |
| `churned_loc_share` | M1: `churned_loc / total_loc` | fraction |
| `deleted_loc_share` | M2: `deleted_loc / total_loc` | fraction |
| `files_churned_share` | M3: `files_churned / file_count` | fraction |
| `churned_to_deleted_ratio` | M7: `churned_loc / deleted_loc` | ratio |
| `total_loc` | SLOC in `TREE_B`; equals `after.verbosity.total_loc` | lines |
| `churned_loc` | `added_loc + changed_loc`, the paper's churned LOC | lines |
| `added_loc` | New SLOC that replace nothing | lines |
| `changed_loc` | Existing SLOC that were rewritten | lines |
| `deleted_loc` | Existing SLOC that were removed | lines |
| `file_count` | Files in `TREE_B`; equals `after.verbosity.files_scanned` | files |
| `files_churned` | `TREE_B` files with any added, changed, or deleted SLOC | files |

`rework_share` is the declared headline field, which HTML reports plot by default: `0` when a step only appends, `1` when it only rewrites or removes. It is this tool's ratio of the three counts; in the paper's terms its denominator is the "lines worked on" (churned plus deleted LOC). Unlike M1 it does not depend on the size of the later tree. M1, M2, M3, and M7 are supporting fields. `rework_share` and `files_churned_share` lie within `[0, 1]`; `deleted_loc_share` can exceed `1`. Undefined ratios are `null`, never `0` or infinity: `rework_share` when no line was added, changed, or deleted, M1 and M2 when `total_loc` is `0`, M3 when `file_count` is `0`, and M7 when `deleted_loc` is `0`. Identical trees give zero counts, `0.0` for M1–M3, and `null` for `rework_share` and M7. Human `diff` output prints these rows after the comparison table, with fractions as percentages.

`churn` is not a `Report` metric group: it is absent from check JSON, from `before`, `after`, and `diff`, and from the `snapshots` and `comparisons` embedded in HTML reports. An HTML report instead plots it as a separate `churn` group of `churn.<field>` series after the snapshot groups, and embeds it as each run's `churn` list, aligned with the steps: an object with these fields at a step whose own and previous declared step both have a snapshot, `null` elsewhere, including the first step. Each object equals the `churn` of `scb-check diff` for that pair of directories with the same settings. See [plot reports](cli.md#plot-reports).

Line comparison, rename handling, the treatment of added, removed, and unparsable files, and the measures not implemented are canonical in the [`Churn` docstrings](../src/scb_check/metrics/churn.py).

See the [CLI reference](cli.md) for input handling and exit codes, and [metric interpretation](metrics.md) for what changes do and do not mean.
