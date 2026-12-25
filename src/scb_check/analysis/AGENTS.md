# `analysis/` — finding helpers and source IO

This layer keeps analysis that is intentionally separate from generic tree walking:

- [`astgrep.py`](astgrep.py) shells out to the `sg` binary and returns ast-grep hits.
- [`clones.py`](clones.py) uses parser-native tree-sitter data preserved on parsed file artifacts to hash duplicate syntax blocks across supported languages.
- [`source.py`](source.py) is the shared source IO/dispatch boundary for check and diff, with UTF-8 replacement fallback and warn-and-skip failures.
- [`tree_diff.py`](tree_diff.py) pairs finished analyses for churn: `sloc_texts(analysis, root)` projects one analysis to a read-only `SlocTexts` mapping (relative path → ordered SLOC line texts), `pair_sloc_texts(earlier, later)` returns per-file `FileChurn` facts, and `pair_sloc_changes(before, after, before_root, after_root)` composes both for `diff`. `report` keeps one projection per snapshot and pairs neighboring steps.

Source directives, SLOC accounting, parser dispatch, symbol extraction, string-literal helpers, semantic context, and structural rules live under [`../tree_walking/`](../tree_walking/) and [`../rules/`](../rules/), not here.

## Invariants

- **Line numbers are 1-indexed at the module boundary.** Tree-sitter exposes 0-indexed `.start_point[0]`; clone findings emit `+ 1`.
- **Clone line counts use `ParsedFile.module.sloc_lines`.** Reuse parser SLOC rather than introducing a second implementation.
- **Snapshot comparisons reuse full analysis.** Each side receives ordinary source loading and findings independently; pure report comparison belongs in reporting.
- **Churn pairing is pure and reuses retained facts.** `sloc_texts` takes ordered SLOC line texts from the source lines and SLOC line sets an `AnalysisResult` already holds; `pair_sloc_texts` pairs files by path relative to each tree root (no rename or move detection) and compares those texts. Keep `pair_sloc_changes` their composition so `diff` and `report` count identically. The module never rereads source, re-parses, or reads Git history. A replaced block of `a` old by `b` new lines is `min(a, b)` changed plus the surplus added or deleted, so a replaced line counts once, as changed, never also as deleted; `FileChurn` keeps added, changed, and deleted counts with the later tree's SLOC. Counting conventions are canonical in the [`Churn` docstrings](../metrics/churn.py); keep this module and those docstrings in step.
- **Most findings are frozen dataclasses** from [`../models.py`](../models.py); emit tuples across module boundaries, never lists.

## Scoring-sensitive surfaces

These drive the verbosity/erosion numbers — change with care:

- `CLONE_NODE_TYPES` in [`clones.py`](clones.py) and language clone configs under [`../tree_walking/languages/`](../tree_walking/languages/) — which block types get hashed.
- `_hash_ast_subtree` / `_normalize_ast` — identifier and literal normalization.

## ast-grep boundary

[`astgrep.run_sg`](astgrep.py) tries a global `sg` binary first, then falls back to package-managed ast-grep executables next to Python if global `sg` is missing or fails. It returns `()` when no binary succeeds, OSError persists, all exits are non-zero, or JSON is unparseable — it **never raises**. That's deliberate: a missing ast-grep binary degrades gracefully rather than failing the run. Tests monkeypatch `scb_check.pipeline.run_sg` (where it's imported) rather than the subprocess itself.
