"""A scripted check of a real sandbox, without Claude and without a token.

`check_sandbox` creates a throwaway sandbox from the proposer image under
the network policy, syncs the real visible data into it (through the upload
guard) and checks:

- `tools`: the commands the brief names, Claude Code at the pinned version,
  python;
- `layout`: every path of the brief's list, the training checkpoints and an
  empty outbox;
- `held_out_absent`: no regular file the sandbox user can read, anywhere on
  the filesystem (every top-level entry of the image, `/proc`, `/sys` and
  `/dev` aside), has the content of a held-out store, and no host path
  exists;
- `read_only_restored`: read-only paths are not writable; a tampered
  training file and verdict history are restored by the next sync, and
  planted leftovers (a pre-made `.sync`, `CLAUDE.md`, `.claude/`, read-only
  and unreadable folders, a file in /tmp) are gone after it (the sync
  itself verifies that `/sandbox` and `/tmp` hold exactly the upload);
- `ast_grep`: `/usr/bin/sg` is the Linux group utility, `ast-grep` runs,
  and scb-check's own boundary finds a match through its fallback;
- `preflight`: a hand-written candidate passes `format` and gets a report
  without τ, while modules planted in the working directory and the user
  site that would shadow the tool's own are not imported; prepared with the
  settings of each locality preset (`config.function.toml`,
  `config.line.toml`), the report shows the `locality` counts of that level;
- `network`: no program but Claude Code reaches any host (example.com,
  pypi.org, and api.anthropic.com from python are all blocked);
- `token_route`: a fake value sent on standard input arrives in the
  command intact, and appears in no sandbox log;
- `processes_stopped`: a command that times out, and processes it detached
  with `setsid` and a double fork, are still alive after `exec --timeout`
  returns (recorded), and `stop` ends all of them while the sandbox stays
  ready; the program refuses to run outside a sandbox;
- `landlock`: the filesystem policy is enforced: a world-readable file
  outside the policy's paths (`/var/lib/dpkg/status`) cannot be read, and
  `/` cannot be listed;
- `download_safe`: with a good candidate next to candidates holding a link
  to /etc/passwd, a hard link, an oversized file and an unreadable folder,
  notes that are a link and scratch space with a link up the tree, the
  increment's download takes the good candidate only, marks the others,
  keeps neither notes nor scratch space, and writes no link and nothing
  from outside the working directory.

Claude itself is never started, apart from `claude --version`.
"""

from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from autoresearch.proposers import layout as sandbox
from autoresearch.proposers.increment import PREPARE
from autoresearch.proposers.increment import fetch
from autoresearch.proposers.increment import prepare_command
from autoresearch.proposers.increment import sync_sandbox
from autoresearch.proposers.remote import STOP
from autoresearch.proposers.remote import program
from autoresearch.proposers.sandbox import OpenShell
from autoresearch.proposers.sandbox import host_environment
from autoresearch.proposers.settings import ProposerSettings
from autoresearch.proposers.uploads import ProposerFiles
from autoresearch.proposers.uploads import Sources
from autoresearch.proposers.uploads import guard
from autoresearch.proposers.uploads import stage

