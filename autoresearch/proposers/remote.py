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
- `PACK`: put what a run left that the host takes into one tar in the
  working directory: the first numbered outbox folders, `notes.md` and
  `work/`, each only if it holds folders and regular files with one link
  and stays within `layout.LIMITS`; it prints what it took and why it left
  the rest. Links are never followed.
- `REMOVE`: delete the packed file once the host has it.
- `STOP`: kill every process in the sandbox except its supervisor (PID 1),
  its main shell (the oldest child of PID 1) and the program's own
  ancestors, until none is left; exit 1 if some survive. A timed-out run's
  command and anything it detached (`setsid`, `nohup`, double forks) keep
  running otherwise: `exec --timeout` returns but kills nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tarfile
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from pathlib import PurePosixPath

from autoresearch.proposers import layout as sandbox
from autoresearch.proposers.layout import Limits

CANDIDATE_NAME = re.compile(r"[1-9][0-9]*")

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

PACK = """
import json, os, re, stat, sys, tarfile
root, out, take = sys.argv[1], sys.argv[2], int(sys.argv[3])
limits = json.loads(sys.argv[4])
report = {"candidates": {}, "notes": "missing", "work": "missing"}
def walk(top):
    files, problem = [], None
    for here, folders, names in os.walk(top):
        for name in sorted(folders + names):
            path = os.path.join(here, name)
            info = os.lstat(path)
            relative = os.path.relpath(path, top)
            if stat.S_ISDIR(info.st_mode):
                if not os.access(path, os.R_OK | os.X_OK):
                    problem = problem or "unreadable folder " + relative
                continue
            if not stat.S_ISREG(info.st_mode):
                problem = problem or "not a folder or regular file: " + relative
            elif info.st_nlink != 1:
                problem = problem or "a hard link: " + relative
            else:
                files.append((relative, path, info.st_size))
    return files, problem
def over(files, count, each, total):
    if len(files) > count:
        return f"more than {count} files"
    if any(size > each for _, _, size in files):
        return f"a file over {each} bytes"
    if sum(size for _, _, size in files) > total:
        return f"over {total} bytes in all"
    return None
def add(tar, name, path, size):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size:
        raise RuntimeError("changed while packing: " + name)
    info = tarfile.TarInfo(name)
    info.size, info.mode = size, 0o644
    import io
    tar.addfile(info, io.BytesIO(data))
def folder(tar, name):
    info = tarfile.TarInfo(name)
    info.type, info.mode = tarfile.DIRTYPE, 0o755
    tar.addfile(info)
target = os.path.join(root, out)
if os.path.lexists(target):
    os.unlink(target)
fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, "wb") as stream, tarfile.open(fileobj=stream, mode="w") as tar:
    outbox = os.path.join(root, "outbox")
    if os.path.lexists(outbox) and stat.S_ISDIR(os.lstat(outbox).st_mode):
        numbered = sorted(
            int(name) for name in os.listdir(outbox)
            if re.fullmatch("[1-9][0-9]*", name)
            and stat.S_ISDIR(os.lstat(os.path.join(outbox, name)).st_mode)
        )
        for number in numbered[:take]:
            top = os.path.join(outbox, str(number))
            files, problem = walk(top)
            problem = problem or over(
                files, limits["candidate_files"],
                limits["candidate_file_bytes"], limits["candidate_bytes"],
            )
            rule = [size for name, _, size in files if name == "rule.yml"]
            if not problem and rule and rule[0] > limits["rule_bytes"]:
                problem = "rule.yml over %d bytes" % limits["rule_bytes"]
            report["candidates"][str(number)] = problem or "ok"
            if not problem:
                folder(tar, f"outbox/{number}")
                for name, path, size in files:
                    add(tar, f"outbox/{number}/{name}", path, size)
    notes = os.path.join(root, "notes.md")
    if os.path.lexists(notes):
        info = os.lstat(notes)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            report["notes"] = "not a regular file"
        elif info.st_size > limits["notes_bytes"]:
            report["notes"] = "over %d bytes" % limits["notes_bytes"]
        else:
            add(tar, "notes.md", notes, info.st_size)
            report["notes"] = "ok"
    work = os.path.join(root, "work")
    if os.path.lexists(work):
        if not stat.S_ISDIR(os.lstat(work).st_mode):
            report["work"] = "not a folder"
        else:
            files, problem = walk(work)
            problem = problem or over(
                files, limits["work_files"],
                limits["work_file_bytes"], limits["work_bytes"],
            )
            report["work"] = problem or "ok"
            if not problem:
                folder(tar, "work")
                for here, folders, _ in os.walk(work):
                    for name in folders:
                        relative = os.path.relpath(os.path.join(here, name), work)
                        folder(tar, "work/" + relative)
                for name, path, size in files:
                    add(tar, "work/" + name, path, size)
print(json.dumps(report))
"""

