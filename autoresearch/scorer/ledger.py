"""The append-only ledger of every evaluation, and the state it implies.

One JSON object per line. Record kinds:

- `format`: a candidate folder rejected by the format gate, before any
  scoring. It is not an evaluation and consumes no validation query. It is
  final for the rule content (`final: true`) when the rule file itself is at
  fault; a rejection for fixtures or for an id another rule uses is not,
  because those can be fixed without changing the rule.
- `evaluation`: one scored rule content (merged candidates share it), with
  every gate's measured values and the verdict. Its digests are answered
  from the ledger forever after.
- `round`: the end of a round, with its verdicts.
- `final-start` and `final`: the final evaluation. Either one locks the
  test block for good.

Proposers never see the ledger.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

ACCEPTED = "accepted"
FINAL_KINDS = frozenset({"final-start", "final"})


class FinalLockError(RuntimeError):
    """Raised when the final evaluation has started: the test block is spent."""


class Ledger:
    """The ledger file of one experiment state directory."""

    def __init__(self, path: Path) -> None:
        """Address the ledger at `path`; it need not exist yet."""
        self.path = path

    def records(self) -> tuple[dict[str, Any], ...]:
        """Every record, in order."""
        if not self.path.is_file():
            return ()
        return tuple(
            json.loads(line)
            for line in self.path.read_text("utf-8").splitlines()
            if line.strip()
        )

    def append(self, records: Sequence[Mapping[str, Any]]) -> None:
        """Append records all at once, or not at all.

        The new ledger is written to a temporary sibling, flushed and renamed
        over the old one, so an interruption leaves either every record or
        none of them, never a partial line.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        old = self.path.read_bytes() if self.path.is_file() else b""
        new = "".join(
            json.dumps(record, sort_keys=True) + "\n" for record in records
        ).encode("utf-8")
        with NamedTemporaryFile(
            dir=self.path.parent,
            prefix=f".{self.path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            stream.write(old + new)
            stream.flush()
            os.fsync(stream.fileno())
            temporary = Path(stream.name)
        try:
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
        directory = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def final_started(self) -> bool:
        """Whether a final evaluation has started (the test lock)."""
        return any(record["kind"] in FINAL_KINDS for record in self.records())

    def refuse_after_final(self, action: str) -> None:
        """Raise `FinalLockError` if the final evaluation has started."""
        if self.final_started():
            raise FinalLockError(
                f"the ledger at {self.path} holds a final evaluation; "
                f"no {action} may run after it"
            )

    def verdicts(self) -> dict[str, str]:
        """Recorded verdict per evaluated rule content digest."""
        return {
            digest: record["verdict"]
            for record in self.records()
            if record["kind"] == "evaluation"
            for digest in record["digests"]
        }

    def answers(self) -> dict[str, str]:
        """Final verdict per rule content digest: evaluations and final formats."""
        answers = {
            record["digest"]: record["verdict"]
            for record in self.records()
            if record["kind"] == "format" and record.get("final")
        }
        return {**answers, **self.verdicts()}

    def failed_gates(self) -> dict[str, list[str]]:
        """Every failed gate per evaluated rule content digest, where recorded.

        Only evaluations of a run that tells proposers every failed gate
        record the list; the others hold the first in `verdict`.
        """
        return {
            digest: list(record["failed_gates"])
            for record in self.records()
            if record["kind"] == "evaluation" and "failed_gates" in record
            for digest in record["digests"]
        }

    def accepted(self) -> dict[str, str]:
        """Rule id per accepted rule content digest (the representative's)."""
        return {
            record["digest"]: record["rule_id"]
            for record in self.records()
            if record["kind"] == "evaluation" and record["verdict"] == ACCEPTED
        }

    def evaluated_total(self) -> int:
        """Distinct rule contents evaluated so far (format rejections excluded)."""
        return len(self.verdicts())

    def next_round(self) -> int:
        """Number of the next round."""
        rounds = [r["round"] for r in self.records() if r["kind"] == "round"]
        return max(rounds, default=0) + 1
