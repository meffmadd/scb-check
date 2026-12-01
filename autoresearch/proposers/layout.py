"""The sandbox layout: a contract with the proposer brief (`brief.md`).

Paths are relative to the sandbox working directory, `WORKDIR`:

| Path | Contents | Writable |
|---|---|---|
| `train/mvvault/<model>/checkpoint_<n>/` | training snapshots, vendored directories excluded | no |
| `clean/nox/` | the visible clean project | no |
| `native_rules/` | the bundled ast-grep rules | no |
| `docs/ast-grep/` | ast-grep rule documentation | no |
| `accepted/` | accepted auto rules, as candidate folders | no |
| `verdicts.jsonl` | every submitted rule with its verdict | no |
| `notes.md` | this proposer's private notes | yes |
| `work/` | scratch space, kept across increments | yes |
| `outbox/1` ... `outbox/5` | this increment's candidates | yes |

A sync first deletes everything in the working directory and in /tmp,
then uploads and places the staged folder, so afterwards both hold exactly
what the host uploaded (plus the empty outbox), whatever a proposer left
behind. Notes and scratch space come from the saved state, so a recreated
sandbox starts where the last completed increment left it. Then preflight
builds its stores in `PREFLIGHT_CACHE` (see `increment.sync_sandbox`).
"""

from __future__ import annotations

from dataclasses import dataclass

WORKDIR = "/sandbox"
TRAIN = "train"
CLEAN = "clean"
NATIVE_RULES = "native_rules"
DOCS = "docs"
ACCEPTED = "accepted"
VERDICTS = "verdicts.jsonl"
NOTES = "notes.md"
WORK = "work"
OUTBOX = "outbox"
READ_ONLY = (TRAIN, CLEAN, NATIVE_RULES, DOCS, ACCEPTED, VERDICTS)
SYNCED = (*READ_ONLY, NOTES, WORK)
# The staged upload lands here (inside WORKDIR) and is moved into place.
INCOMING = ".sync"
# Commands the brief names; the image provides them on the search path.
COMMANDS = ("ast-grep", "preflight")
# Where the preflight tool keeps its stores of the visible data.
PREFLIGHT_CACHE = "/tmp/autoresearch-preflight"  # noqa: S108 - the sandbox's own /tmp
# The single file the host downloads after a run (see `remote.PACK`).
PACKED = ".autoresearch-out.tar"

_KIB = 1024
_MIB = 1024 * _KIB


@dataclass(frozen=True, slots=True)
class Limits:
    """What a proposer can make the host store or load, per run.

    A candidate folder over a limit, or holding anything but folders and
    regular files with one link each, is not evaluated: it gets the verdict
    `format` from the increment, and its rule text is not recorded. Notes or
    scratch space over a limit, or holding such entries, are not taken: the
    saved ones stay. A transcript is stored up to its limit; what follows is
    dropped and a final line says how much.
    """

    rule_bytes: int = 4 * _KIB
    candidate_files: int = 64
    candidate_file_bytes: int = 64 * _KIB
    candidate_bytes: int = 256 * _KIB
    notes_bytes: int = 256 * _KIB
    work_files: int = 2000
    work_file_bytes: int = 8 * _MIB
    work_bytes: int = 32 * _MIB
    transcript_bytes: int = 64 * _MIB
    output_line_bytes: int = 1 * _MIB
    error_bytes: int = 1 * _MIB


LIMITS = Limits()
