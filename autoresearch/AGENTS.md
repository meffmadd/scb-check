# `autoresearch/` — rule-discovery experiment (#38)

Experiment tooling on the long-lived `autoresearch` branch. See
[README.md](README.md) for usage and definitions.

## Rules

- **Never change `src/scb_check/`** from this work. Use scb-check only as a library: `analyze`, `load_config` / `config_sha256`, `rules_file` / `rule_texts`, `run_sg`, `read_report_data`, `ensure_files_parsed`.
- **Keep benchmark data out of git.** Stores, reports, ablation tables and benchmark code go under `autoresearch/out/`, which is gitignored. Manifests outside the repo are read in place by absolute path, because their relative snapshot paths resolve against their own directory.
- **Never let ast-grep fail silently.** Scans go through [`scorer/astgrep.py`](scorer/astgrep.py) `scan`, which adds a canary and raises `AstGrepUnavailableError` if the canary hit is missing. Builds wrap `analyze` in `checked_native_scans`, which routes the pipeline's own scans through `scan` too. Don't call `run_sg` anywhere else.
- **Parity is the contract.** [`scorer/trend.py`](scorer/trend.py) mirrors the report's private trend summary, and [`scorer/manifests.py`](scorer/manifests.py) mirrors the report's manifest rules. After changing either, or anything that affects snapshot values, regenerate reports on `main` and run `parity` on real data.
- **Candidates only on visible or round data.** Every candidate scan goes through `candidate_lines`, which calls `Corpus.require_candidate_scans`: only `train`, `validation`, `visible` and `gate` role stores, or a store `final` unlocked, qualify. Tests that score candidates on a bench store build it with `role="validation"`.
- **Store identity.** A store records the config digest, a digest of the bundled rule texts, the scb-check version, the `ast-grep-cli` version and `STORE_FORMAT`. Bump `STORE_FORMAT` when the stored data changes shape.
- **Never open a locked store** (`test`, `final`) outside [`scorer/final.py`](scorer/final.py). `load_corpus(..., unlock=True)` appears nowhere else, and no round or test fixture may score test data. A final evaluation marks both stores as used (`claim_for_final`); a marked store is never unlocked again, so every test that runs `final` builds its own stores.
- **Never run `final` on real data** without the experimenter. Demonstrations use their own `--state` directory.
- **Verdicts carry no numbers.** Measured values go to the ledger only; proposers never see it.
- **Determinism.** A round's verdicts and ledger values (time aside) depend only on candidate contents, stores, accepted rules and `config.toml`, never on folder order. Keep sorting by name or digest.
- **The brief is approved text.** [`proposers/brief.md`](proposers/brief.md) is the experimenter's wording; never edit it. Every path and command it names must exist in a synced sandbox ([`proposers/layout.py`](proposers/layout.py) is the contract); change the implementation, not the brief.
- **The token.** `CLAUDE_CODE_OAUTH_TOKEN` is read from the environment at run time and reaches a run only on standard input. Never put it in an argument, `--env`, a file, the image, the state or a message; redact it (`Redactor`) in everything that comes back. Tests use a fake value.
- **No Claude session outside the experimenter's pilot.** Tests and checks replace the proposer; `check` runs `claude --version` only. Permission prompts are skipped only inside the sandbox.
- **No Python source in the image.** Held-out clean projects include stdlib modules and `rich`; the Dockerfile ships bytecode only, leaves out `rich`, and copies only `image.IMAGE_MODULES` (preflight's import closure, tested). Never add corpus, split or role code or scb-check's README to the image. `check` hashes every readable file in a sandbox against the held-out digests.
- **Uploads come from the allowlist in [`proposers/uploads.py`](proposers/uploads.py)** and pass `guard` before any upload. The guard lists the held-out stores' `contents/` folders; it opens no store.
- **The increment never calls `final`**, and it replaces the saved state only through `SavedState.commit`, after every step succeeded.

## Layout

- [`scorer/store.py`](scorer/store.py) — store layout, identity, `build` (parallel, incremental) and `load_corpus`.
- [`scorer/candidates.py`](scorer/candidates.py) — candidate scans over the content store, cached by rule digest.
- [`scorer/scoring.py`](scorer/scoring.py) — rule-set specs, series selection and `evaluate`.
- [`scorer/trend.py`](scorer/trend.py), [`scorer/bootstrap.py`](scorer/bootstrap.py) — τ, summaries and the paired bootstrap over problems.
- [`scorer/commands.py`](scorer/commands.py) — `score`, `compare` and `ablate`; [`scorer/parity.py`](scorer/parity.py) — `parity`; [`scorer/cli.py`](scorer/cli.py) — Typer entry (`python -m autoresearch.scorer`).
- [`scorer/settings.py`](scorer/settings.py) — thresholds from [`config.toml`](config.toml); [`scorer/splits.py`](scorer/splits.py) — benchmark split and the split file [`splits.toml`](splits.toml); [`scorer/corpus.py`](scorer/corpus.py) — clean corpus pinning, extraction and rebalancing; [`scorer/roles.py`](scorer/roles.py) — one store per role, test and final locked.
- [`proposers/`](proposers/) — slice 3: [`settings.py`](proposers/settings.py) ([`proposers.toml`](proposers.toml)), [`layout.py`](proposers/layout.py) (sandbox contract, sync script), [`uploads.py`](proposers/uploads.py) (allowlisted staging, upload guard), [`sandbox.py`](proposers/sandbox.py) (the `Backend` seam and OpenShell), [`increment.py`](proposers/increment.py) (one increment, saved-state generations), [`preflight.py`](proposers/preflight.py) (in-sandbox tool), [`image.py`](proposers/image.py) and [`image/Dockerfile`](proposers/image/Dockerfile), [`policy.yaml`](proposers/policy.yaml), [`check.py`](proposers/check.py) (scripted real-sandbox check), [`cli.py`](proposers/cli.py) (`python -m autoresearch.proposers`).
- [`scorer/submissions.py`](scorer/submissions.py) — candidate format and the `format` gate; [`scorer/rates.py`](scorer/rates.py) — line maps and per-problem rates; [`scorer/gates.py`](scorer/gates.py) — scored gates; [`scorer/ledger.py`](scorer/ledger.py), [`scorer/state.py`](scorer/state.py) — ledger and state directory; [`scorer/binding.py`](scorer/binding.py) — digests of thresholds, split and role stores that every record carries and every round checks; [`scorer/rounds.py`](scorer/rounds.py) — one round; [`scorer/final.py`](scorer/final.py) — the once-only final; [`scorer/experiment_cli.py`](scorer/experiment_cli.py) — their commands.

## Tests

These live in [`tests/autoresearch/`](../tests/autoresearch/). The `fakes` fixture replaces `run_sg` both where scb-check's pipeline imports it and where the scorer calls it (`autoresearch.scorer.astgrep.run_sg`). The fake derives hits from `hit:RULE` markers in file content. Builds in tests use `jobs=1`, because monkeypatches don't reach worker processes. The one parallel test uses the real ast-grep and is marked `integration`. Increment tests ([`proposer_support.py`](../tests/autoresearch/proposer_support.py)) replace the sandbox boundary with `FakeSandboxes` (folders; the sync script runs for real, a proposer is a function) and the round with `FakeEvaluator` (canned verdicts by rule id). Round and final tests share role stores built once per module (`built` in `conftest.py`, from [`experiment_support.py`](../tests/autoresearch/experiment_support.py)); each test gets its own state directory.
