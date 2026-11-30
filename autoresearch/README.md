# autoresearch

Tooling for the rule-discovery experiment designed in issue #38. This directory
sits outside the scb-check package and changes nothing in it. It imports
scb-check as a library from the repository's uv environment.

Slice 1 (#39) is the offline **scorer**. It measures how steadily
`verbosity.ast_grep_score` rises across the checkpoints of benchmark report
manifests for any set of ast-grep rules. Each snapshot is analysed once and
stored; after that, scoring a rule set takes about a second.

Everything the scorer writes goes under `autoresearch/out/`, which is
gitignored. Never commit stores, reports or benchmark code.

## Build the store

Pass the manifests and the one scb-check configuration that
`scb-check report --manifest ... --include-all --config ...` uses:

```bash
uv run python -m autoresearch.scorer build \
  --manifest /path/to/run-a.toml --manifest /path/to/run-b.toml \
  --config /path/to/run.scb-check.toml
```

- Snapshots are analysed in parallel (`--jobs`, where 0 means every CPU).
  Each one is stored as soon as it finishes.
- A rebuild analyses only snapshots that are not stored yet.
- If the configuration, the bundled rules, the scb-check version or the
  ast-grep version change, the store is stale. `build` then resets it and
  analyses everything again. The other commands refuse to read a stale store.
- `SCB_CHECK_EXTRA_SLOP_RULES` must be unset, because native rules mean the
  bundled rules only. Score extra rules as candidates instead.
- `--store DIR` selects a store; the default is `autoresearch/out/store`.

## Check parity with scb-check

Generate reports on `main` with `--include-all`, the same configuration and no
extra rules, then:

```bash
uv run python -m autoresearch.scorer parity out/run-a.html out/run-b.html
```

Each report is matched to the stored manifest with the same series and paths.
For every snapshot, parity checks `total_loc`, `ast_grep_flagged_loc` and
`ast_grep_score`. It also checks τ per series, the `ast_grep_score` trend
summary, and the report's provenance: `include_all`, `disable_sg`, the config
digest and the scb-check version. Every failure names the snapshot or series
that differs. The command exits 1 if any check fails.

## Score, compare, ablate

A rule set is a comma-separated spec, applied from left to right:

| Token | Meaning |
|---|---|
| `native` | every bundled rule |
| `RULE-ID` | one bundled rule |
| `-RULE-ID` | remove a bundled rule |
| `path/rule.yaml` | a candidate rule file (any token ending `.yml`/`.yaml` or containing `/`) |
| `none` or empty | the empty set |

```bash
uv run python -m autoresearch.scorer score --rules native
uv run python -m autoresearch.scorer score --rules rules/auto-x.yaml --series run-a:forge
uv run python -m autoresearch.scorer compare --a native --b native,rules/auto-x.yaml --seed 0 --resamples 2000
uv run python -m autoresearch.scorer ablate --out autoresearch/out/ablation
```

- `score` prints the summary over the selected series, a summary per manifest,
  and per series: values per step (`null` for gaps), total and flagged SLOC
  per step, τ, `flat` and `too_short`.
- `compare` prints both summaries, the difference of flat-adjusted means
  (A − B) and a percentile bootstrap interval of that difference. Bootstrap
  resamples draw problems with replacement; a problem is a series name, so the
  series of one problem in different manifests stay together. The output also
  gives the share of resamples in which the difference is positive.
- `ablate` writes `ablation.csv` and `ablation.md`. Each native rule gets one
  row: lines flagged (summed over distinct snapshots), series with a match, solo τ over
  all series, solo τ over the series where it fires, and the leave-one-out Δ
  (full native set minus the set without the rule) with its interval. Rows are
  sorted by Δ.
- `--series MANIFEST:SERIES` (repeatable) restricts any of these commands. A
  manifest is named by its file stem.

## Definitions

- **Snapshot score.** SLOC lines covered by at least one raw hit of the rule
  set (start line through end line, Python files only) divided by total SLOC
  over all supported languages. The score is 0 when there is no SLOC. Hits
  are raw, as with `--include-all`.
- **Series trend.** Kendall τ-b of the observed values against their order,
  with gaps omitted. A series with fewer than two observations is too short
  and excluded. A constant series with at least two observations is flat.
- **Flat-adjusted mean.** The mean over defined τ, plus one zero for each flat
  series.

## How it works

- `build` runs scb-check's own `analyze(..., include_all=True)` on each
  snapshot. It stores the snapshot's Python files by content id (SHA-256 of
  the bytes plus the suffix) and its total SLOC. For each distinct content, it
  stores the SLOC lines and the lines each native rule covers, plus a copy of
  the content named by its id.
- A candidate rule file is scanned with one ast-grep invocation over the
  copies. The scan goes through scb-check's `run_sg`, and the results are
  stored by the rule file's digest. Scoring the same rule again, or combining
  stored rules, runs no new scan.
- `run_sg` returns nothing when ast-grep fails. So that a failed scan is never
  read as a rule that matches nothing, every scan adds a canary rule and a
  canary file. A scan without the canary hit raises an error. An invalid rule,
  or a rule with `severity: error`, makes ast-grep exit non-zero, so it raises
  too.
- The same canary guards the build: the up-front check scans with the
  bundled rules, and the native scans inside `analyze` carry the canary, so a
  rejected rule set or a failed snapshot scan stops the build instead of
  storing native rules as matching nothing.
- A candidate file must contain at least one rule, and no rule may use
  `files:` or `ignores:` globs: the copies are named by digest in one flat
  directory, so globs would not match as they do on the original paths. A
  candidate scan also refuses to run when a content copy is missing.
- Only one build of a store runs at a time; a second one fails at once.

## Known limits

- **Global `sg`.** The store identity records the version of the
  `ast-grep-cli` package, but scb-check's boundary tries a global `sg` binary
  first. Upgrading a global `sg` does not make the store stale. Keep no
  global `sg` on the scorer host (none is installed on the experiment host),
  or delete the store after changing it.
- **Snapshots on disk.** A stored snapshot is never analysed again, even if
  its files change. Delete the store after editing a snapshot.
- **Editable installs.** The scb-check version comes from package metadata,
  so in an editable install it does not change when `src/` changes. Delete
  the store after changing scb-check.
- **Concurrent use.** Builds lock the store, but scoring does not. Do not
  score while a build of the same store runs.
