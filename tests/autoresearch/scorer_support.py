"""Support for the autoresearch scorer tests: generated benchmarks and a fake ast-grep.

The fake replaces scb-check's ast-grep boundary where the pipeline imports it
and where the scorer calls it. It derives hits from file content: a marker
`hit:RULE` (or `hit:RULE+N` for a hit spanning N further lines) produces a hit
on that line for every rule id present in the scanned rules file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

import yaml

from scb_check.models import AstGrepHit

# Real bundled rule ids, so the pipeline's rules file contains them.
RULE_A = "empty-init"
RULE_B = "unnecessary-lambda"
RULE_C = "pointless-lambda-call"

_MARKER = re.compile(r"hit:([\w-]+)(?:\+(\d+))?")


@dataclass
class FakeSg:
    """Content-derived ast-grep stand-in that records every scanned file's text."""

    scanned: list[str] = field(default_factory=list)
    working: bool = True
    rejects: frozenset[str] = frozenset()

    def __call__(
        self, files: tuple[Path, ...], rules_path: Path
    ) -> tuple[AstGrepHit, ...]:
        """Return a hit per marker whose rule id is in `rules_path`.

        Like a failed ast-grep run, returns nothing when not `working` or
        when the rules contain an id in `rejects`.
        """
        ids = {
            document["id"]
            for document in yaml.safe_load_all(rules_path.read_text("utf-8"))
            if isinstance(document, dict) and "id" in document
        }
        if not self.working or ids & self.rejects:
            return ()
        hits = []
        for file in files:
            text = file.read_text("utf-8", errors="replace")
            self.scanned.append(text)
            for number, line in enumerate(text.splitlines(), start=1):
                hits.extend(
                    AstGrepHit(
                        file=file.resolve(),
                        line=number,
                        end_line=number + int(match[2] or 0),
                        col=0,
                        end_col=1,
                        rule_id=match[1],
                        matched_text=line,
                    )
                    for match in _MARKER.finditer(line)
                    if match[1] in ids
                )
        return tuple(hits)

    def contents(self) -> list[str]:
        """Scanned texts other than the scorer's canary file."""
        return [
            text
            for text in self.scanned
            if "autoresearch_scorer_canary" not in text
        ]


@dataclass
class Fakes:
    """The fake at each call site."""

    pipeline: FakeSg
    scorer: FakeSg


@dataclass
class Bench:
    """A generated benchmark: snapshot trees, manifests and one config."""

    root: Path
    config: Path
    store: Path

    def snapshot(self, name: str, files: dict[str, str]) -> str:
        """Write a snapshot tree; return its path relative to `root`."""
        directory = self.root / "snapshots" / name
        for relative, text in files.items():
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return f"snapshots/{name}"

    def manifest(
        self, name: str, steps: list[str], series: dict[str, dict[str, str]]
    ) -> Path:
        """Write a manifest whose snapshot paths are relative to `root`."""
        lines = [f"steps = {steps!r}".replace("'", '"'), ""]
        for series_name, entries in series.items():
            lines.append(f"[series.{series_name}]")
            lines.extend(
                f'"{step}" = "{path}"' for step, path in entries.items()
            )
            lines.append("")
        path = self.root / f"{name}.toml"
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def candidate(self, name: str, rule_id: str) -> Path:
        """Write a candidate rule file with one rule."""
        path = self.root / f"{name}.yaml"
        path.write_text(
            f"id: {rule_id}\nlanguage: python\nseverity: warning\n"
            f"message: test rule\nrule:\n  pattern: {rule_id.replace('-', '_')}\n",
            encoding="utf-8",
        )
        return path


def lines(*rows: str) -> str:
    """Join source rows into file text."""
    return "\n".join(rows) + "\n"


def code(rule_a: int = 0, rule_b: int = 0, total: int = 10) -> str:
    """Python text: `rule_a` lines hit by RULE_A, `rule_b` by RULE_B, `total` SLOC."""
    rows = [f"a{i} = {i}  # hit:{RULE_A}" for i in range(rule_a)]
    rows += [f"b{i} = {i}  # hit:{RULE_B}" for i in range(rule_b)]
    rows += [f"f{i} = {i}" for i in range(total - len(rows))]
    return lines(*rows)


def trend_bench(bench: Bench) -> tuple[Path, Path]:
    """Two manifests sharing problem `alpha`; `beta` only in the first.

    RULE_A's share rises in every series and RULE_B's falls in `alpha`.
    """
    first = bench.manifest(
        "first",
        ["1", "2", "3"],
        {
            "alpha": {
                str(step): bench.snapshot(
                    f"first-alpha-{step}", {"m.py": code(step, 4 - step)}
                )
                for step in (1, 2, 3)
            },
            "beta": {
                str(step): bench.snapshot(
                    f"first-beta-{step}", {"m.py": code(step, 1)}
                )
                for step in (1, 2, 3)
            },
        },
    )
    second = bench.manifest(
        "second",
        ["1", "2", "3"],
        {
            "alpha": {
                str(step): bench.snapshot(
                    f"second-alpha-{step}",
                    {"m.py": code(step + 1, 4 - step, total=12)},
                )
                for step in (1, 3)
            },
        },
    )
    return first, second
