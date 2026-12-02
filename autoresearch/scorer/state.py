"""An experiment state directory: ledger, accepted auto rules and verdicts.

    <state>/
      ledger.jsonl              append-only, never shown to proposers
      rules/<rule id>/          accepted auto rules with their fixtures
      verdicts/round-NNNN.json  candidate names and verdicts; at a locality
                                level other than `file`, also the survival
                                and extra shares of each evaluated candidate
      final/                    the final report

A round commits by appending its ledger records in one atomic replacement.
Accepted rules are staged under `rules/.staged-<digest>/` before that and
published under their ids after it; `recover` finishes or discards whatever
an interruption left, and rewrites a missing verdict file from the ledger.

The default is `autoresearch/out/state` (gitignored). A throwaway state, such
as a demonstration, must use a different directory.
"""

from __future__ import annotations

import fcntl
import hashlib
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from autoresearch.scorer.ledger import Ledger
from autoresearch.scorer.store import write_json
from autoresearch.scorer.submissions import NEGATIVE
from autoresearch.scorer.submissions import POSITIVE
from autoresearch.scorer.submissions import RULE_FILE
from autoresearch.scorer.submissions import Submission
from autoresearch.scorer.submissions import is_safe_rule_id

DEFAULT_STATE = Path("autoresearch/out/state")
_STAGED = ".staged-"


@dataclass(frozen=True, slots=True)
class AcceptedRule:
    """One accepted auto rule as kept in the state directory."""

    rule_id: str
    folder: Path
    digest: str

    @property
    def rule_file(self) -> Path:
        """The rule's YAML file."""
        return self.folder / RULE_FILE


@dataclass(frozen=True, slots=True)
class ExperimentState:
    """File layout of one state directory."""

    root: Path

    @property
    def ledger(self) -> Ledger:
        """The state's ledger."""
        return Ledger(self.root / "ledger.jsonl")

    @property
    def rules_dir(self) -> Path:
        """Accepted auto rules, one folder per rule id."""
        return self.root / "rules"

    @property
    def verdicts_dir(self) -> Path:
        """One verdict file per round."""
        return self.root / "verdicts"

    @property
    def final_dir(self) -> Path:
        """The final evaluation's report."""
        return self.root / "final"

    def accepted_rules(self) -> tuple[AcceptedRule, ...]:
        """Accepted rules, by id; raises when they disagree with the ledger."""
        rules = []
        if self.rules_dir.is_dir():
            for folder in sorted(self.rules_dir.iterdir()):
                if folder.is_dir() and not folder.name.startswith("."):
                    digest = hashlib.sha256(
                        (folder / RULE_FILE).read_bytes()
                    ).hexdigest()
                    rules.append(AcceptedRule(folder.name, folder, digest))
        recorded = self.ledger.accepted()
        found = {rule.digest: rule.rule_id for rule in rules}
        if found != recorded:
            raise ValueError(
                f"accepted rules in {self.rules_dir} disagree with the ledger "
                f"(on disk {sorted(found.values())!r}, "
                f"in the ledger {sorted(recorded.values())!r})"
            )
        return tuple(rules)

    def verdict_file(self, number: int) -> Path:
        """The verdict file of round `number`."""
        return self.verdicts_dir / f"round-{number:04d}.json"

    def stage_accepted(self, submission: Submission) -> None:
        """Copy an accepted candidate's rule and fixtures into a staging folder.

        The folder is published under the rule id by `recover` once the
        ledger records the acceptance, and discarded otherwise.
        """
        if submission.rule_id is None or not is_safe_rule_id(
            submission.rule_id
        ):
            raise ValueError(
                f"{submission.name}: rule id {submission.rule_id!r} is not a "
                "safe folder name"
            )
        staging = self.rules_dir / f"{_STAGED}{submission.digest}"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        shutil.copyfile(submission.rule_file, staging / RULE_FILE)
        for fixtures in (POSITIVE, NEGATIVE):
            (staging / fixtures).mkdir()
            for path in sorted((submission.folder / fixtures).glob("*.py")):
                shutil.copyfile(path, staging / fixtures / path.name)

    def recover(self) -> None:
        """Finish what a committed round left undone; discard the rest.

        Staged rules whose content the ledger accepted are renamed to their
        id; other staged folders are deleted. Every round in the ledger gets
        its verdict file. Safe to run at any time.
        """
        accepted = self.ledger.accepted()
        if self.rules_dir.is_dir():
            for staging in sorted(self.rules_dir.glob(f"{_STAGED}*")):
                digest = staging.name.removeprefix(_STAGED)
                target = self.rules_dir / accepted.get(digest, "")
                if digest in accepted and not target.exists():
                    staging.rename(target)
                else:
                    shutil.rmtree(staging)
        for record in self.ledger.records():
            if record["kind"] == "round":
                path = self.verdict_file(record["round"])
                if not path.is_file():
                    shares = record.get("locality", {})
                    listed = record.get("failed_gates", {})
                    write_json(
                        path,
                        [
                            {
                                "candidate": name,
                                "verdict": value,
                                **shares.get(name, {}),
                                **(
                                    {"failed_gates": listed[name]}
                                    if name in listed
                                    else {}
                                ),
                            }
                            for name, value in record["verdicts"].items()
                        ],
                    )

    @contextmanager
    def exclusive(self, action: str) -> Iterator[None]:
        """Hold the state's lock: one round or final at a time."""
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".state.lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise StateBusyError(
                    f"another round or final evaluation is using {self.root}; "
                    f"the {action} did not start"
                ) from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


class StateBusyError(RuntimeError):
    """Raised when another round or final evaluation holds the state."""
