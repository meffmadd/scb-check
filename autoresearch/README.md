# autoresearch

Tooling for the rule-discovery experiment designed in issue #38. This directory
sits outside the scb-check package and changes nothing in it. It imports
scb-check as a library from the repository's uv environment.

Slice 1 (#39) is the offline **scorer**. It measures how steadily
`verbosity.ast_grep_score` rises across the checkpoints of benchmark report
manifests for any set of ast-grep rules. Each snapshot is analysed once and
stored; after that, scoring a rule set takes about a second.

Slice 2 (#40) is the **evaluation layer**: data roles, the clean corpus,
acceptance gates, the ledger and the final evaluation. See
[Evaluate candidate rules](#evaluate-candidate-rules).

Everything the scorer writes goes under `autoresearch/out/`, which is
gitignored. Never commit stores, reports, ledgers, the clean corpus or
benchmark code. Two generated files are committed:
[`splits.toml`](splits.toml) (names, versions and counts only) and the
thresholds in [`config.toml`](config.toml).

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
- Candidate rule files are scored only on role stores of visible or round
  data (`train`, `validation`, `visible`, `gate`; see
  [Data roles](#data-roles)). A store built with `build` has no role and
  holds every series, test included, so it scores native rules only. The
  `test` and `final` stores are always locked; only `final` opens them.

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

## Evaluate candidate rules

### Data roles

| Role | Contents | Store | Who reads it |
|---|---|---|---|
| train | `mvvault` | `stores/train` | proposers (#41) |
| validation | about half the other problems | `stores/validation` | every round |
| test | the other half | `stores/test`, locked | the final command only |
| visible | nox | `stores/visible` | proposers (#41) |
| gate | attrs, rich, pre-commit, sqlite-utils, stdlib half A | `stores/gate` | every round |
| final | httpx, urllib3, httpie, stdlib half B | `stores/final`, locked | the final command only |

A locked store is refused by every scorer command (`score`, `compare`,
`ablate`, `parity`, `round`) and opened only by `final`. The lock is sticky.
Each store records its role in `store.json`, and the role never changes.

```bash
S=/path/to/scratch   # manifests and their shared scb-check configuration
uv run python -m autoresearch.scorer split \
  --manifest $S/run-a.toml --manifest $S/run-b.toml          # writes splits.toml [benchmark]
uv run python -m autoresearch.scorer corpus --config $S/run.scb-check.toml   # writes [clean]
uv run python -m autoresearch.scorer stores \
  --manifest $S/run-a.toml --manifest $S/run-b.toml --config $S/run.scb-check.toml
```

- `split` draws validation and test with a seed (`--seed`, default 40),
  stratified by series length: sorted pairs, the longer member to the block
  with fewer checkpoints, a coin on ties; problems found in one manifest
  only form their own stratum. Totals differ by at most the longest
  problem's length. Problems without usable checkpoints are listed as
  `unused`. The output gives series and series lengths per block.
- `corpus` pins each project's last stable sdist uploaded before
  2025-01-01 (checking its SHA-256) and Python 3.12's last patch release
  before then (MD5, the only digest python.org lists), keeps the `.py` files
  of the importable packages only (no tests, docs, examples, vendored code
  or `conftest.py`), and rebalances the stdlib halves when one exceeds twice
  the other. It records release, upload date, required Python and SLOC.
- `stores` writes one manifest set per role under `out/data/manifests/` and
  builds the six stores under `out/data/stores/` (`--data` moves both).

### A round

```bash
uv run python -m autoresearch.scorer round CANDIDATES_DIR --state autoresearch/out/state
```

`CANDIDATES_DIR` holds one folder per candidate:

```
<name>/rule.yaml       one rule: id `auto-` plus lowercase letters and
                       digits in hyphen-separated words, language python, a message
                       saying why the pattern hurts and what to write instead;
                       at most 30 lines; no files:/ignores:; severity hint,
                       info or warning
<name>/positive/*.py   at least 2, each matched
<name>/negative/*.py   at least 2, none matched
```

1. A rule content (SHA-256 of `rule.yaml`) already in the ledger gets its
   recorded verdict and no new evaluation. Rejection is final (for
   `format`, see below).
2. `format`: the contract above, fixtures scanned by the scorer's own
   ast-grep call, and an id not used (in any letter case) by a native rule,
   an accepted rule or another new rule of the round. The id names the
   rule's folder in the state, so nothing else may pass. Each candidate
   folder is checked on its own: of several folders sharing one rule
   content, only those that pass go on. A format rejection is final for
   the rule content when the rule file itself is at fault (YAML, length,
   id pattern, language, message, severity, globs, or ast-grep rejecting
   the rule): resubmitting that content returns `format` from the ledger.
   A rejection for the fixtures, or for an id that another rule uses, is
   not final, because a resubmission can fix the folder without changing
   the rule; making it final would make the verdict depend on when or
   beside what the rule was submitted. No format rejection counts as an
   evaluation. A folder holding a symbolic link anywhere is rejected, and
   nothing is read through the link. A rule that passes its fixtures but
   makes ast-grep fail on validation or gate files gets a final `format`
   instead of aborting the round (if ast-grep itself stopped working, the
   round stops).
3. Rule contents that flag identical validation lines are merged and share
   one evaluation and verdict. Contents that flag no validation line are
   never merged.
4. Groups run best-first by their own mean τ over the validation series
   where they fire, through the gates below; the first failure is the
   verdict.

| Gate | Passes when (thresholds in `config.toml`) |
|---|---|
| `novelty` | at least 50% of its flagged validation lines (distinct contents) are flagged by no native rule and no accepted auto rule |
| `clean-ratio` | its validation rate is at least 2× its gate clean rate; a clean rate of 0 passes |
| `support` | it flags a line in at least 5 validation series |
| `trend` | its own flat-adjusted mean τ over the series where it fires is positive in at least 90% of problem resamples (resamples without a defined τ count as not positive) |

A **rate** is flagged SLOC lines over SLOC lines: per problem over the
distinct contents of all its checkpoints in all manifests, per clean project
over its files, then averaged over problems or projects. A clean project
without SLOC, or a clean store without projects, is an error: a round or
the final stops before scoring instead of letting every rule pass
`clean-ratio`.

The round writes:

- `state/verdicts/round-NNNN.json`: each candidate's name and `accepted` or
  the gate name, nothing else;
- `state/rules/<rule id>/`: accepted rules with their fixtures;
- `state/ledger.jsonl` (never shown to proposers): one `format` record per
  rejected folder (with `final`), one `evaluation` record per evaluated group with every
  gate's measured values, the verdict, the config digest and the seed, and
  one `round` record. The command prints the total of distinct rule
  contents evaluated, for a caller's budget.

Only one round or final evaluation uses a state at a time; another one
fails at once. A round is all or nothing. Its ledger records are appended in one atomic
file replacement, the commit point. Accepted rules are staged under
`rules/.staged-<digest>/` before it and renamed to their ids after it, and
the verdict file is written after it. The next round (or `final`) first
finishes a committed round's renames and verdict file and discards the
staging of an uncommitted one, so an interrupted round needs no repair.

Every ledger record carries the run's binding: the digest of the
thresholds file (`config_sha256`), of the split file (`split_sha256`,
`--splits`, which also covers the clean pins) and of each role store
(`stores_sha256`: metadata, generated manifests and snapshot records).
A round or the final refuses to run when any of them differs from the
state's first record, so data roles and thresholds cannot move in the
middle of an experiment. Re-running `split`, `corpus` or `stores` with
other results therefore needs a new state.

A demonstration or trial must use its own `--state` directory, never the
real experiment's.

### The final evaluation

```bash
uv run python -m autoresearch.scorer final --state autoresearch/out/state --i-understand-this-runs-once
```

It refuses to run when the ledger holds a final record, checks its
preconditions, marks the `test` and `final` stores as used (in their
`store.json`), records `final-start`, and only then scores. After that, no
round and no second final run is accepted, whatever `--state` is passed: a
marked store is never opened again, the mark survives rebuilds, and a round
refuses a data directory whose test store carries it. It reports, in `state/final/`
and a `final` ledger record:

- success, as fixed in `config.toml`: the auto set's flat-adjusted mean τ on
  test has a 90% problem-bootstrap interval above zero, and its test rate is
  at least 2× its rate on the final clean projects;
- the 95% interval, auto against native and native plus auto against native
  (differences with 95% intervals), a per-rule table (lines flagged and
  series with a match on test, own mean τ on validation and on test, clean
  ratio, one example match) and the share of rules whose own test τ is
  positive.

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
- **Merged candidates.** Rules merged for identical validation lines are
  evaluated through one representative (shortest text, then lowest digest);
  its clean-corpus hits decide `clean-ratio` for the whole group.
- **Old syntax in clean code.** The pinned clean releases still support
  Python versions before 3.12, so a rule built on 3.10 to 3.12 syntax passes
  `clean-ratio` easily. This is left to the human read of accepted rules.
- **The slice-1 store.** `out/store` (built for parity and the ablation)
  holds every series, test included, and is not locked. It has no role, so
  every command refuses candidate rules on it; native rules (parity,
  ablation) still work. Rounds and the final command never read it.
- **Stores built before roles were recorded** carry no role and refuse
  candidate rules. Run `stores` again; it analyses nothing new and records
  each store's role.
