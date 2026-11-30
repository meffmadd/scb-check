# `autoresearch/` — rule-discovery experiment (#38)

Experiment tooling on the long-lived `autoresearch` branch. See
[README.md](README.md) for usage and definitions.

## Rules

- **Never change `src/scb_check/`** from this work. Use scb-check only as a library: `analyze`, `load_config` / `config_sha256`, `rules_file` / `rule_texts`, `run_sg`, `read_report_data`, `ensure_files_parsed`.
- **Keep benchmark data out of git.** Stores, reports, ablation tables and benchmark code go under `autoresearch/out/`, which is gitignored. Manifests outside the repo are read in place by absolute path, because their relative snapshot paths resolve against their own directory.
- **Never let ast-grep fail silently.** Scans go through [`scorer/astgrep.py`](scorer/astgrep.py) `scan`, which adds a canary and raises `AstGrepUnavailableError` if the canary hit is missing. Don't call `run_sg` anywhere else.
- **Parity is the contract.** [`scorer/trend.py`](scorer/trend.py) mirrors the report's private trend summary, and [`scorer/manifests.py`](scorer/manifests.py) mirrors the report's manifest rules. After changing either, or anything that affects snapshot values, regenerate reports on `main` and run `parity` on real data.
- **Store identity.** A store records the config digest, a digest of the bundled rule texts, the scb-check version, the `ast-grep-cli` version and `STORE_FORMAT`. Bump `STORE_FORMAT` when the stored data changes shape.
- **Out of scope until later slices:** split files, test lock, clean corpus, gates, ledger, sandboxes and proposers.

## Layout

- [`scorer/store.py`](scorer/store.py) — store layout, identity, `build` (parallel, incremental) and `load_corpus`.
- [`scorer/candidates.py`](scorer/candidates.py) — candidate scans over the content store, cached by rule digest.
- [`scorer/scoring.py`](scorer/scoring.py) — rule-set specs, series selection and `evaluate`.
- [`scorer/trend.py`](scorer/trend.py), [`scorer/bootstrap.py`](scorer/bootstrap.py) — τ, summaries and the paired bootstrap over problems.
- [`scorer/commands.py`](scorer/commands.py) — `score`, `compare` and `ablate`; [`scorer/parity.py`](scorer/parity.py) — `parity`; [`scorer/cli.py`](scorer/cli.py) — Typer entry (`python -m autoresearch.scorer`).

## Tests

These live in [`tests/autoresearch/`](../tests/autoresearch/). The `fakes` fixture replaces `run_sg` both where scb-check's pipeline imports it and where the scorer calls it (`autoresearch.scorer.astgrep.run_sg`). The fake derives hits from `hit:RULE` markers in file content. Builds in tests use `jobs=1`, because monkeypatches don't reach worker processes. The one parallel test uses the real ast-grep and is marked `integration`.
