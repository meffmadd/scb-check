"""What goes into a sandbox: an explicit allowlist of sources, and the upload guard.

An upload is staged in a local folder whose top-level entries are exactly
the synced paths of the sandbox layout (`layout.SYNCED`). Each is filled
from one allowed source:

- `train/mvvault/<model>/checkpoint_<n>/`: the snapshots that the train role's
  generated manifests list, minus files under excluded (vendored) folders;
- `clean/nox/`: the project that the visible role's manifest lists;
- `native_rules/`: scb-check's bundled ast-grep rules;
- `docs/ast-grep/`: the documentation fetched by the `image` command;
- `accepted/`, `verdicts.jsonl`, `notes.md`, `work/`: the saved state.

Nothing else is ever copied. Before anything is uploaded, `guard` refuses the
whole upload if any staged file's SHA-256 equals the bytes of a Python file
in the validation, test, gate or final store (contents that also occur in
the train or visible store are visible anyway and allowed; so is an empty
file). The guard lists the stores' `contents/` folders only: it opens no
store and scores nothing.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import shutil
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from autoresearch.proposers import layout as sandbox
from autoresearch.scorer.manifests import load_manifests
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.store import Store
from scb_check.config import load_config
from scb_check.resources import rule_texts

TRAIN_PROBLEM = "mvvault"
HELD_OUT_ROLES = ("validation", "test", "gate", "final")
VISIBLE_ROLES = ("train", "visible")
_EMPTY = hashlib.sha256(b"").hexdigest()
_EXTRA_RULES_ENV = "SCB_CHECK_EXTRA_SLOP_RULES"


class UploadRefusedError(RuntimeError):
    """Raised when a staged upload holds held-out content or a disallowed file."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    """One training snapshot and where it goes in the sandbox."""

    target: str
    source: Path


@dataclass(frozen=True, slots=True)
class Sources:
    """The allowed sources of the read-only part of every upload."""

    train: tuple[Snapshot, ...]
    clean_name: str
    clean: Path
    excludes: tuple[str, ...]
    docs: Path


def visible_sources(data: DataLayout, docs: Path) -> Sources:
    """Training snapshots and the visible clean project, from the role manifests.

    The excludes are those of the scb-check configuration the train store
    was built with, so vendored folders stay out as they do in analysis.
    """
    manifests = load_manifests(
        tuple(sorted(data.manifests("train").glob("*.toml")))
    )
    train = tuple(
        Snapshot(
            f"{sandbox.TRAIN}/{TRAIN_PROBLEM}/{_model(manifest.name, path)}"
            f"/checkpoint_{step}",
            path,
        )
        for manifest in manifests
        for series in manifest.series
        if series.name == TRAIN_PROBLEM
        for step, path in zip(manifest.steps, series.paths, strict=True)
        if path is not None
    )
    if not train:
        raise UploadRefusedError(
            f"no {TRAIN_PROBLEM} snapshots in {data.manifests('train')}"
        )
    (visible,) = load_manifests(
        tuple(sorted(data.manifests("visible").glob("*.toml")))
    )
    (project,) = visible.series
    (clean,) = (path for path in project.paths if path is not None)
    meta = Store(data.store("train")).read_meta() or {}
    config = load_config(Path(str(meta["config"])), Path.cwd())
    return Sources(
        train=train,
        clean_name=project.name,
        clean=clean,
        excludes=tuple(config.exclude),
        docs=docs,
    )


def _model(manifest: str, snapshot: Path) -> str:
    """The agent's model from `.../<model>/<run>/<problem>/checkpoint_<n>/snapshot`."""
    parts = snapshot.parts
    if len(parts) >= 5 and parts[-3] == TRAIN_PROBLEM:  # noqa: PLR2004 - the path shape above
        return parts[-5]
    return manifest


@dataclass(frozen=True, slots=True)
class ProposerFiles:
    """The saved-state part of one proposer's upload."""

    accepted: Path | None
    history: Path | None
    notes: Path | None
    work: Path | None