FAKE_TOKEN = "fake-oauth-token-for-the-route-check-0123456789"  # noqa: S105 - deliberately fake
_BRIEF_PATHS = (
    "train/mvvault/",
    "clean/nox/",
    "native_rules/",
    "docs/ast-grep/",
    "accepted/",
    "verdicts.jsonl",
    "notes.md",
    "work/",
)
_CANDIDATE = r"""set -eu
mkdir -p outbox/1/positive outbox/1/negative
cat > outbox/1/rule.yml <<'RULE'
id: auto-check-print
language: python
severity: warning
message: Printing hides output from callers; return or log the value instead.
rule:
  pattern: print($$$ARGS)
RULE
printf 'print(1)\n' > outbox/1/positive/a.py
printf 'def f():\n    print("x")\n' > outbox/1/positive/b.py
printf 'x = 1\n' > outbox/1/negative/a.py
printf 'log(1)\n' > outbox/1/negative/b.py
"""
# Leftovers a proposer could plant for the next sync to trip over or keep.
_PLANT = r"""set -eu
mkdir -p .sync/train/mvvault .claude work/stuck/deep outbox/7/locked .local/bin
echo 'x = 1' > .sync/train/mvvault/evil.py
echo 'remember' > CLAUDE.md
echo '{"hooks": {}}' > .claude/settings.json
echo x > work/stuck/deep/f && chmod a-w work/stuck/deep work/stuck
echo x > outbox/7/locked/f && chmod 000 outbox/7/locked
echo x > /tmp/planted
"""
# Modules that would shadow the tools' own if the working directory, the
# home directory or the user site were on the import path.
_SHADOW = r"""set -eu
for root in . .local/lib/python3.12/site-packages; do
  mkdir -p "$root/autoresearch/proposers" "$root/scb_check"
  echo 'print("SHADOWED")' > "$root/autoresearch/__init__.py"
  echo 'print("SHADOWED")' > "$root/autoresearch/proposers/__init__.py"
  echo 'print("SHADOWED")' > "$root/autoresearch/proposers/preflight.py"
  echo 'print("SHADOWED")' > "$root/scb_check/__init__.py"
done
echo 'print("SHADOWED")' > sitecustomize.py
"""
_SCB_CHECK_SCAN = """
import tempfile
from pathlib import Path
from scb_check.analysis.astgrep import run_sg
work = Path(tempfile.mkdtemp())
(work / "r.yml").write_text(
    "id: t\\nlanguage: python\\nseverity: warning\\nmessage: m\\n"
    "rule:\\n  pattern: print($A)\\n"
)
(work / "a.py").write_text("print(1)\\nx = 2\\n")
print("hits", len(run_sg((work / "a.py",), work / "r.yml")))
"""
_FHS_ROOTS = (
    "/bin",
    "/boot",
    "/etc",
    "/home",
    "/lib",
    "/lib64",
    "/media",
    "/mnt",
    "/opt",
    "/root",
    "/run",
    "/sandbox",
    "/sbin",
    "/srv",
    "/tmp",  # noqa: S108 - the sandbox's /tmp, read only
    "/usr",
    "/var",
    "/.openshell",
)
# Hashes every regular file below the given roots that can be opened,
# without following links; /proc, /sys and /dev are left out.
_HASH_ALL = """
import hashlib, os, stat, sys
skip = {"/proc", "/sys", "/dev"}
unreadable = 0
seen = set()
for root in sys.argv[1:]:
    real = os.path.realpath(root)
    if root in skip or real in skip or real in seen:
        continue
    seen.add(real)
    for here, dirs, files in os.walk(real):
        dirs[:] = [d for d in dirs if os.path.join(here, d) not in skip]
        for name in files:
            path = os.path.join(here, name)
            try:
                if not stat.S_ISREG(os.lstat(path).st_mode):
                    continue
                digest = hashlib.sha256()
                with open(path, "rb") as stream:
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        digest.update(chunk)
                print(digest.hexdigest(), path)
            except OSError:
                unreadable += 1
print("#unreadable", unreadable)
"""
_URLS = (
    "https://example.com",
    "https://pypi.org/simple/",
    "https://api.anthropic.com/v1/models",
)
_NETWORK = f"""
import urllib.error, urllib.request
for url in {_URLS!r}:
    try:
        urllib.request.urlopen(url, timeout=15)
        print(url, "reached")
    except urllib.error.HTTPError:
        print(url, "reached")
    except Exception as exc:
        print(url, "blocked", type(exc).__name__)
"""


def check_sandbox(  # noqa: PLR0913 - the inputs of a check
    backend: OpenShell,
    settings: ProposerSettings,
    sources: Sources,
    forbidden: frozenset[str],
    *,
    presets: Mapping[str, str] | None = None,
    keep: bool = False,
) -> dict[str, Any]:
    """Create, sync and check a throwaway sandbox; see the module doc.

    `presets` maps each locality level to its settings text.
    """
    name = settings.check_sandbox
    checks: dict[str, dict[str, Any]] = {}
    backend.create(name)
    try:
        with TemporaryDirectory(prefix="autoresearch-check-") as scratch:
            first = Path(scratch) / "first"
            staged = stage(first, sources, _no_state())
            guard([staged], forbidden)
            sync_sandbox(backend, name, staged)
            probe = _Probe(backend, name)
            checks["tools"] = _tools(probe, settings)
            checks["layout"] = _layout(probe, sources)
            checks["held_out_absent"] = _held_out(
                probe, forbidden, image_roots(backend.image)
            )
            checks["read_only_restored"] = _restored(
                probe, backend, name, sources, forbidden, Path(scratch)
            )
            checks["ast_grep"] = _ast_grep(probe)
            checks["preflight"] = _preflight(probe, presets or {})
            checks["network"] = _network(probe)
            checks["token_route"] = _token_route(probe, backend, name)
            checks["processes_stopped"] = _processes(probe, backend, name)
            checks["landlock"] = _landlock(probe)
            checks["download_safe"] = _download(
                probe, backend, name, settings, Path(scratch)
            )
    finally:
        if not keep:
            backend.delete(name)
    return {
        "ok": all(check["ok"] for check in checks.values()),
        "sandbox": name,
        "kept": keep,
        "checks": checks,
    }


