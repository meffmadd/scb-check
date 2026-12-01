"""The candidate format, and the `format` gate that checks it before any scoring.

A candidate is a folder:

    <name>/
      rule.yaml        one ast-grep rule for Python, id starting `auto-`,
                       with a message; at most `max_rule_lines` lines
      positive/*.py    at least `min_positive` files, each matched
      negative/*.py    at least `min_negative` files, none matched

Fixtures are scanned with the scorer's own ast-grep call. A candidate's
identity is its rule content: the SHA-256 of `rule.yaml`'s bytes.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from autoresearch.scorer.astgrep import AstGrepUnavailableError
from autoresearch.scorer.astgrep import scan
from autoresearch.scorer.candidates import rule_documents

RULE_FILE = "rule.yaml"
POSITIVE = "positive"
NEGATIVE = "negative"
AUTO_PREFIX = "auto-"
# Lowercase letters and digits in hyphen-separated words after the prefix:
# an id names a folder in the state, so it may never act as a path.
RULE_ID_PATTERN = re.compile(r"auto-[a-z0-9]+(?:-[a-z0-9]+)*")
_SEVERITIES = frozenset({"hint", "info", "warning"})
_LANGUAGES = frozenset({"python", "py"})


@dataclass(frozen=True, slots=True)
class Submission:
    """One candidate folder as submitted."""

    name: str
    folder: Path
    text: str | None
    digest: str | None
    rule_id: str | None

    @property
    def rule_file(self) -> Path:
        """The candidate's rule file."""
        return self.folder / RULE_FILE


def read_submission(folder: Path) -> Submission:
    """Read a candidate folder; a missing, unreadable or linked rule leaves text `None`.

    Nothing is read through a symbolic link: `format` rejects any link.
    """
    folder = folder.absolute()
    path = folder / RULE_FILE
    if folder.is_symlink() or path.is_symlink():
        return Submission(folder.name, folder, None, None, None)
    try:
        data = path.read_bytes()
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return Submission(folder.name, folder, None, None, None)
    rule_id = None
    try:
        documents = rule_documents(text)
    except ValueError:
        documents = ()
    if len(documents) == 1 and isinstance(documents[0].get("id"), str):
        rule_id = documents[0]["id"]
    return Submission(
        folder.name,
        folder,
        text,
        hashlib.sha256(data).hexdigest(),
        rule_id,
    )


def is_safe_rule_id(rule_id: str) -> bool:
    """Whether `rule_id` matches `RULE_ID_PATTERN` (and so is a safe folder name)."""
    return RULE_ID_PATTERN.fullmatch(rule_id) is not None


@dataclass(frozen=True, slots=True)
class FormatCheck:
    """The `format` gate's result for one candidate folder.

    `rule_problems` lie in the rule file alone, so they hold for its content
    wherever it is submitted: a rejection for them is final. The other
    problems lie in the folder's fixtures or in the id's collision with
    another rule, and a resubmission may fix them.
    """

    rule_problems: tuple[str, ...]
    other_problems: tuple[str, ...]

    @property
    def problems(self) -> tuple[str, ...]:
        """Every problem; empty when the candidate passes."""
        return (*self.rule_problems, *self.other_problems)

    @property
    def final(self) -> bool:
        """Whether the rejection holds for the rule content for good."""
        return bool(self.rule_problems)


def format_problems(
    submission: Submission,
    *,
    max_rule_lines: int,
    min_positive: int,
    min_negative: int,
    taken_ids: Collection[str] = (),
) -> tuple[str, ...]:
    """Everything wrong with a candidate's format; empty when it passes."""
    return check_format(
        submission,
        max_rule_lines=max_rule_lines,
        min_positive=min_positive,
        min_negative=min_negative,
        taken_ids=taken_ids,
    ).problems