REMOVE = """
import os, sys
os.unlink(os.path.join(sys.argv[1], sys.argv[2]))
"""

PROGRAMS = {
    "remove": REMOVE,
    "wipe": WIPE,
    "place": PLACE,
    "list": LIST,
    "stop": STOP,
    "pack": PACK,
}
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


class UnsafeDownloadError(RuntimeError):
    """The packed download holds something the host never writes."""


def extract(packed: Path, target: Path, limits: Limits, take: int) -> None:
    """Write the packed download's members below `target`, after checking each.

    Only folders and regular files with plain relative names below
    `outbox/<n>/` (at most `take` of them), `notes.md` and `work/` are
    accepted, within the same limits `PACK` applies; anything else refuses
    the whole download before a byte is written.
    """
    budget = (
        take * limits.candidate_bytes
        + limits.notes_bytes
        + limits.work_bytes
        + (take * limits.candidate_files + limits.work_files + 8) * 2048
    )
    if packed.stat().st_size > budget:
        raise UnsafeDownloadError(f"{packed} is larger than any allowed run")
    with tarfile.open(packed, mode="r:") as archive:
        members = archive.getmembers()
        _check_members(members, limits, take)
        for member in members:
            path = target.joinpath(*PurePosixPath(member.name).parts)
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            source = archive.extractfile(member)
            if source is None:
                raise UnsafeDownloadError(f"unreadable member {member.name}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(source.read(member.size + 1)[: member.size])


def _check_members(  # noqa: C901, PLR0912 - one flat list of checks
    members: list[tarfile.TarInfo], limits: Limits, take: int
) -> None:
    candidates: dict[str, list[int]] = {}
    work: list[int] = []
    seen: set[str] = set()
    for member in members:
        name = PurePosixPath(member.name)
        parts = name.parts
        if (
            not parts
            or name.is_absolute()
            or any(part in {"", ".", ".."} for part in parts)
            or "\\" in member.name
            or member.name in seen
        ):
            raise UnsafeDownloadError(f"unsafe member name {member.name!r}")
        seen.add(member.name)
        if not (member.isfile() or member.isdir()):
            raise UnsafeDownloadError(f"{member.name} is not a file or folder")
        size = member.size if member.isfile() else 0
        if parts[0] == sandbox.OUTBOX and len(parts) >= 2:  # noqa: PLR2004 - outbox/<n>
            if not CANDIDATE_NAME.fullmatch(parts[1]):
                raise UnsafeDownloadError(f"unexpected member {member.name}")
            sizes = candidates.setdefault(parts[1], [])
            if member.isfile():
                sizes.append(size)
                each = (
                    limits.rule_bytes
                    if parts[2:] == ("rule.yml",)
                    else limits.candidate_file_bytes
                )
                if size > each:
                    raise UnsafeDownloadError(f"{member.name} is too large")
        elif parts == (sandbox.NOTES,) and member.isfile():
            if size > limits.notes_bytes:
                raise UnsafeDownloadError("notes.md is too large")
        elif parts[0] == sandbox.WORK:
            if member.isfile():
                work.append(size)
                if size > limits.work_file_bytes:
                    raise UnsafeDownloadError(f"{member.name} is too large")
        else:
            raise UnsafeDownloadError(f"unexpected member {member.name}")
    if len(candidates) > take or any(
        len(sizes) > limits.candidate_files
        or sum(sizes) > limits.candidate_bytes
        for sizes in candidates.values()
    ):
        raise UnsafeDownloadError("the outbox exceeds the candidate limits")
    if len(work) > limits.work_files or sum(work) > limits.work_bytes:
        raise UnsafeDownloadError("work/ exceeds its limits")


def limits_json(limits: Limits) -> str:
    """The limits as `PACK` reads them."""
    return json.dumps(asdict(limits))