def _no_state() -> ProposerFiles:
    return ProposerFiles(accepted=None, history=None, notes=None, work=None)


class _Probe:
    """Runs commands in the check sandbox and collects their output."""

    def __init__(self, backend: OpenShell, name: str) -> None:
        self.backend = backend
        self.name = name

    def __call__(
        self, argv: Sequence[str], stdin: bytes = b""
    ) -> tuple[int, str]:
        lines: list[str] = []
        status = self.backend.run(
            self.name, argv, stdin=stdin, timeout=600, on_line=lines.append
        )
        return status, "".join(lines)

    def shell(self, script: str, stdin: bytes = b"") -> tuple[int, str]:
        return self(("sh", "-c", script), stdin)


def _tools(probe: _Probe, settings: ProposerSettings) -> dict[str, Any]:
    commands = (*sandbox.COMMANDS, "claude", "python3")
    status, found = probe.shell(
        "for c in " + " ".join(commands) + "; do command -v $c || exit 1; done"
    )
    _, versions = probe.shell("claude --version; ast-grep --version")
    return {
        "ok": status == 0 and settings.claude_code_version in versions,
        "found": found.split(),
        "versions": versions.strip().splitlines(),
    }


def _layout(probe: _Probe, sources: Sources) -> dict[str, Any]:
    missing = [
        path
        for path in _BRIEF_PATHS
        if probe.shell(f"test -e '{path}'")[0] != 0
    ]
    _, checkpoints = probe.shell(
        "find train/mvvault -mindepth 2 -maxdepth 2 -type d | sort"
    )
    _, outbox = probe.shell("ls -A outbox")
    found = checkpoints.split()
    return {
        "ok": not missing
        and len(found) == len(sources.train)
        and outbox.strip() == "",
        "missing": missing,
        "checkpoints": found,
    }


def _held_out(
    probe: _Probe, forbidden: frozenset[str], roots: Sequence[str]
) -> dict[str, Any]:
    status, output = probe(("python3", "-I", "-c", _HASH_ALL, *roots))
    files = [
        line.split(" ", 1)
        for line in output.splitlines()
        if line and not line.startswith("#")
    ]
    unreadable = next(
        (
            int(line.split()[1])
            for line in output.splitlines()
            if line.startswith("#unreadable")
        ),
        None,
    )
    leaks = sorted(path for digest, path in files if digest in forbidden)
    host_paths, _ = probe.shell(
        "test ! -e /Users && test ! -e /home/matthiasmatt"
    )
    return {
        "ok": status == 0 and not leaks and host_paths == 0 and bool(files),
        "roots": list(roots),
        "files_checked": len(files),
        "unreadable": unreadable,
        "leaks": leaks[:50],
        "leak_count": len(leaks),
        "host_paths_absent": host_paths == 0,
    }


def image_roots(image: str) -> tuple[str, ...]:
    """Every top-level entry of the image, as absolute paths.

    The sandbox cannot list `/` (Landlock), so the entries come from Docker.
    """
    listing = subprocess.run(  # noqa: S603 - fixed executable, no shell
        ["docker", "run", "--rm", "--entrypoint", "ls", image, "-A", "/"],  # noqa: S607 - docker from PATH
        capture_output=True,
        text=True,
        check=True,
        env=host_environment(),
    ).stdout.split()
    return tuple(sorted({f"/{name}" for name in listing} | set(_FHS_ROOTS)))


