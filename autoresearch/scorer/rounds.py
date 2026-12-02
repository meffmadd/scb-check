"""One evaluation round over a folder of candidate folders.

1. A candidate whose rule content the ledger already holds gets its recorded
   verdict; nothing is evaluated again (rejection is final). A `format`
   rejection is final only when the rule file itself is at fault.
2. Every other candidate folder passes the `format` gate or is rejected
   before any scoring. Each folder is checked on its own, because folders
   with the same rule content can differ in their fixtures.
3. Well-formed rule contents that flag exactly the same validation lines are
   merged; the shortest rule text (then the lowest digest) represents them.
   Contents that flag no validation line are not merged. At levels other
   than `file`, every content's locality is measured first and contents
   with different locality outcomes are not merged.
4. Merged groups are ordered by their own mean τ over the validation series
   where they fire, highest first (ties by digest), and run through the
   scored gates in that order (`locality` first, at levels other than
   `file`), so `novelty` sees rules accepted earlier in the same round.
5. Accepted rules are staged in the state; the ledger gets one record per
   format rejection, one per evaluation and one for the round, appended at
   once (the commit point); then the staged rules are published and the
   round's verdict file names each candidate with `accepted` or a gate name
   (and, at levels other than `file`, the locality shares of each
   evaluated candidate).
   An interrupted round is either fully recorded or not at all, and the
   next round starts by finishing or discarding what it left.

The verdicts depend only on the candidates' contents, the stores, the
accepted set and the settings, not on the order of folders on disk.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any

from autoresearch.scorer.astgrep import AstGrepUnavailableError
from autoresearch.scorer.astgrep import require_ast_grep
from autoresearch.scorer.binding import current_binding
from autoresearch.scorer.binding import require_binding
from autoresearch.scorer.gates import FORMAT
from autoresearch.scorer.gates import OwnTrend
from autoresearch.scorer.gates import failed_gates
from autoresearch.scorer.gates import measure
from autoresearch.scorer.gates import own_trend
from autoresearch.scorer.gates import verdict
from autoresearch.scorer.ledger import ACCEPTED
from autoresearch.scorer.ledger import FinalLockError
from autoresearch.scorer.locality import measure_locality
from autoresearch.scorer.rates import clean_mean_rate
from autoresearch.scorer.rates import native_lines
from autoresearch.scorer.rates import rule_lines
from autoresearch.scorer.rates import union_lines
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.roles import open_role
from autoresearch.scorer.settings import Settings
from autoresearch.scorer.splits import DEFAULT_SPLIT_FILE
from autoresearch.scorer.state import AcceptedRule
from autoresearch.scorer.state import ExperimentState
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.store import store_spent
from autoresearch.scorer.submissions import Submission
from autoresearch.scorer.submissions import check_format
from autoresearch.scorer.submissions import read_submission


@dataclass(frozen=True, slots=True)
class _Group:
    """Rule contents that flag the same validation lines, evaluated once."""

    members: tuple[Submission, ...]
    representative: Submission
    lines: dict[str, frozenset[int]]
    trend: OwnTrend

    @property
    def digests(self) -> list[str]:
        return sorted({str(member.digest) for member in self.members})

    @property
    def names(self) -> list[str]:
        return sorted(member.name for member in self.members)

    @property
    def order_key(self) -> tuple[bool, float, str]:
        tau = self.trend.mean_tau
        return (tau is None, -(tau or 0.0), str(self.representative.digest))


def run_round(
    candidates_dir: Path,
    layout: DataLayout,
    state: ExperimentState,
    settings: Settings,
    split_file: Path = DEFAULT_SPLIT_FILE,
) -> dict[str, Any]:
    """Evaluate every candidate folder in `candidates_dir`; see the module doc."""
    with state.exclusive("round"):
        return _run_round(candidates_dir, layout, state, settings, split_file)


def _run_round(
    candidates_dir: Path,
    layout: DataLayout,
    state: ExperimentState,
    settings: Settings,
    split_file: Path,
) -> dict[str, Any]:
    state.ledger.refuse_after_final("round")
    binding = current_binding(layout, settings, split_file)
    require_binding(state.ledger.records(), binding)
    if store_spent(layout.store("test")):
        raise FinalLockError(
            f"the test store at {layout.store('test')} was scored by a final "
            "evaluation; no round may run after it"
        )
    validation = open_role(layout, "validation")
    gate = open_role(layout, "gate")
    require_ast_grep(validation.store.canary_dir)
    clean_mean_rate(gate, {})
    state.recover()
    accepted = state.accepted_rules()
    work = _Round(state, settings, validation, binding)
    fresh = work.answer_known(_read_candidates(candidates_dir))
    well_formed = work.check_formats(
        fresh, _taken_ids(fresh, validation.native_rule_ids, accepted)
    )
    scannable = work.scan_round_data(well_formed, gate)
    localities = _localities(scannable, validation, settings)
    newly_accepted = work.run_gates(
        _merge(scannable, validation, settings, localities),
        gate,
        accepted,
        localities,
    )
    for submission in newly_accepted:
        state.stage_accepted(submission)
    return work.finish(len(accepted) + len(newly_accepted))


def _read_candidates(candidates_dir: Path) -> list[Submission]:
    return sorted(
        (
            read_submission(folder)
            for folder in candidates_dir.iterdir()
            if folder.is_dir() and not folder.name.startswith(".")
        ),
        key=lambda item: item.name,
    )


class _Round:
    """Verdicts and ledger records of one round as it proceeds."""

    def __init__(
        self,
        state: ExperimentState,
        settings: Settings,
        validation: Corpus,
        binding: dict[str, Any],
    ) -> None:
        self.state = state
        self.settings = settings
        self.validation = validation
        self.number = state.ledger.next_round()
        self.common = {
            "round": self.number,
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            **binding,
            "seed": settings.seed,
        }
        self.verdicts: dict[str, str] = {}
        self.locality: dict[str, dict[str, float | None]] = {}
        # Every failed gate per rejected candidate, when proposers see them.
        self.failed: dict[str, list[str]] = {}
        self.answered: list[str] = []
        self.records: list[dict[str, Any]] = []

    def answer_known(
        self, submissions: list[Submission]
    ) -> dict[str | None, list[Submission]]:
        """Answer rule contents in the ledger; group the rest by content."""
        recorded = self.state.ledger.answers()
        listed = self.state.ledger.failed_gates()
        fresh: defaultdict[str | None, list[Submission]] = defaultdict(list)
        for submission in submissions:
            if submission.digest in recorded:
                answer = recorded[submission.digest]
                self.verdicts[submission.name] = answer
                self.answered.append(submission.name)
                if self.settings.all_failed_gates and answer not in {
                    ACCEPTED,
                    FORMAT,
                }:
                    self.failed[submission.name] = listed.get(
                        str(submission.digest), [answer]
                    )
            else:
                fresh[submission.digest].append(submission)
        return fresh

    def check_formats(
        self,
        fresh: dict[str | None, list[Submission]],
        taken: frozenset[str],
    ) -> list[list[Submission]]:
        """Check every folder; return each content's well-formed folders.

        Folders of one rule content share the rule but not the fixtures, so
        each folder is checked on its own and only passing folders go on.
        """
        well_formed = []
        for digest, members in sorted(
            fresh.items(), key=lambda item: str(item[0])
        ):
            passing = []
            for member in members:
                check = check_format(
                    member,
                    max_rule_lines=self.settings.max_rule_lines,
                    min_positive=self.settings.min_positive,
                    min_negative=self.settings.min_negative,
                    taken_ids=taken,
                )
                if not check.problems:
                    passing.append(member)
                    continue
                self.verdicts[member.name] = FORMAT
                self.records.append(
                    {
                        **self.common,
                        "kind": "format",
                        "digest": digest,
                        "candidates": [member.name],
                        "problems": list(check.problems),
                        "final": check.final,
                        "verdict": FORMAT,
                    }
                )
            if passing:
                well_formed.append(passing)
        return well_formed

    def scan_round_data(
        self, well_formed: list[list[Submission]], gate: Corpus
    ) -> list[list[Submission]]:
        """Scan validation and gate data; a rule ast-grep fails on is `format`.

        A rule can pass its fixtures and still make ast-grep fail on some
        file. Such a rule gets a final `format` rejection instead of aborting
        the round, unless ast-grep itself stopped working, which raises.
        """
        scannable = []
        for members in well_formed:
            rule_file = members[0].rule_file
            try:
                rule_lines(self.validation, rule_file)
                rule_lines(gate, rule_file)
            except AstGrepUnavailableError:
                require_ast_grep(self.validation.store.canary_dir)
                self.records.append(
                    {
                        **self.common,
                        "kind": "format",
                        "digest": members[0].digest,
                        "candidates": sorted(m.name for m in members),
                        "problems": ["ast-grep failed on the round's data"],
                        "final": True,
                        "verdict": FORMAT,
                    }
                )
                for member in members:
                    self.verdicts[member.name] = FORMAT
                continue
            scannable.append(members)
        return scannable

    def run_gates(
        self,
        groups: list[_Group],
        gate: Corpus,
        accepted: tuple[AcceptedRule, ...],
        localities: dict[str, dict[str, Any]],
    ) -> list[Submission]:
        """Gate the groups best-first; return the newly accepted representatives."""
        covered = union_lines(
            (
                native_lines(self.validation),
                *(
                    rule_lines(self.validation, rule.rule_file)
                    for rule in accepted
                ),
            )
        )
        newly_accepted = []
        for order, group in enumerate(
            sorted(groups, key=lambda g: g.order_key)
        ):
            measures = measure(
                validation=self.validation,
                gate=gate,
                rule_file=group.representative.rule_file,
                lines=group.lines,
                covered=covered,
                trend=group.trend,
                settings=self.settings,
                locality=localities.get(str(group.representative.digest)),
            )
            outcome = verdict(measures)
            failed = failed_gates(measures)
            if outcome == ACCEPTED:
                covered = union_lines((covered, group.lines))
                newly_accepted.append(group.representative)
            for member in group.members:
                self.verdicts[member.name] = outcome
                if self.settings.all_failed_gates and failed:
                    self.failed[member.name] = failed
                if own := localities.get(str(member.digest)):
                    self.locality[member.name] = {
                        "survival": own["survival"],
                        "extra": own["extra_share"],
                    }
            self.records.append(
                {
                    **self.common,
                    "kind": "evaluation",
                    "digest": group.representative.digest,
                    "digests": group.digests,
                    "candidates": group.names,
                    "rule_id": group.representative.rule_id,
                    "order": order,
                    "gates": measures,
                    "verdict": outcome,
                    **(
                        {"failed_gates": failed}
                        if self.settings.all_failed_gates
                        else {}
                    ),
                }
            )
        return newly_accepted

    def finish(self, accepted_total: int) -> dict[str, Any]:
        """Append the ledger records and write the verdict file."""
        evaluated = {
            digest
            for record in self.records
            if record["kind"] == "evaluation"
            for digest in record["digests"]
        }
        total = self.state.ledger.evaluated_total() + len(evaluated)
        ordered = {name: self.verdicts[name] for name in sorted(self.verdicts)}
        # The locality shares go to the round's verdict file, which only
        # the experimenter reads; the verdicts returned below carry none.
        shares = (
            {"locality": {n: self.locality[n] for n in sorted(self.locality)}}
            if self.settings.locality is not None
            else {}
        )
        listed = (
            {"failed_gates": {n: self.failed[n] for n in sorted(self.failed)}}
            if self.settings.all_failed_gates
            else {}
        )
        self.records.append(
            {
                **self.common,
                "kind": "round",
                "verdicts": ordered,
                **shares,
                **listed,
                "answered_from_ledger": self.answered,
                "evaluated_total": total,
                "accepted_total": accepted_total,
            }
        )
        # The commit point: before it the round left nothing, after it
        # `recover` publishes the staged rules and writes the verdict file.
        self.state.ledger.append(self.records)
        self.state.recover()
        verdict_file = self.state.verdict_file(self.number)
        # What proposers are told: the first failed gate, or every failed
        # gate in gate order when the settings say so; never a number.
        told = {
            name: ", ".join(self.failed[name]) if name in self.failed else value
            for name, value in ordered.items()
        }
        return {
            "round": self.number,
            "verdicts": told,
            "verdict_file": str(verdict_file),
            "answered_from_ledger": self.answered,
            "evaluated_this_round": len(evaluated),
            "evaluated_total": total,
            "accepted": sorted(
                rule.rule_id for rule in self.state.accepted_rules()
            ),
        }


def _taken_ids(
    fresh: dict[str | None, list[Submission]],
    native_ids: tuple[str, ...],
    accepted: tuple[AcceptedRule, ...],
) -> frozenset[str]:
    """Ids a new content may not use: natives, accepted, and shared new ids."""
    contents_by_id: defaultdict[str, set[str | None]] = defaultdict(set)
    for digest, members in fresh.items():
        if members[0].rule_id is not None:
            contents_by_id[members[0].rule_id.lower()].add(digest)
    shared = {
        rule_id for rule_id, ids in contents_by_id.items() if len(ids) > 1
    }
    return frozenset(
        {*native_ids, *(rule.rule_id for rule in accepted), *shared}
    )


type _MergeKey = tuple[frozenset[tuple[str, int]], bool | None] | str


def _localities(
    well_formed: list[list[Submission]],
    validation: Corpus,
    settings: Settings,
) -> dict[str, dict[str, Any]]:
    """The locality gate of every rule content, by digest (none at `file`).

    Locality depends on how a rule behaves on fragments, not on the lines it
    flags, so each content is measured, before any merging.
    """
    if settings.locality is None:
        return {}
    return {
        str(members[0].digest): measure_locality(
            validation, members[0].rule_file, settings.locality
        )
        for members in well_formed
    }


def _merge(
    well_formed: list[list[Submission]],
    validation: Corpus,
    settings: Settings,
    localities: dict[str, dict[str, Any]],
) -> list[_Group]:
    """Group rule contents by identical validation lines and locality outcome.

    Contents that flag no validation line are never merged: nothing ties
    them together, and their clean hits differ. Contents whose locality
    outcome differs are not merged either, so each gets its own.
    """
    by_lines: defaultdict[_MergeKey, list[Submission]] = defaultdict(list)
    lines_of: dict[_MergeKey, dict[str, frozenset[int]]] = {}
    for members in well_formed:
        lines = rule_lines(validation, members[0].rule_file)
        flagged = frozenset(
            (cid, line) for cid, found in lines.items() for line in found
        )
        own = localities.get(str(members[0].digest))
        key: _MergeKey = (
            (flagged, None if own is None else bool(own["pass"]))
            if flagged
            else str(members[0].digest)
        )
        by_lines[key].extend(members)
        lines_of[key] = lines
    groups = []
    for key, members in by_lines.items():
        representative = min(
            members, key=lambda m: (len(m.text or ""), str(m.digest))
        )
        groups.append(
            _Group(
                members=tuple(sorted(members, key=lambda m: m.name)),
                representative=representative,
                lines=lines_of[key],
                trend=own_trend(
                    validation, (representative.rule_file,), settings
                ),
            )
        )
    return groups
