"""Fakes for the increment tests: sandboxes in temporary folders, canned verdicts.

`FakeSandboxes` stands in for OpenShell. A sandbox is two folders, its
working directory and its /tmp. The host's programs (`remote.py`) run for
real, with the sandbox paths in their arguments mapped to those folders;
the preflight preparation is recorded and does nothing; the proposer run calls a fake
proposer, a function that writes into the working directory (and the /tmp
folder next to it) and prints transcript lines. Any other command is
refused, so no test runs a stray command on the host.

`FakeEvaluator` stands in for #40's round: it reads each candidate's rule
id, looks up a canned verdict (default `trend`), copies accepted candidates
into `rules/<id>/` of the evaluation state, and counts distinct rule texts
in a file of that state, so its counts survive or vanish with the state.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

import yaml

from autoresearch.proposers.increment import PREPARE
from autoresearch.proposers.increment import PROPOSER_SCRIPT
from autoresearch.proposers.increment import Increment
from autoresearch.proposers.increment import RoundOutcome
from autoresearch.proposers.layout import WORKDIR
from autoresearch.proposers.remote import TMP
from autoresearch.proposers.remote import program_name
from autoresearch.proposers.settings import ProposerSettings
from autoresearch.proposers.settings import load_proposer_settings
from autoresearch.proposers.uploads import Snapshot
from autoresearch.proposers.uploads import Sources

TOKEN = "sk-ant-oat01-FAKE-token-value-0123456789"  # noqa: S105 - a fake

type Proposer = Callable[[Path, str, Callable[[str], None]], int]
"""Writes into the working directory, prints lines, returns an exit status."""


def idle(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001 - a Proposer
    """A proposer that writes nothing."""
    emit('{"type":"result","subtype":"success","is_error":false}\n')
    return 0


def writes(*rule_ids: str, notes: str = "") -> Proposer:
    """A proposer that writes one candidate per id, numbered from 1."""

    def proposer(workdir: Path, token: str, emit: Callable[[str], None]) -> int:  # noqa: ARG001 - a Proposer
        for number, rule_id in enumerate(rule_ids, start=1):
            write_candidate(workdir / "outbox" / str(number), rule_id)
        if notes:
            (workdir / "notes.md").write_text(notes, encoding="utf-8")
        emit('{"type":"assistant","message":"working"}\n')
        emit('{"type":"result","subtype":"success","is_error":false}\n')
        return 0

    return proposer


def write_candidate(folder: Path, rule_id: str) -> Path:
    """A candidate folder in the brief's format."""
    (folder / "positive").mkdir(parents=True)
    (folder / "negative").mkdir()
    (folder / "rule.yml").write_text(
        f"id: {rule_id}\nlanguage: python\nmessage: Write the direct form.\n"
        f"rule:\n  pattern: {rule_id.replace('-', '_')}\n",
        encoding="utf-8",
    )
    for index in range(2):
        (folder / "positive" / f"p{index}.py").write_text("x = 1\n", "utf-8")
        (folder / "negative" / f"n{index}.py").write_text("y = 2\n", "utf-8")
    return folder