def stage(target: Path, sources: Sources, files: ProposerFiles) -> Path:
    """Assemble one proposer's upload under `target / layout.INCOMING`."""
    root = target / sandbox.INCOMING
    root.mkdir(parents=True)
    for snapshot in sources.train:
        _copy_tree(snapshot.source, root / snapshot.target, sources.excludes)
    _copy_tree(
        sources.clean,
        root / sandbox.CLEAN / sources.clean_name,
        sources.excludes,
    )
    rules = root / sandbox.NATIVE_RULES
    rules.mkdir()
    for name, text in native_rule_files():
        (rules / name).write_text(text, encoding="utf-8")
    if not sources.docs.is_dir() or not any(sources.docs.rglob("*.md")):
        raise UploadRefusedError(
            f"no ast-grep documentation at {sources.docs}; run the image command"
        )
    _copy_tree(sources.docs, root / sandbox.DOCS / "ast-grep", ())
    (root / sandbox.ACCEPTED).mkdir()
    if files.accepted is not None and files.accepted.is_dir():
        for folder in sorted(files.accepted.iterdir()):
            if folder.is_dir() and not folder.name.startswith("."):
                _copy_tree(folder, root / sandbox.ACCEPTED / folder.name, ())
    _copy_file(files.history, root / sandbox.VERDICTS)
    _copy_file(files.notes, root / sandbox.NOTES)
    (root / sandbox.WORK).mkdir()
    if files.work is not None and files.work.is_dir():
        _copy_tree(files.work, root / sandbox.WORK, ())
    return root


def native_rule_files() -> tuple[tuple[str, str], ...]:
    """The bundled ast-grep rule files, by file name."""
    if os.environ.get(_EXTRA_RULES_ENV, "").strip():
        raise UploadRefusedError(
            f"unset {_EXTRA_RULES_ENV}: native rules are the bundled rules only"
        )
    return tuple(rule_texts())


def _copy_file(source: Path | None, target: Path) -> None:
    if source is not None and source.is_file() and not source.is_symlink():
        shutil.copyfile(source, target)
    else:
        target.write_bytes(b"")


def _copy_tree(source: Path, target: Path, excludes: Sequence[str]) -> None:
    """Copy regular files; refuse links; skip files under excluded folders."""
    if source.is_symlink() or not source.is_dir():
        raise UploadRefusedError(f"not a plain directory: {source}")
    target.mkdir(parents=True, exist_ok=True)
    for directory, folders, names in os.walk(source):
        here = Path(directory)
        for name in sorted([*folders, *names]):
            path = here / name
            relative = path.relative_to(source).as_posix()
            if path.is_symlink():
                raise UploadRefusedError(f"symbolic link in an upload: {path}")
            if _excluded(relative, excludes):
                if name in folders:
                    folders.remove(name)
                continue
            if path.is_dir():
                (target / relative).mkdir(exist_ok=True)
            elif path.is_file():
                shutil.copyfile(path, target / relative)
            else:
                raise UploadRefusedError(f"not a regular file: {path}")


def _excluded(relative: str, patterns: Iterable[str]) -> bool:
    for pattern in patterns:
        bare = pattern.removeprefix("**/")
        for candidate in (relative, f"{relative}/"):
            if fnmatch.fnmatch(candidate, pattern) or fnmatch.fnmatch(
                candidate, bare
            ):
                return True
    return False


def held_out_digests(data: DataLayout) -> frozenset[str]:
    """SHA-256 of every held-out Python content that is not visible anyway."""
    held_out = _content_digests(data, HELD_OUT_ROLES)
    visible = _content_digests(data, VISIBLE_ROLES)
    return frozenset(held_out - visible - {_EMPTY})


def _content_digests(data: DataLayout, roles: Iterable[str]) -> set[str]:
    found: set[str] = set()
    for role in roles:
        contents = Store(data.store(role)).contents_dir
        if not contents.is_dir():
            raise UploadRefusedError(
                f"no {role} store contents at {contents}: the guard needs "
                "every role store"
            )
        found.update(path.name.split(".", 1)[0] for path in contents.iterdir())
    return found


def guard(staged: Iterable[Path], forbidden: frozenset[str]) -> None:
    """Refuse the whole upload if any staged file holds held-out content."""
    leaks = sorted(
        str(path)
        for root in staged
        for path in root.rglob("*")
        if path.is_file()
        and hashlib.sha256(path.read_bytes()).hexdigest() in forbidden
    )
    if leaks:
        raise UploadRefusedError(
            f"{len(leaks)} staged file(s) hold content of a held-out store; "
            f"nothing was uploaded. First: {leaks[0]}"
        )
