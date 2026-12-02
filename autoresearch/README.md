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

Slice 3 (#41) runs **proposers**: headless Claude Code runs in OpenShell
sandboxes that see only the training problem and the visible clean project,
driven one increment at a time by a plain script. See
[Run the proposers](#run-the-proposers).

Slice 4 (#42) adds the **locality gate**: a rule must be decidable from one
function (level `function`) or from the lines it flags (level `line`).
Each level is a preset with its own settings file and its own state; level
`file`, the unrestricted experiment, stays the default. See
[The locality gate](#the-locality-gate).

Everything the scorer writes goes under `autoresearch/out/`, which is
gitignored. Never commit stores, reports, ledgers, the clean corpus or
benchmark code. Two generated files are committed:
[`splits.toml`](splits.toml) (names, versions and counts only) and the
thresholds in [`config.toml`](config.toml) (with its locality presets
[`config.function.toml`](config.function.toml) and
[`config.line.toml`](config.line.toml)).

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
<name>/rule.yml        one rule: id `auto-` plus lowercase letters and
                       digits in hyphen-separated words, language python, a message
                       saying why the pattern hurts and what to write instead;
                       at most 30 lines; no files:/ignores:; severity hint,
                       info or warning
<name>/positive/*.py   at least 2, each matched
<name>/negative/*.py   at least 2, none matched
```

1. A rule content (SHA-256 of `rule.yml`) already in the ledger gets its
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
   never merged. At levels `function` and `line` each content's locality is
   measured on its own first, and only contents with the same locality
   outcome are merged, so a local rule is never judged by a non-local twin.
4. Groups run best-first by their own mean τ over the validation series
   where they fire, through the gates below; the first failure is the
   verdict.

| Gate | Passes when (thresholds in `config.toml`) |
|---|---|
| `locality` | only at levels `function` and `line`: at least 95% of its validation matches are found again when their fragment is scanned alone, and the fragments add at most 5% extra matches (see [The locality gate](#the-locality-gate)); at level `file` it is not applied and not listed |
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
  the first failed gate; at levels `function` and `line` also, for each
  candidate evaluated in this round, its locality `survival` and `extra`
  shares and, for a rejected one, `failed_gates`. The file is for the
  experimenter: proposers see verdicts only, through `verdicts.jsonl`,
  which carries no numbers;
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

After a proposer run, pass the proposers' evaluation state instead:
`--state autoresearch/out/proposers-file/current/evaluation` (see
[The whole experiment, in order](#the-whole-experiment-in-order)).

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

### The locality gate

The first proposer run accepted only rules that depend on the rest of the
file: copies of a node in an earlier function, and ordinary patterns after
the 30th definition of a module. The locality gate (#42) asks instead for
rules that can judge a single edit. It is defined by behaviour, not by
banned ast-grep keywords ([`scorer/locality.py`](scorer/locality.py)): cut
each match out of its file, scan the fragment alone, and require the match
to come back.

On every distinct content of the validation store (the contents the other
gates use), the rule is scanned on the whole file and on the file's
fragments, and matches are compared by rule id, first line and last line:

- **survival**: whole-file matches found again in their own fragment,
  divided by whole-file matches; at least `min_survival` (0.95);
- **extra**: matches the fragments have and the whole-file scan has not,
  divided by whole-file matches; at most `max_extra` (0.05). Without it, a
  rule of the form "pattern P and nothing like it elsewhere in the file"
  would keep every match in any fragment.

A rule without any whole-file match passes `locality` (it fails `support`).
The gate comes right after `format`; its values go to the ledger (for
rule contents merged into one group, its representative's), and the
round's verdict file shows each candidate's survival and extra shares.

| Level | Fragment of a match | Scanned for the extra share |
|---|---|---|
| `file` | none: the gate is not applied and not listed | – |
| `function` | its unit: the outermost function holding it (decorators included; a method is its own unit, not its class); else the smallest piece holding it that holds no function: a statement in the module or a class body (comments included), a class without methods, or a class header (decorators to the colon), wherever the class sits. A statement that holds functions (a module-level `if`, `try` or `with` around definitions) is no unit; its header lines (`if ...:`, `else:`, `except ...:`) and the statements of its blocks are, and so are those of every `case` of a `match` that holds functions. The fragment is the file with every line blanked except the unit's lines and the header lines (`class X(...):`) of the classes around it, so line numbers stay the same. So a match that spans a function other than its own unit (a class with methods, a block of definitions, the whole module) has no unit and does not survive, and a match on the header of a class outside any function never sees the class body (a class defined inside a function has no header unit: its unit is the function, body included) | every unit of every file. A header unit's fragment is a class (or block) cut down to its header; a match of that cut node itself (it starts where the class, its decorators or the block statement start, and ends with the header) is the gate's artefact and does not count as extra |
| `line` | its own lines, with their common indentation removed so that an indented statement parses; fragment lines map back to file lines. A match longer than `max_match_lines` (1) does not survive | every window of 1 to `max_match_lines` lines of every file that starts and ends on a non-blank line and holds no line of a string spanning several lines (docstring lines are text; a line that opens such a string after code, like an assignment, stays a code line; comment lines are windows). So code on a later line of such a string has no window: after its closing quotes (`""", x == None)`, `"""; print(x)`) or in an f-string's `{...}` on an inner line. Its matches are lost (they count against the rule) and it adds no extra |

- **Contents the gate cannot cut.** A content that ast-grep does not read
  whole has no units and no windows, at either level: none of its matches
  survives and it adds no fragment, so a rule cannot pass by matching
  mostly in such files. That is a content that is not valid UTF-8
  (scb-check keeps it, read with replacement characters; ast-grep skips the
  file). The same holds for a content whose tree-sitter-python tree has an
  error; scb-check leaves most of those out of a store, but a file whose
  line breaks are lone carriage returns parses for scb-check (universal
  newlines) and not for tree-sitter. A lone carriage return inside a
  comment or string changes nothing: ast-grep and the gate both count line
  feeds, so such a content is cut like any other. The
  ledger records `unusable_contents` and `unusable_matches`.
- **Clause headers at level `function`.** The header of a clause of a
  module-level block around definitions is cut alone, so a rule that needs
  the clause node itself loses its match there:
  `kind: identifier, regex: ^Exception$, inside: except_clause` on
  `except (ImportError, Exception):` (1 match, none survives), or a string
  in a `case` pattern. Conditions in `if`, `elif`, `while`, `for` and
  `with` headers still match. Blocks without functions are whole units and
  keep their clauses.
- **Lone clauses at level `line`.** Cut out alone, a one-line `elif`,
  `else` or `except` clause, or a line from the middle of a multi-line
  expression, parses into error nodes or into a different statement. A
  rule that matches the clause itself (`kind: elif_clause`,
  `kind: except_clause`) does not survive; a pattern inside such a line (a
  comparison in an `elif` condition) still matches. `return`, `yield` and
  `await` outside a function parse cleanly.
- **Cost.** Fragments depend only on the content, so each store writes them
  once under `locality/` (by level), named by their SHA-256, and every rule
  scans the distinct fragments once. A rule costs one whole-file scan and
  one scan of all fragments.

The `[locality]` table of the settings file holds `level` (`function` or
`line`), `min_survival`, `max_extra` and `max_match_lines` (used at level
`line` only; wrapped statements may call for a larger value, decided
before a run). A settings file without the table is level `file`, so
[`config.toml`](config.toml) is unchanged. The presets
[`config.function.toml`](config.function.toml) and
[`config.line.toml`](config.line.toml) are `config.toml` plus the table
(a test keeps them equal outside it).

Each level is a preset with a state of its own: experiments at different
levels never share state, sandboxes, accepted rules or history.

```bash
uv run python -m autoresearch.proposers increment --settings autoresearch/config.function.toml --state autoresearch/out/proposers-function
uv run python -m autoresearch.proposers increment --settings autoresearch/config.line.toml --state autoresearch/out/proposers-line
```

- The run record holds the level (`locality_level`) and the digest of the
  settings; an increment whose `--settings` differ from the state's refuses
  to run and names both levels. A run record written before the gate has
  no level and counts as level `file`, so a state started with
  `config.toml` continues with it.
- **Every failed gate.** With `[verdicts] all_failed_gates = true` (set in
  both presets, absent from `config.toml`), a proposer is told `accepted`
  or the names of every gate a candidate failed, in gate order and without
  numbers (`novelty, trend`), in `verdicts.jsonl` and in `run_round`'s
  returned verdicts. Every gate is measured whatever failed before it, as
  before: novelty against the native rules and the rules accepted so far,
  support and trend on the series where the rule fires (a rule that flags
  nothing fails both; locality and novelty pass it vacuously). A `format`
  rejection is still just `format`. The ledger's `verdict` stays the first
  failed gate, so counters and tools are unchanged; evaluations and rounds
  add `failed_gates`. A resubmitted rule is told the recorded list. At
  level `file` nothing changes.
- Proposers get the brief of the level: [`brief.md`](proposers/brief.md) at
  level `file`, [`brief.function.md`](proposers/brief.function.md) and
  [`brief.line.md`](proposers/brief.line.md) otherwise. Each is `brief.md`
  without the two sentences #41 added for level `file` only ("A rule may
  not depend on how large the file is or on how far down the file the code
  sits." and "A new rule that reuses the mechanism of an accepted rule with
  a different pattern adds little. Look for a different kind of problem
  instead."), with five changes: a sentence ending "What we are looking for",
  `locality` as gate 2, a sentence in "Consequences worth thinking about",
  "You are told `accepted` or the names of all gates that failed", and the
  locality check added to preflight's list. A test pins the passages and
  keeps the rest word for word. The level `function` wording was approved
  by the experimenter on 2026-12-01, the level `line` wording on
  2026-12-02 (with the gate sentence naming the extra matches, and a
  sentence saying that a rule on an `elif`, `else` or `except` line
  fails). A change of wording is
  an edit of the brief file (and of the test's passage table); a state
  already started at that level continues only with `increment
  --accept-new-brief` (the run record holds the digest of the level's
  brief, and only that brief's change is accepted).
  `increment` refuses settings a brief would misstate: a level brief
  without `all_failed_gates`, `brief.md` with it, and `brief.line.md`
  ("each match covers one line") with `max_match_lines` other than 1,
  which needs the line brief reworded first.
- `preflight` shows the gate's counts on `train/mvvault/` and `clean/nox/`
  with the experiment's level and thresholds. The settings reach it as
  text in the preparation command of every sync (`preflight --prepare
  --settings-text ...`); the upload itself is unchanged.
- **One final for all presets.** The final evaluation marks the test and
  final stores as used before it scores, and no later final opens them. So
  the presets share one final run, whose form is decided later; a second
  preset cannot get a final of its own. `final` is unchanged.

Measured with ast-grep 0.42.1 on the code proposers see (train `mvvault`
and `nox`, 35 distinct contents): at level `function` every native rule
with matches keeps all of them, with no extra match (65 rules, 1,264
matches), and the 22 rules accepted so far by the unrestricted run keep
none (1,247 matches). At level `line` with `max_match_lines = 1`,
387 of the 1,264 native matches survive (31%; multi-line matches and rules
that read a neighbouring statement or their enclosing function lose theirs,
and the prototype's 64% allowed matches of any length), the fragments add
37 extra native matches, and the accepted rules keep none.

## Run the proposers

`python -m autoresearch.proposers` (code in [`proposers/`](proposers/)) runs
the experiment one increment at a time. An increment copies the saved state,
syncs it into one OpenShell sandbox per proposer, starts a headless Claude
Code run with the [brief](proposers/brief.md) in each (in parallel), takes up
to 5 candidates per outbox by number, runs a round (#40) on them and saves
the new state. It never calls `final`. Settings (proposers, candidates per
proposer, minutes per run, model, effort, the pinned versions) are in
[`proposers.toml`](proposers.toml). The scorer settings (`--settings`)
choose the locality level, and with it the brief; see
[The locality gate](#the-locality-gate).

### The whole experiment, in order

The experimenter's steps, each explained in the section named. Only steps 3
and 4 use the subscription token; step 7 revokes it.

1. **Build and check the image** ([Build and check the image](#build-and-check-the-image)).
   This builds `autoresearch-proposer:2`, whose preflight knows the
   locality gate. Never rebuild `autoresearch-proposer:1` while the
   unrestricted experiment it started continues (see step 4).

   ```bash
   uv run python -m autoresearch.proposers image
   uv run python -m autoresearch.proposers check
   ```

2. **Create the token** ([Prerequisites](#prerequisites)). Run
   `claude setup-token` in your own terminal, then export the value in the
   one shell that will run `increment`. Do not put it in a shell profile, a
   file or a command argument.

   ```bash
   read -s CLAUDE_CODE_OAUTH_TOKEN && export CLAUDE_CODE_OAUTH_TOKEN   # paste at the silent prompt
   ```

   This keeps the value out of the shell history and off the screen.
   `increment` refuses a value that contains whitespace, which a token
   copied across a wrapped terminal line does (the API would answer 401).

3. **Pilot with one proposer, then discard it** ([A pilot](#a-pilot)).
   Before discarding, read the transcript under
   `autoresearch/out/pilot/current/transcripts/` (or
   `autoresearch/out/pilot/attempts/` if the increment did not finish) and
   the sandbox log: the run must have reached the API, the log lists any
   endpoint the policy denied, and the transcript must show no web tool
   (see [A pilot](#a-pilot)). The pilot's sandbox is its own: sandbox names
   hold a digest of the state's path, so the pilot neither uses nor deletes
   the experiment's sandboxes.

   ```bash
   sed 's/^proposers = 3/proposers = 1/' autoresearch/proposers.toml > /tmp/pilot.toml
   uv run python -m autoresearch.proposers increment --proposers /tmp/pilot.toml --state autoresearch/out/pilot
   openshell logs "$(uv run python -m autoresearch.proposers sandboxes --proposers /tmp/pilot.toml --state autoresearch/out/pilot)"
   uv run python -m autoresearch.proposers cleanup --proposers /tmp/pilot.toml --state autoresearch/out/pilot --discard-state
   ```

   To pilot a locality level, add its settings to the `increment` line, for
   example `--settings autoresearch/config.function.toml`, and read the
   brief at the start of the transcript.

4. **Run increments** ([Run increments](#run-increments)), one preset at a
   time or side by side, each with its own state. Exit status 75
   means a proposer hit the subscription limit: the increment was discarded
   and the same command can be run again later. Exit status 4 means the
   token came back from a sandbox: the increment was discarded; read
   [The token](#the-token) before running again. Exit status 5 means every
   run failed without a candidate (often a bad or expired token): read the
   transcripts under `autoresearch/out/proposers-file/attempts/`. Any other
   failure exits 2; see [Run increments](#run-increments). Repeat until the budget or
   the cap is used up.

   At level `function` or `line`:

   ```bash
   uv run python -m autoresearch.proposers increment --settings autoresearch/config.function.toml --state autoresearch/out/proposers-function --count 5 --cap 120
   uv run python -m autoresearch.proposers increment --settings autoresearch/config.line.toml --state autoresearch/out/proposers-line --count 5 --cap 120
   ```

   The unrestricted experiment under `autoresearch/out/proposers-file` was
   started on image `autoresearch-proposer:1` with the `proposers.toml` of
   commit `767dc1e`, and its run record holds both. It continues on them,
   unchanged, with that file's bytes. Its run record also holds the digest
   of the brief it last ran with: the first increment after `brief.md`
   gained #41's two sentences needs `--accept-new-brief`, once (without it
   the increment refuses with exit status 2 and changes nothing; if the
   state already continued with the new brief, the option does nothing).
   The later ones run without it:

   ```bash
   git show 767dc1e:autoresearch/proposers.toml > autoresearch/out/proposers-v1.toml
   uv run python -m autoresearch.proposers increment --proposers autoresearch/out/proposers-v1.toml --accept-new-brief --count 5 --cap 120
   uv run python -m autoresearch.proposers increment --proposers autoresearch/out/proposers-v1.toml --count 5 --cap 120
   ```

   A new unrestricted experiment, on image 2, is plain
   `increment --count 5 --cap 120` with another `--state`.

   *Optional: change the brief mid-experiment.* Edit the brief of the
   state's level ([`proposers/brief.md`](proposers/brief.md) at level
   `file`, `brief.function.md` or `brief.line.md` otherwise) between
   increments, then add `--accept-new-brief` to the state's next run, once,
   with its usual options. Without it the increment
   refuses the changed brief (exit status 2). The option accepts a changed
   brief only: a changed image, version, model, effort, setting or split is
   still refused. The change is recorded in the state's
   `current/brief_changes.jsonl` (see
   [Run increments](#run-increments)). Before running, check that every
   path and command the new brief names still exists in a synced sandbox:
   `uv run pytest tests/autoresearch/test_proposers_preflight.py`.

   ```bash
   uv run python -m autoresearch.proposers increment --settings autoresearch/config.function.toml --state autoresearch/out/proposers-function --accept-new-brief --count 5 --cap 120
   ```

5. **Delete the sandboxes** of each state, keeping the saved state.

   ```bash
   uv run python -m autoresearch.proposers cleanup
   uv run python -m autoresearch.proposers cleanup --state autoresearch/out/proposers-function
   uv run python -m autoresearch.proposers cleanup --state autoresearch/out/proposers-line
   ```

6. **Run the final evaluation, once**
   ([The final evaluation](#the-final-evaluation)). It cannot be repeated:
   it marks the test and final stores as used before it scores. The state is
   the proposers' evaluation state, not the `autoresearch/out/state` of
   hand-run rounds. All presets share this one run: a second preset cannot
   get a final of its own, and how the presets share it is decided later
   (see [The locality gate](#the-locality-gate)).

   ```bash
   uv run python -m autoresearch.scorer final --state autoresearch/out/proposers-file/current/evaluation --i-understand-this-runs-once
   ```

   The result is in `autoresearch/out/proposers-file/current/evaluation/final/`,
   and the accepted rules to read are in
   `autoresearch/out/proposers-file/current/evaluation/rules/`.

7. **Revoke the token.** The proposers could read it inside their sandboxes
   (see [The token](#the-token)), so revoke it when the experiment is over,
   in the claude.ai account settings where it was created, and close the
   shell that holds it.

### Prerequisites

- Docker and the local OpenShell gateway (`openshell status` shows
  `Connected`).
- The six role stores, built by `stores` with their roles recorded.
- `CLAUDE_CODE_OAUTH_TOKEN` in the environment of the shell that runs
  `increment`, created by the experimenter with `claude setup-token`. See
  [The token](#the-token) for what is and is not guaranteed.

### The token

Guaranteed by the script:

- `increment` removes the variable from its own environment as soon as it
  reads it, so no host child process (`openshell`, `docker`, `git`,
  `ast-grep`) inherits it; every host child process is also started with an
  environment that lacks it.
- It reaches a sandbox only on the standard input of the run's command,
  never as an argument, an `--env` value, a sandbox setting, part of the
  image or an upload.
- Before anything from a run is kept, every transcript line and every
  downloaded file is searched for it: literally, reversed, as hex in
  either case, as base64 or base64url at any byte alignment, and as base32
  in either case at any alignment, each also with whitespace, line breaks
  or JSON whitespace escapes inserted. A find stops the increment with exit
  status 4: the saved state is unchanged and the increment's transcripts
  are deleted. Nothing is redacted and kept. The literal token never
  reaches the disk; error messages and printed output replace it with
  `[redacted]`.

Not guaranteed:

- Inside the sandbox the token is in Claude Code's environment, and its
  tools inherit it: a proposer can read it. Claude Code 2.1.330 has
  `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`, which strips credentials from tool
  subprocesses, but on Linux it runs every command under bubblewrap, which
  needs user namespaces; OpenShell's sandbox refuses them (`unshare -U`
  fails), so the scrub is not enabled.
- A proposer can write the token in a form the search does not know
  (compressed, encrypted, split across files, another encoding). Such a copy
  would be saved and uploaded to the same proposer again. It cannot leave
  the sandbox other than through the Anthropic API, the only endpoint the
  policy allows, and only Claude Code may reach it.
- Revoke the token when the experiment is over.

### Build and check the image

```bash
uv run python -m autoresearch.proposers image   # docs, build context, docker build
uv run python -m autoresearch.proposers check   # throwaway sandbox, scripted checks
```

`image` builds `autoresearch-proposer:2` (the tag in `proposers.toml`;
tag 1, from before the locality gate, runs the unrestricted experiment and
is not rebuilt) from
[`proposers/image/Dockerfile`](proposers/image/Dockerfile): Ubuntu 24.04
(OpenShell's base, by digest), Python 3.12, scb-check at the pinned commit
of `main` with ast-grep from its Python package in `/opt/venv`, the
preflight tool with only the scorer modules it imports, and Claude Code's
native binary at the pinned version (checked against the npm registry's
SHA-512). It also downloads ast-grep's rule documentation at a pinned commit
to `out/proposers-docs/`. `/usr/bin/sg` in the image is the Linux group
utility; scb-check falls back to the package's binary, and proposers call
`ast-grep`.

The image holds **no Python source**. Several held-out clean projects are
standard-library modules (both stdlib halves) or Python packages (`rich` is a
typer dependency), so their sources would otherwise be readable in every
sandbox. The standard library and the virtual environment are compiled to
sourceless bytecode and every `.py` file is deleted in the layer that
creates it; `rich` is left out (preflight never imports typer). The image
also holds no scb-check sources, README or docs (the package metadata keeps
its headers only), no corpus, split or role code, and of the stores'
scb-check configuration only its excludes.

`check` creates `ar-check` under the network policy
([`proposers/policy.yaml`](proposers/policy.yaml): the default filesystem
layout plus `/opt`, and `api.anthropic.com:443` for `/usr/local/bin/claude`
only), syncs the real visible data into it the way an increment does, and
checks (details in [`proposers/check.py`](proposers/check.py)):

- the tools the brief names, Claude Code at the pinned version, and python;
- the brief's layout, the training checkpoints and an empty outbox;
- that no regular file the sandbox user can read anywhere on the filesystem
  (every top-level entry of the image; `/proc`, `/sys` and `/dev` aside)
  has the bytes of a held-out Python file, and that no host path exists;
- that read-only paths are not writable, and that after planting leftovers
  (a pre-made `.sync`, `CLAUDE.md`, `.claude/`, unwritable and unreadable
  folders, a file in `/tmp`) and tampering with training code and the
  verdict history, the next sync leaves exactly the upload;
- that `/usr/bin/sg` is the Linux group utility and scb-check still finds
  ast-grep through its own fallback;
- a preflight report on a hand-written candidate, with modules planted to
  shadow the tool's own (in the working directory and the user site) not
  imported, and, prepared with each locality preset's settings, a report
  with that level's `locality` counts;
- that python reaches no host, not even the Anthropic API;
- that a value sent on standard input arrives intact and appears in no
  sandbox log;
- that processes left by a timed-out command (detached with `setsid` and a
  double fork) are still alive after `exec --timeout` returns and are all
  ended by `stop`, which refuses to run on the host;
- that the filesystem policy is enforced (Landlock): a world-readable file
  outside the policy's paths cannot be read, and `/` cannot be listed;
- that the increment's download of a spoiled outbox (a link to
  `/etc/passwd`, a hard link, an oversized file, an unreadable folder,
  notes that are a link, scratch space with a link up the tree) takes the
  good candidate only and writes no link.

It never starts a Claude session (`claude --version` aside), and it deletes
the sandbox (`--keep` keeps it). It exits 1 if a check fails. What it
cannot check without a token is listed under [A pilot](#a-pilot).

### Run increments

```bash
uv run python -m autoresearch.proposers increment                 # one increment
uv run python -m autoresearch.proposers increment --count 5 --cap 120
uv run python -m autoresearch.proposers increment --accept-new-brief   # after editing the brief
uv run python -m autoresearch.proposers sandboxes                 # their names
uv run python -m autoresearch.proposers cleanup                   # delete the sandboxes
uv run python -m autoresearch.proposers cleanup --discard-state --state DIR
```

Each increment prints, as JSON, its number, the total of distinct candidates
evaluated, the number accepted, the number of increments in a row without
an acceptance, each run's exit status and each candidate's verdict.
`--count N` runs up to N increments and stops at the first failure. `--cap N`
refuses to start an increment once N candidates were evaluated.

Exit status: 0 done; 2 any other error (including a timeout of the
`openshell` command), with the saved state unchanged; 3 the cap is reached;
4 the token came back from a sandbox, the increment and its transcripts
were discarded; 5 every run failed and none left a candidate (a bad or
expired token, a broken image), nothing was saved; 75 a proposer hit the
subscription limit, the increment was discarded, and the command can simply
be run again later; 130 interrupted, nothing saved. Each of them ends a
`--count` loop. An increment in which only some runs failed is saved.

The default state is `autoresearch/out/proposers-file`:

```
current -> generations/NNNN    the saved state
generations/NNNN/              the current and, until it is validated, the previous one
  manifest.json                SHA-256 of every file, checked by the next increment
  run.json                     image ID, Claude Code version, scb-check commit,
                               model, effort, locality level, digests of
                               proposers.toml, the scorer settings,
                               splits.toml and the level's brief
  progress.json                increments, evaluated, accepted, dry streak
  history.jsonl                every submitted candidate: increment, proposer,
                               number, rule text, verdict (no numbers)
  brief_changes.jsonl          only once the brief was changed with
                               --accept-new-brief: one line per change
  proposers/<p>/notes.md, work/
  evaluation/                  #40's state: ledger.jsonl, rules/, verdicts/
  transcripts/increment-NNNN/<p>.jsonl
attempts/                      transcripts of increments that did not finish
```

An increment works on a copy of the current generation and switches the
`current` link only after the round and every other step have completed, so
an interruption or failure at any point leaves the saved state byte-identical.
Before the switch, the new generation gets a `manifest.json` (SHA-256 of
every file) and every file and folder of it is flushed to disk. The
previous generation is kept until the next increment has checked the
current one against its manifest; if that check fails (a crash lost part
of it), the increment stops, deletes nothing and names the previous
generation, to which `current` can be pointed by hand.
An increment holds the lock of the saved evaluation state, the one `final`
takes, from start to end, so the two never run at the same time; it refuses
a state whose ledger holds a final record, and it never deletes a
generation that holds one. The run record is written by the first increment; a later increment refuses
to run when the image, versions, model, effort or any of those files differ
(exit status 2, the saved state unchanged).

The brief is the one exception that can be allowed. It steers the search
but does not change how candidates are judged, so a state can carry on with
a new brief: its accepted rules, history and the proposers' notes stay.
`increment --accept-new-brief` runs an increment whose run record differs
from the saved one **only** in the brief's digest (the digest of the brief
of the state's level, so an edit of another level's brief changes nothing
for it); any other difference is
still refused, with or without the option, and with an unchanged brief the
option does nothing. The change is recorded in the generation the increment
commits, in `brief_changes.jsonl`, one JSON line per change:

```json
{"increment": 7, "new_brief_sha256": "…", "old_brief_sha256": "…", "time": "2026-12-01T10:00:00+00:00"}
```

`increment` is the first increment run with the new brief. The file is
carried into every later generation, like the history, and is covered by
the manifest; `run.json` holds the new digest from then on. A state whose
brief never changed has no such file. If the increment fails or is
discarded (any non-zero exit status), nothing is recorded, the old brief is
still the recorded one, and the same command can be run again. With
`--count N`, the option applies to the first increment; the ones after it
find the new brief recorded.

The final evaluation, run once by the experimenter, reads the evaluation
state: `final --state autoresearch/out/proposers-file/current/evaluation`.

### Sandboxes

One long-lived sandbox per proposer, created from the image when missing,
so a lost sandbox is recreated from the saved state. Its name is
`<prefix>-<digest>-p<n>`, where the digest comes from the state's absolute
path (`sandboxes --state DIR` prints them): two states, such as a pilot and
the experiment, never share a sandbox, and `cleanup --state DIR` deletes
only that state's. The layout, a contract with the brief:

| Path in sandbox | Contents | Writable by proposer |
|---|---|---|
| `train/mvvault/<model>/checkpoint_<n>/` | training snapshots, vendored directories excluded | no |
| `clean/nox/` | the visible clean project | no |
| `native_rules/` | the bundled ast-grep rules | no |
| `docs/ast-grep/` | ast-grep rule documentation | no |
| `accepted/` | accepted auto rules, as candidate folders | no |
| `verdicts.jsonl` | every proposer's submitted rules with verdicts | no |
| `notes.md` | this proposer's private notes | yes |
| `work/` | scratch space, kept across increments | yes |
| `outbox/1` ... `outbox/5` | this increment's candidates | yes |

Every sync replaces everything in `/sandbox` and `/tmp`: it deletes all
entries in both, whatever permissions a proposer set (so a pre-made
`.sync`, `CLAUDE.md`, `.claude/`, planted Python packages or a previous
run's home directory never survive), uploads, moves the upload into place
(read-only paths from their sources, made read-only; `notes.md` and `work/`
from the saved state; an empty outbox), and then checks that both hold
exactly what was uploaded, file by file. Only then does preflight build its
stores in `/tmp`. A sandbox whose sync fails is deleted and recreated from
the saved state once; if that fails too, the increment stops. The host's
steps inside the sandbox are short Python programs it sends
([`proposers/remote.py`](proposers/remote.py)), run as `python3 -I` from the
read-only image, so nothing a proposer wrote is imported or executed by
them, and the preflight tool runs isolated too. Uploads are assembled from an explicit
allowlist (the train and visible role manifests, the bundled rules, the
documentation, the saved state). Before anything is uploaded, the guard
refuses the whole upload if any file's SHA-256 equals a Python content of
the validation, test, gate or final store that is not also in the train or
visible store.

### What comes back, and its limits

After a run (and after its processes are stopped) the host never downloads
a folder. A program it sends packs one tar inside the sandbox; the host
downloads that single file and checks every member again before writing it.
The tar holds only folders and regular files with one link each; links are
never followed. Observed in a real sandbox, `openshell sandbox download`
itself refuses a top-level link that resolves outside `/sandbox` (but
follows one that stays inside), returns links inside a folder as links,
returns a hard link as a copy of its target, and accepts `..` while the
path stays inside `/sandbox`; none of that matters once only the packed
file is downloaded.

| What | Rule (per run) |
|---|---|
| a candidate (`outbox/<n>`, the first 5 by number) | only folders and regular files with one link, readable; `rule.yml` at most 4 KiB; at most 64 files, each at most 64 KiB, 256 KiB in all. Otherwise it gets `format` from the increment, without reaching the round, and its rule text is not recorded |
| other entries of `outbox/` | ignored |
| `notes.md` | a regular file of at most 256 KiB; otherwise the saved notes stay (a deleted `notes.md` becomes empty) |
| `work/` | only folders and regular files with one link; at most 2,000 files, each at most 8 MiB, 32 MiB in all; otherwise the saved scratch space stays |
| transcript | the first 64 MiB are stored; then a final line `{"type": "autoresearch", "subtype": "transcript_truncated", ...}` says how much was dropped |
| the run's output in memory | read in pieces of at most 1 MiB; standard error kept up to 1 MiB |

The verdict history therefore records rule texts of at most 4 KiB. The
limits are `Limits` in [`proposers/layout.py`](proposers/layout.py).

A run is `claude --tools Bash,Read,Edit,Write,Glob,Grep --disallowedTools
WebSearch,WebFetch,Agent,Task,Skill,ToolSearch,mcp__* --strict-mcp-config
--mcp-config '{"mcpServers":{}}' --model <model> --effort <effort>
--dangerously-skip-permissions --output-format stream-json --verbose -p
<brief>`, inside the sandbox only, with a fresh home directory (no memory but
`notes.md`), non-essential traffic and claude.ai connectors disabled, and the
time limit from `proposers.toml`. The proposer gets files and a shell and
nothing else: no web search or fetch (server-side tools that would pass
through the allowed Anthropic endpoint), no subagents, no skills, no MCP
server. A transcript that nevertheless shows a web search or fetch block or
an MCP tool fails the increment (exit 2, saved state unchanged). A run that
fails or times out still contributes its outbox.

A run counts as finished only when nothing it started is alive. OpenShell's
`exec --timeout` returns at the limit but kills nothing: the command and
anything it detached keep running (seen in a real sandbox). So after every
run, and again before every sync, the host kills every process in the
sandbox except its supervisor and main shell, and checks that none is left.
Only then is the outbox downloaded. If processes survive, the sandbox is
deleted: that proposer contributes nothing to the increment, keeps its saved
notes, and gets a new sandbox at the next sync.

### Preflight

`preflight outbox/<n>` (inside the sandbox) runs #40's `format` check, with
the native ids and the ids in `accepted/` as taken ids, and then, if the rule
file can be scanned, reports on the data the proposer sees: the lines the rule
flags in `train/mvvault/` and the share already flagged by native or accepted
rules, its rate there and in `clean/nox/`, and the flagged share at each
checkpoint of both training series. At a locality level other than `file`
it adds the `locality` counts on `train/mvvault/` and `clean/nox/`
(matches, matches that survive, extra matches) with the level's
thresholds, measured as the gate measures them on validation. It prints no
τ and no verdict of a hidden gate. It works on stores it builds from the
sandbox's own files (`preflight --prepare`, run at every sync, which also
passes the experiment's scorer settings at levels other than `file`;
without them preflight uses the image's `config.toml`).

### A pilot

The live pilot (one increment, one proposer, discarded afterwards) is the
experimenter's step:

```bash
sed 's/^proposers = 3/proposers = 1/' autoresearch/proposers.toml > /tmp/pilot.toml
export CLAUDE_CODE_OAUTH_TOKEN=...   # from `claude setup-token`, in this shell only
uv run python -m autoresearch.proposers increment --proposers /tmp/pilot.toml --state autoresearch/out/pilot
openshell logs "$(uv run python -m autoresearch.proposers sandboxes --proposers /tmp/pilot.toml --state autoresearch/out/pilot)"
uv run python -m autoresearch.proposers cleanup --proposers /tmp/pilot.toml --state autoresearch/out/pilot --discard-state
```

It shows what the script cannot show without a token: that Claude Code
accepts the token in the sandbox, reaches the API under the policy with
non-essential traffic disabled (the sandbox log lists any denied endpoint),
how a subscription-limit error
looks in the transcript, and the time a run takes.

In the pilot's transcript, confirm that no web tool was available or used:

- the first `"type":"system"` event with `"subtype":"init"` lists under
  `"tools"` only `Bash`, `Read`, `Edit`, `Write`, `Glob` and `Grep` (no
  `WebSearch`, `WebFetch`, `Agent` or `Task`, no `mcp__` name), and its
  `"mcp_servers"` list is empty;
- no event holds a content block of type `server_tool_use`,
  `web_search_tool_result` or `web_fetch_tool_result`, or a `tool_use` named
  `WebSearch` or `WebFetch` (the increment would have failed on these, so a
  completed pilot already shows their absence):

  ```bash
  grep -c -E '"(server_tool_use|web_search_tool_result|web_fetch_tool_result)"|"name": ?"(WebSearch|WebFetch)"' TRANSCRIPT.jsonl   # 0
  head -c 3000 TRANSCRIPT.jsonl   # the init event and its "tools"
  ```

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
- **Subscription-limit detection.** A limit is recognised by the wording of
  Claude Code's final error (`usage limit`, `hit your limit`, ...) in the
  `result` message or in non-JSON output. The wording is not verified
  against a real limit; check the pilot's transcript if a limit ends a run
  without exit status 75.
- **The token inside the sandbox.** See [The token](#the-token): a
  proposer can read it, and an encoding the search does not know would be
  saved.
- **Deviations from #41.** The ast-grep documentation is uploaded with the
  read-only paths at every sync instead of being built into the image (the
  effect is the same: a pristine copy each increment). The upload guard
  leaves out contents that the train or visible store also holds, and empty
  files: they are visible anyway, and otherwise every upload of the
  training code would be refused.
- **Rule ids.** The brief says an id starts with `auto-`; `format` also
  requires lowercase hyphenated words. Preflight reports a violation.
- **Class rules at level `function`.** A rule whose match is the class
  node of a class with methods has no unit and fails (the class holds
  functions). A proposer who means a property of the class header must
  match the header's parts (`argument_list`, the name, a decorator), not
  the class node; class nodes of classes without methods are fine
  (`empty-exception-subclass` passes). The approved function brief does
  not say this; it is the experimenter's call whether to add it.
- **Locality artefacts at level `line`.** A line cut out of context can
  parse as a statement of its own: a line from the middle of a call
  (`comprehension-used-but-ignored-result`, 10 extra matches on the visible
  code) or a class header alone (`empty-exception-subclass`, 26). These
  count as extra, as they would when the rule is run on one edited line.
  At level `function`, only the cut node of a header fragment is exempt.
- **Fragment size at level `function`.** A fragment is masked in place,
  so it is as long as the file up to its unit's end: a module of n
  top-level statements costs about n²/2 blank lines of fragments. Typical
  files are small; a module of tens of thousands of statements would make
  the cache large.
- **What locality cannot see.** Measured with the review's probes:
  `nthChild` inside one growing function (a dispatcher that gains a branch
  per feature) passes at level `function` (10 of 10 matches survive, no
  extra); a rule that mixes a local alternative with a file-level one
  stays under the thresholds when the file-level part is rare (1 such
  match in 151 passes; 3 in 45 fails). Signals inside one function that
  correlate with module size (a function referencing many module
  constants) and names that only appear in late features pass too;
  `trend` and `clean-ratio` have to stop them. Functions nested in one
  outer function share its unit, so a rule that compares them passes: a
  literal copied between `load` and `save` defined inside `def main():`,
  or between two methods of a class defined inside a function, survives
  (1 of 1 match, no extra). So the approved function brief's sentence "A
  rule that compares a function with another one, or that looks at the
  position in the module, will fail `locality`" does not hold for
  functions nested in one outer function; the brief is unchanged.
- **Scratch space.** `work/` is saved and uploaded in full at every
  increment, within its limits (see
  [What comes back](#what-comes-back-and-its-limits)). The upload guard
  covers it too: if a proposer writes a file whose bytes equal a held-out
  Python file (only plausible for a trivial file), every later increment
  stops with the file's name until it is removed from
  `current/proposers/<p>/work/` (and `manifest.json` updated, or the
  previous generation used).
