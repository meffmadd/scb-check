"""Programs the host runs inside a sandbox, and what it checks on their output.

Each program is a short Python text run as `python3 -I -c PROGRAM ARGS`:
the interpreter and its standard library are read-only in the sandbox, `-I`
keeps the working directory, the home directory and `PYTHON*` variables
off the import path, and the text comes from the host. So nothing a
proposer wrote is imported or executed. Paths are passed as arguments.

- `WIPE`: delete everything below the given roots, whatever permissions a
  proposer left (folders are made writable first; links are removed, never
  followed).
- `PLACE`: move the uploaded folder's entries into the working directory,
  create the empty outbox and make the read-only paths read-only.
- `LIST`: print every entry below the given roots with its type and, for
  files, its SHA-256; the host compares it with what it uploaded.
- `STOP`: kill every process in the sandbox except its supervisor (PID 1),
  its main shell (the oldest child of PID 1) and the program's own
  ancestors, until none is left; exit 1 if some survive. A timed-out run's
  command and anything it detached (`setsid`, `nohup`, double forks) keep
  running otherwise: `exec --timeout` returns but kills nothing.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path

from autoresearch.proposers import layout as sandbox

WIPE = """
import os, stat, sys
def remove(path):
    info = os.lstat(path)
    if stat.S_ISDIR(info.st_mode):
        os.chmod(path, 0o700)
        for entry in os.scandir(path):
            remove(entry.path)
        os.rmdir(path)
    else:
        os.unlink(path)
for root in sys.argv[1:]:
    for entry in os.scandir(root):
        remove(entry.path)
"""

PLACE = """
import os, sys
root, incoming, outbox = sys.argv[1], sys.argv[2], sys.argv[3]
read_only = sys.argv[4].split(",")
source = os.path.join(root, incoming)
for name in sorted(os.listdir(source)):
    os.rename(os.path.join(source, name), os.path.join(root, name))
os.rmdir(source)
os.mkdir(os.path.join(root, outbox))
for name in read_only:
    top = os.path.join(root, name)
    for here, folders, files in os.walk(top, topdown=False):
        for file in files:
            os.chmod(os.path.join(here, file), 0o444)
        os.chmod(here, 0o555)
    if os.path.isfile(top):
        os.chmod(top, 0o444)
"""

LIST = """
import hashlib, os, stat, sys
for index, root in enumerate(sys.argv[1:]):
    for here, folders, files in os.walk(root):
        for name in sorted(folders + files):
            path = os.path.join(here, name)
            info = os.lstat(path)
            relative = os.path.relpath(path, root)
            if stat.S_ISDIR(info.st_mode):
                kind, digest = "d", "-"
            elif stat.S_ISREG(info.st_mode):
                with open(path, "rb") as stream:
                    kind, digest = "f", hashlib.sha256(stream.read()).hexdigest()
            else:
                kind, digest = "o", "-"
            print(index, kind, digest, relative, sep="\\t")
"""

STOP = """
import os, signal, sys, time
# Kills nearly everything it can signal: refuse to run outside a sandbox.
if os.environ.get("OPENSHELL_SANDBOX") != "1":
    sys.exit("stop runs only inside an OpenShell sandbox")
def parent_and_start(pid):
    with open(f"/proc/{pid}/stat") as stream:
        fields = stream.read().rsplit(")", 1)[1].split()
    return int(fields[1]), int(fields[19])
def spared():
    keep, pid = {1}, os.getpid()
    while pid > 1:
        keep.add(pid)
        pid = parent_and_start(pid)[0]
    children = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                parent, start = parent_and_start(int(name))
            except OSError:
                continue
            if parent == 1:
                children.append((start, int(name)))
    if children:
        keep.add(min(children)[1])
    return keep
def others():
    keep = spared()
    return [int(n) for n in os.listdir("/proc") if n.isdigit() and int(n) not in keep]
for _ in range(100):
    victims = others()
    if not victims:
        break
    for pid in victims:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    time.sleep(0.05)
left = others()
print("left", len(left))
sys.exit(1 if left else 0)
"""

PROGRAMS = {"wipe": WIPE, "place": PLACE, "list": LIST, "stop": STOP}
TMP = "/tmp"  # noqa: S108 - the sandbox's /tmp


def program(name: str, *args: str) -> tuple[str, ...]:
    """The argv that runs one program in a sandbox."""
    return ("python3", "-I", "-c", PROGRAMS[name], *args)


def program_name(argv: Sequence[str]) -> str | None:
    """Which program `argv` runs, if any (for fakes and logs)."""
    if len(argv) >= 4 and tuple(argv[:3]) == ("python3", "-I", "-c"):  # noqa: PLR2004 - python3 -I -c CODE
        return next(
            (name for name, text in PROGRAMS.items() if text == argv[3]), None
        )
    return None


type Listing = Mapping[tuple[int, str], tuple[str, str]]
"""(root index, relative path) -> (kind, SHA-256 or "-")."""


def parse_listing(output: str) -> dict[tuple[int, str], tuple[str, str]]:
    """Parse `LIST` output."""
    entries = {}
    for line in output.splitlines():
        if line.strip():
            index, kind, digest, relative = line.split("\t", 3)
            entries[int(index), relative] = (kind, digest)
    return entries


def expected_listing(staged: Path) -> dict[tuple[int, str], tuple[str, str]]:
    """What `LIST /sandbox /tmp` shows right after placing `staged`."""
    entries: dict[tuple[int, str], tuple[str, str]] = {
        (0, sandbox.OUTBOX): ("d", "-")
    }
    for here, folders, files in os.walk(staged):
        for name in [*folders, *files]:
            path = Path(here) / name
            relative = path.relative_to(staged).as_posix()
            if path.is_dir():
                entries[0, relative] = ("d", "-")
            else:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                entries[0, relative] = ("f", digest)
    return entries


def listing_differences(
    expected: Listing, actual: Listing, limit: int = 5
) -> list[str]:
    """Entries that differ, as `root:path` strings (at most `limit`)."""
    roots = (sandbox.WORKDIR, TMP)
    differ = sorted(
        key
        for key in {*expected, *actual}
        if expected.get(key) != actual.get(key)
    )
    return [f"{roots[index]}/{path}" for index, path in differ[:limit]]