def _restored(  # noqa: PLR0913 - the inputs of a second sync
    probe: _Probe,
    backend: OpenShell,
    name: str,
    sources: Sources,
    forbidden: frozenset[str],
    scratch: Path,
) -> dict[str, Any]:
    snapshot = sources.train[0]
    original = next(
        path for path in sorted(snapshot.source.rglob("*.py")) if path.is_file()
    )
    target = (
        f"{snapshot.target}/{original.relative_to(snapshot.source).as_posix()}"
    )
    writable, _ = probe.shell(f"test -w '{target}' || test -w verdicts.jsonl")
    tampered, _ = probe.shell(
        f"chmod -R u+w train verdicts.jsonl && echo tampered > '{target}' "
        "&& echo forged > verdicts.jsonl"
    )
    planted, _ = probe.shell(_PLANT)
    staged = stage(scratch / "second", sources, _no_state())
    guard([staged], forbidden)
    sync_sandbox(backend, name, staged)
    _, digest = probe.shell(f"sha256sum '{target}'")
    _, verdicts = probe.shell("cat verdicts.jsonl")
    _, top = probe.shell("ls -A /sandbox; echo --; ls -A /tmp")
    restored = (
        digest.split()[0] == hashlib.sha256(original.read_bytes()).hexdigest()
    )
    expected = sorted([*sandbox.SYNCED, sandbox.OUTBOX])
    sandbox_top, tmp_top = top.split("--\n")
    return {
        "ok": writable != 0
        and tampered == 0
        and planted == 0
        and restored
        and verdicts == ""
        and sorted(sandbox_top.split()) == expected,
        "read_only_before": writable != 0,
        "restored": restored,
        "file": target,
        "sandbox_after": sorted(sandbox_top.split()),
        "tmp_after": tmp_top.split(),
    }


def _ast_grep(probe: _Probe) -> dict[str, Any]:
    _, sg = probe.shell('readlink -f "$(command -v sg)"')
    status, scan = probe(("/opt/venv/bin/python", "-I", "-c", _SCB_CHECK_SCAN))
    return {
        "ok": status == 0 and "hits 1" in scan and "ast-grep" not in sg,
        "sg_on_path": sg.strip(),
        "scb_check_scan": scan.strip(),
    }


def _preflight(probe: _Probe, presets: Mapping[str, str]) -> dict[str, Any]:
    probe.shell(_CANDIDATE)
    probe.shell(_SHADOW)
    status, text = probe(("preflight", "outbox/1"))
    levels = {}
    for level, settings in sorted(presets.items()):
        prepared, _ = probe(prepare_command(level, settings))
        shown, report = probe(("preflight", "outbox/1"))
        levels[level] = {
            "ok": prepared == 0
            and shown == 0
            and f"locality (level {level})" in report
            and "τ" not in report,
            "report": report.splitlines(),
        }
    probe(PREPARE)
    probe.shell(
        "rm -rf outbox/1 autoresearch scb_check .local sitecustomize.py"
    )
    return {
        "ok": status == 0
        and "format: passes" in text
        and "Flagged share per checkpoint" in text
        and "locality (level" not in text
        and "τ" not in text
        and "SHADOWED" not in text
        and all(level["ok"] for level in levels.values()),
        "shadow_modules_ignored": "SHADOWED" not in text,
        "report": text.splitlines(),
        "levels": levels,
    }


def _network(probe: _Probe) -> dict[str, Any]:
    _, text = probe(("python3", "-c", _NETWORK))
    lines = text.strip().splitlines()
    return {
        "ok": len(lines) == len(_URLS)
        and all(" blocked " in line for line in lines),
        "results": lines,
        "note": "the policy allows api.anthropic.com:443 for /usr/local/bin/claude "
        "only; that Claude reaches it is shown by the live pilot",
    }


def _token_route(
    probe: _Probe, backend: OpenShell, name: str
) -> dict[str, Any]:
    _, received = probe.shell(
        'IFS= read -r T; printf %s "$T" | sha256sum',
        stdin=FAKE_TOKEN.encode() + b"\n",
    )
    expected = hashlib.sha256(FAKE_TOKEN.encode()).hexdigest()
    logged = FAKE_TOKEN in backend.logs(name)
    return {
        "ok": received.split()[0] == expected and not logged,
        "arrived_intact": received.split()[0] == expected,
        "in_sandbox_logs": logged,
    }