@dataclass
class FakeSandboxes:
    """In-memory sandboxes backed by folders under `root`."""

    root: Path
    proposers: dict[str, Proposer] = field(default_factory=dict)
    sandboxes: dict[str, Path] = field(default_factory=dict)
    created: list[str] = field(default_factory=list)
    uploaded: list[Path] = field(default_factory=list)
    failures: dict[str, Exception] = field(default_factory=dict)
    fail_once: dict[str, Exception] = field(default_factory=dict)
    # Processes a proposer left running, by sandbox: each acts whenever the
    # host touches the sandbox, until a stop ends it.
    background: dict[str, Callable[[Path], None]] = field(default_factory=dict)
    unstoppable: set[str] = field(default_factory=set)
    stops: list[str] = field(default_factory=list)
    prepared: list[tuple[str, ...]] = field(default_factory=list)

    def _fail(self, step: str) -> None:
        if step in self.failures:
            raise self.failures[step]
        if step in self.fail_once:
            raise self.fail_once.pop(step)

    def workdir(self, name: str) -> Path:
        """A sandbox's working directory."""
        return self.sandboxes[name]

    def tmp(self, name: str) -> Path:
        """A sandbox's /tmp."""
        return self.sandboxes[name].parent / "tmp"

    def exists(self, name: str) -> bool:  # noqa: D102 - see Backend
        return name in self.sandboxes

    def create(self, name: str) -> None:  # noqa: D102 - see Backend
        self._fail("create")
        workdir = self.root / name / "sandbox"
        workdir.mkdir(parents=True)
        (workdir.parent / "tmp").mkdir()
        self.sandboxes[name] = workdir
        self.created.append(name)

    def upload(self, name: str, local: Path) -> None:  # noqa: D102 - see Backend
        self._fail("upload")
        self.uploaded.extend(p for p in local.rglob("*") if p.is_file())
        # Like OpenShell: an upload merges into an existing folder.
        shutil.copytree(
            local, self.workdir(name) / local.name, dirs_exist_ok=True
        )

    def _path(self, name: str, argument: str) -> str:
        """A sandbox path as the folder that stands in for it."""
        for prefix, folder in (
            (WORKDIR, self.workdir(name)),
            (TMP, self.tmp(name)),
        ):
            if argument == prefix or argument.startswith(prefix + "/"):
                return str(folder) + argument.removeprefix(prefix)
        return argument

    def run(  # noqa: D102 - see Backend
        self,
        name: str,
        argv: Sequence[str],
        *,
        stdin: bytes = b"",
        timeout: float | None = None,  # noqa: ARG002 - not simulated
        on_line: Callable[[str], None] | None = None,
    ) -> int:
        workdir = self.workdir(name)
        sink = on_line or (lambda _: None)
        if tuple(argv[: len(PREPARE)]) == PREPARE:
            self.prepared.append(tuple(argv))
            return 0
        if tuple(argv[:3]) == ("sh", "-c", PROPOSER_SCRIPT):
            self._fail("run")
            proposer = self.proposers.get(name.rsplit("-", 1)[-1], idle)
            return proposer(workdir, stdin.decode().strip(), sink)
        which = program_name(argv)
        if which is None:
            raise AssertionError(
                f"the fake runs no unknown command: {argv[:3]}"
            )
        self._fail(which)
        if which == "stop":
            # Never run on the host. Processes are modelled: a stop ends
            # them, unless the sandbox is set to keep some alive.
            self.stops.append(name)
            if name in self.unstoppable:
                sink("left 1\n")
                return 1
            self.background.pop(name, None)
            sink("left 0\n")
            return 0
        self._tick(name)
        result = subprocess.run(  # noqa: S603 - the host's own program text
            [
                sys.executable,
                "-I",
                "-c",
                argv[3],
                *(self._path(name, arg) for arg in argv[4:]),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        for line in result.stdout.splitlines():
            sink(line + "\n")
        return result.returncode

    def _tick(self, name: str) -> None:
        """Let a process the proposer left behind act, if it is still alive."""
        if job := self.background.get(name):
            job(self.workdir(name))

    def download(self, name: str, path: str, local: Path) -> bool:  # noqa: D102 - see Backend
        self._fail("download")
        self._tick(name)
        source = self.workdir(name) / path
        if not source.exists():
            return False
        local.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, local, symlinks=True)
        else:
            shutil.copyfile(source, local)
        return True

    def delete(self, name: str) -> None:  # noqa: D102 - see Backend
        self.background.pop(name, None)
        self.unstoppable.discard(name)
        workdir = self.sandboxes.pop(name, None)
        if workdir is not None:
            subprocess.run(  # noqa: S603 - test cleanup
                ["chmod", "-R", "u+rwx", str(workdir.parent)],  # noqa: S607
                check=False,
            )
            shutil.rmtree(workdir.parent)

    def image_id(self) -> str:  # noqa: D102 - see Backend
        return "sha256:fake"


@dataclass
class FakeEvaluator:
    """Canned verdicts by rule id; accepted rules land in the evaluation state."""

    verdicts: Mapping[str, str] = field(default_factory=dict)
    failure: BaseException | None = None
    calls: int = 0
    evaluated: list[str] = field(default_factory=list)

    def __call__(self, candidates: Path, evaluation: Path) -> RoundOutcome:
        """Evaluate the candidates folder against `evaluation`."""
        self.calls += 1
        if self.failure is not None:
            raise self.failure
        evaluation.mkdir(parents=True, exist_ok=True)
        seen_file = evaluation / "seen.json"
        seen = (
            set(json.loads(seen_file.read_text()))
            if seen_file.is_file()
            else set()
        )
        verdicts = {}
        self.evaluated.extend(sorted(p.name for p in candidates.iterdir()))
        for folder in sorted(candidates.iterdir()):
            text = (folder / "rule.yml").read_text("utf-8")
            rule_id = yaml.safe_load(text)["id"]
            verdict = self.verdicts.get(rule_id, "trend")
            verdicts[folder.name] = verdict
            seen.add(hashlib.sha256(text.encode()).hexdigest())
            target = evaluation / "rules" / rule_id
            if verdict == "accepted" and not target.exists():
                shutil.copytree(folder, target)
        seen_file.write_text(json.dumps(sorted(seen)))
        return RoundOutcome(verdicts=verdicts, evaluated_total=len(seen))


@dataclass
class World:
    """A generated training tree, clean project, docs and the fakes."""

    root: Path
    sources: Sources
    sandboxes: FakeSandboxes
    evaluator: FakeEvaluator
    settings: ProposerSettings

    def increment(self, **options: object) -> Increment:
        """The increment over this world's state."""
        values: dict[str, object] = {
            "state": self.root / "state",
            "backend": self.sandboxes,
            "evaluate": self.evaluator,
            "settings": self.settings,
            "sources": self.sources,
            "forbidden": frozenset(),
            "token": TOKEN,
            "run_record": {"image_id": "sha256:fake", "model": "m"},
            "brief": "the brief",
        }
        values.update(options)
        return Increment(**values)  # ty: ignore[invalid-argument-type]

    def sandbox(self, proposer: str) -> Path:
        """Working directory of one proposer's sandbox."""
        return self.sandboxes.workdir(self.name(proposer))

    def name(self, proposer: str) -> str:
        """Sandbox name of one proposer of this world's state."""
        return self.settings.sandbox(self.root / "state", proposer)


def make_world(root: Path) -> World:
    """Two models with two checkpoints each, a clean project and docs."""
    snapshots = []
    for model in ("glm", "ds"):
        for step in (1, 2):
            folder = (
                root
                / "bench"
                / model
                / "run"
                / "mvvault"
                / f"checkpoint_{step}"
                / "snapshot"
            )
            (folder / "vendor" / "lib").mkdir(parents=True)
            (folder / "vendor" / "lib" / "third.py").write_text("v = 0\n")
            (folder / "app.py").write_text(f"# {model} {step}\nx = {step}\n")
            snapshots.append(
                Snapshot(f"train/mvvault/{model}/checkpoint_{step}", folder)
            )
    clean = root / "projects" / "nox" / "nox"
    clean.mkdir(parents=True)
    (clean / "__init__.py").write_text("ok = True\n")
    docs = root / "docs"
    docs.mkdir()
    (docs / "rule.md").write_text("# Rule\n")
    sources = Sources(
        train=tuple(snapshots),
        clean_name="nox",
        clean=clean.parent,
        excludes=("**/vendor/**",),
        docs=docs,
    )
    return World(
        root=root,
        sources=sources,
        sandboxes=FakeSandboxes(root / "sandboxes"),
        evaluator=FakeEvaluator(),
        settings=load_proposer_settings(),
    )


def tree_digest(root: Path) -> str:
    """Digest of every path and file under `root`, links included."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        digest.update(str(path.relative_to(root)).encode() + b"\0")
        if path.is_symlink():
            digest.update(str(path.readlink()).encode())
        elif path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()
