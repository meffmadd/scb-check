"""An experiment state directory: ledger, accepted auto rules and verdicts.

    <state>/
      ledger.jsonl              append-only, never shown to proposers
      rules/<rule id>/          accepted auto rules with their fixtures
      verdicts/round-NNNN.json  candidate names and verdicts, no numbers
      final/                    the final report

The default is `autoresearch/out/state` (gitignored). A throwaway state, such
as a demonstration, must use a different directory.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path

from autoresearch.scorer.ledger import Ledger
from autoresearch.scorer.submissions import NEGATIVE
from autoresearch.scorer.submissions import POSITIVE
from autoresearch.scorer.submissions import RULE_FILE
from autoresearch.scorer.submissions import Submission
from autoresearch.scorer.submissions import is_safe_rule_id

DEFAULT_STATE = Path("autoresearch/out/state")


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

    def add_accepted(self, submission: Submission) -> None:
        """Copy an accepted candidate's rule and fixtures under its rule id."""
        if submission.rule_id is None or not is_safe_rule_id(
            submission.rule_id
        ):
            raise ValueError(
                f"{submission.name}: rule id {submission.rule_id!r} is not a "
                "safe folder name"
            )
        target = self.rules_dir / submission.rule_id
        staging = self.rules_dir / f".{submission.rule_id}.tmp"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        shutil.copyfile(submission.rule_file, staging / RULE_FILE)
        for fixtures in (POSITIVE, NEGATIVE):
            (staging / fixtures).mkdir()
            for path in sorted((submission.folder / fixtures).glob("*.py")):
                shutil.copyfile(path, staging / fixtures / path.name)
        staging.rename(target)