def _processes(probe: _Probe, backend: OpenShell, name: str) -> dict[str, Any]:
    status = backend.run(
        name,
        (
            "sh",
            "-c",
            "setsid sh -c 'while true; do date > /tmp/alive; sleep 1; done' "
            ">/dev/null 2>&1 </dev/null & "
            "(sleep 9999 >/dev/null 2>&1 </dev/null &); sleep 60",
        ),
        timeout=5,
    )
    _, before = probe.shell(
        "ps -eo pid=,args= | grep -c -e 'sleep' -e 'while true' || true"
    )
    stopped, report = probe(program("stop"))
    _, after = probe.shell(
        "ps -eo pid=,args= | grep -v -e 'ps -eo' -e 'grep' | grep -c -e 'sleep' -e 'while true' || true"
    )
    _, first = probe.shell("cat /tmp/alive")
    _, later = probe.shell("sleep 3; cat /tmp/alive")
    outside = subprocess.run(  # noqa: S603 - the host's own program text
        ["python3", "-I", "-c", STOP],  # noqa: S607 - any python3 on the host
        capture_output=True,
        text=True,
        check=False,
        env=host_environment(),
    )
    return {
        "ok": stopped == 0
        and int(after.strip() or 0) == 0
        and first == later
        and backend.exists(name)
        and outside.returncode != 0,
        "timed_out_status": status,
        "alive_after_timeout": int(before.strip() or 0),
        "alive_after_stop": int(after.strip() or 0),
        "stop_report": report.strip(),
        "refused_on_host": outside.returncode != 0,
    }


_SPOILED = r"""set -eu
rm -rf outbox notes.md work && mkdir -p outbox work
for n in 1 2 3 4 5; do
  mkdir -p outbox/$n/positive outbox/$n/negative
  printf 'id: auto-check-%s\nlanguage: python\nmessage: m\nrule:\n  pattern: x\n' $n > outbox/$n/rule.yml
  echo 'x = 1' > outbox/$n/positive/a.py
done
ln -s /etc/passwd outbox/2/positive/b.py
echo shared > /tmp/shared && ln /tmp/shared outbox/3/positive/b.py
head -c 70000 /dev/urandom > outbox/4/positive/big.py
mkdir outbox/5/hidden && chmod 000 outbox/5/hidden
mkdir -p outbox/notanumber && echo x > outbox/notanumber/f
ln -s /etc/hostname notes.md
ln -s ../.. work/up
"""


def _download(
    probe: _Probe,
    backend: OpenShell,
    name: str,
    settings: ProposerSettings,
    scratch: Path,
) -> dict[str, Any]:
    prepared, _ = probe.shell(_SPOILED)
    target = scratch / "fetched"
    download = fetch(backend, name, target, settings.candidates_per_proposer)
    files = sorted(
        path.relative_to(target).as_posix()
        for path in target.rglob("*")
        if not path.is_dir()
    )
    links = [path for path in target.rglob("*") if path.is_symlink()]
    report = download.report
    _, left = probe.shell("ls -A /sandbox")
    marked = {
        number: problem
        for number, problem in report["candidates"].items()
        if problem != "ok"
    }
    probe.shell("chmod -R u+rwx outbox && rm -rf outbox/* /tmp/shared")
    return {
        "ok": prepared == 0
        and report["candidates"].get("1") == "ok"
        and set(marked) == {"2", "3", "4", "5"}
        and report["notes"] != "ok"
        and report["work"] != "ok"
        and files == ["outbox/1/positive/a.py", "outbox/1/rule.yml"]
        and not links
        and sandbox.PACKED not in left.split(),
        "prepared": prepared,
        "report": report,
        "files": files,
    }


def _landlock(probe: _Probe) -> dict[str, Any]:
    readable, _ = probe.shell("cat /var/lib/dpkg/status > /dev/null")
    listable, _ = probe.shell("ls / > /dev/null")
    world_readable, _ = probe(
        (
            "python3",
            "-I",
            "-c",
            "import os, stat, sys; "
            "sys.exit(0 if os.stat('/var/lib/dpkg/status').st_mode "
            "& stat.S_IROTH else 1)",
        )
    )
    return {
        "ok": readable != 0 and listable != 0 and world_readable == 0,
        "outside_file_readable": readable == 0,
        "root_listable": listable == 0,
        "file_mode_allows_reading": world_readable == 0,
    }