def check_format(
    submission: Submission,
    *,
    max_rule_lines: int,
    min_positive: int,
    min_negative: int,
    taken_ids: Collection[str] = (),
) -> FormatCheck:
    """The `format` gate for one candidate folder.

    `taken_ids` are rule ids the candidate may not use: native rules,
    accepted auto rules, and ids that other new contents of the round share.
    Ids are compared without regard to case. The fixtures are scanned only
    when everything else passes.
    """
    if links := _symlinks(submission.folder):
        return FormatCheck(
            (), (f"symbolic links are not allowed: {', '.join(links)}",)
        )
    if submission.text is None:
        # No content to be final about.
        return FormatCheck((), (f"missing or unreadable {RULE_FILE}",))
    rule = _rule_problems(submission.text, max_rule_lines)
    if rule:
        return FormatCheck(rule, ())
    rule_id = str(submission.rule_id)
    other = []
    if rule_id.lower() in {taken.lower() for taken in taken_ids}:
        other.append(f"rule id {rule_id!r} is already used")
    positives = _fixtures(submission.folder / POSITIVE)
    negatives = _fixtures(submission.folder / NEGATIVE)
    if len(positives) < min_positive:
        other.append(f"needs at least {min_positive} positive .py files")
    if len(negatives) < min_negative:
        other.append(f"needs at least {min_negative} negative .py files")
    if other:
        return FormatCheck((), tuple(other))
    try:
        return FormatCheck(
            (), _fixture_problems(submission.text, positives, negatives)
        )
    except AstGrepUnavailableError:
        return FormatCheck(("ast-grep rejected the rule",), ())


def _rule_problems(text: str, max_rule_lines: int) -> tuple[str, ...]:
    """Problems of the rule file itself."""
    problems = []
    if len(text.splitlines()) > max_rule_lines:
        problems.append(f"{RULE_FILE} is longer than {max_rule_lines} lines")
    try:
        documents = rule_documents(text)
    except ValueError as exc:
        return (*problems, f"{RULE_FILE}: {exc}")
    if len(documents) != 1:
        return (*problems, f"{RULE_FILE} must hold exactly one rule")
    rule = documents[0]
    rule_id = rule.get("id")
    if not isinstance(rule_id, str) or not rule_id.startswith(AUTO_PREFIX):
        problems.append(f"rule id must start with {AUTO_PREFIX!r}")
    elif not is_safe_rule_id(rule_id):
        problems.append(
            f"rule id must be {AUTO_PREFIX!r} followed by lowercase letters "
            "and digits in hyphen-separated words"
        )
    if str(rule.get("language", "")).lower() not in _LANGUAGES:
        problems.append("language must be python")
    message = rule.get("message")
    if not isinstance(message, str) or not message.strip():
        problems.append(
            "message must say why the pattern hurts and what to write"
        )
    if "rule" not in rule:
        problems.append("missing 'rule'")
    if "severity" in rule and rule["severity"] not in _SEVERITIES:
        problems.append(f"severity must be one of {sorted(_SEVERITIES)!r}")
    return tuple(problems)


def _symlinks(folder: Path) -> list[str]:
    """Symbolic links at or below `folder`, relative to its parent."""
    if folder.is_symlink():
        return [folder.name]
    return sorted(
        path.relative_to(folder.parent).as_posix()
        for path in folder.rglob("*")
        if path.is_symlink()
    )


def _fixtures(directory: Path) -> tuple[Path, ...]:
    if not directory.is_dir():
        return ()
    return tuple(
        sorted(
            path.resolve() for path in directory.glob("*.py") if path.is_file()
        )
    )


def _fixture_problems(
    text: str, positives: tuple[Path, ...], negatives: tuple[Path, ...]
) -> tuple[str, ...]:
    with TemporaryDirectory(prefix="autoresearch-fixtures-") as work:
        hits = scan(text, (*positives, *negatives), Path(work))
    matched = {hit.file.resolve() for hit in hits}
    problems = [
        f"positive fixture {path.name} has no match"
        for path in positives
        if path not in matched
    ]
    problems.extend(
        f"negative fixture {path.name} has a match"
        for path in negatives
        if path in matched
    )
    return tuple(problems)
