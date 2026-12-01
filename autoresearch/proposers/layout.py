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

Read-only paths are replaced at every sync. Notes and scratch space are
restored from the saved state at every sync, so a recreated sandbox starts
where the last completed increment left it. The outbox is emptied.
"""

from __future__ import annotations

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

SYNC_SCRIPT = f"""set -eu
chmod -R u+w {" ".join(READ_ONLY)} 2>/dev/null || true
rm -rf {" ".join(SYNCED)} {OUTBOX} {PREFLIGHT_CACHE}
for item in {" ".join(SYNCED)}; do mv "{INCOMING}/$item" "$item"; done
rm -rf {INCOMING}
mkdir {OUTBOX}
chmod -R a-w {" ".join(READ_ONLY)}
"""
