"""Build and load the scorer's stores from scb-check's own snapshot analysis.

A store directory holds, for one scb-check configuration:

- per snapshot: its analysed Python files with content ids, and total SLOC
  over all supported languages;
- per distinct Python content: its SLOC lines and, per native rule id, the
  SLOC lines covered by that rule's raw hits, plus one copy of the content
  named by its id for candidate scans;
- per (candidate rule content, Python content): the candidate's SLOC lines
  (see `candidates.py`).

A content id is the SHA-256 of the file's bytes followed by its suffix, so
ast-grep sees the same language for the copy as for the original.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
from collections import defaultdict
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from concurrent.futures import Future
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import as_completed
from contextlib import ExitStack
from contextlib import contextmanager
from dataclasses import asdict
from dataclasses import dataclass
from functools import partial
from importlib import metadata
from multiprocessing import get_context
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import MappingProxyType

from autoresearch.scorer.astgrep import checked_native_scans
from autoresearch.scorer.astgrep import require_ast_grep
from autoresearch.scorer.manifests import Manifest
from autoresearch.scorer.manifests import Series
from autoresearch.scorer.manifests import load_manifests
from scb_check.commands.validation import ensure_files_parsed
from scb_check.config import Config
from scb_check.config import config_sha256
from scb_check.config import load_config
from scb_check.logging import configure_logging
from scb_check.pipeline import analyze
from scb_check.resources import load_rule_ids
from scb_check.resources import rule_texts
from scb_check.resources import rules_file
from scb_check.tree_walking.models import Language

STORE_FORMAT = 1
HELD_OUT_ROLES = frozenset({"test", "final"})
SCANNABLE_ROLES = frozenset({"train", "validation", "visible", "gate"})
STORE_ROLES = HELD_OUT_ROLES | SCANNABLE_ROLES
_EXTRA_RULES_ENV = "SCB_CHECK_EXTRA_SLOP_RULES"
_META = "store.json"
_BUILD_LOCK = ".build.lock"
_FINAL_LOCK = ".final.lock"
SPENT_KEY = "final_used"


class StoreError(ValueError):
    """Raised when a store is missing, stale, or cannot be built."""


class StoreLockedError(StoreError):
    """Raised when a locked store is opened without unlocking it."""


class StoreSpentError(StoreLockedError):
    """Raised when a store has already been scored by a final evaluation."""


@dataclass(frozen=True, slots=True)
class Identity:
    """What a store's contents depend on; any change forces a rebuild."""

    store_format: int
    config_sha256: str
    native_rules_sha256: str
    scb_check_version: str
    ast_grep_version: str


@dataclass(frozen=True, slots=True)
class SnapshotRecord:
    """One analysed snapshot: total SLOC and its Python files' content ids."""

    path: Path
    total_loc: int
    files: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class ContentRecord:
    """SLOC lines of one Python content and the lines each native rule covers."""

    sloc: frozenset[int]
    rules: Mapping[str, frozenset[int]]


@dataclass(frozen=True, slots=True)
class BuildResult:
    """Outcome of a build: what was analysed and whether the store was reset."""

    analysed: int
    stored: int
    reset: bool


@dataclass(frozen=True, slots=True)
class Corpus:
    """A loaded, fresh store: the manifests' series and everything they reference.

    `role` is the data role the store was built for (`None` for a store
    built by the slice-1 `build` command); `unlocked` is set only when the
    final evaluation opened a locked store.
    """

    store: Store
    identity: Identity
    manifests: tuple[Manifest, ...]
    native_rule_ids: tuple[str, ...]
    snapshots: Mapping[Path, SnapshotRecord]
    contents: Mapping[str, ContentRecord]
    role: str | None = None
    unlocked: bool = False

    def require_candidate_scans(self) -> None:
        """Raise unless candidate rules may be scored on this store.

        Only role stores of visible or round data (`train`, `validation`,
        `visible`, `gate`) and stores the final evaluation unlocked qualify;
        a store without a role, such as slice 1's store of every series,
        is scored with native rules only.
        """
        if self.unlocked or self.role in SCANNABLE_ROLES:
            return
        raise StoreError(
            f"store at {self.store.root} has role {self.role!r}: candidate "
            "rules are scored only on the train, validation, visible and "
            "gate role stores (native rules work on any store)"
        )

    @property
    def series(self) -> tuple[Series, ...]:
        """Every series of every manifest, in declared order."""
        return tuple(
            series for manifest in self.manifests for series in manifest.series
        )


class Store:
    """File layout of one store directory."""

    def __init__(self, root: Path) -> None:
        """Address the store at `root`; nothing is created yet."""
        self.root = root.resolve()

    @property
    def contents_dir(self) -> Path:
        """Directory of content copies named by content id."""
        return self.root / "contents"

    @property
    def canary_dir(self) -> Path:
        """Directory of the file that proves ast-grep ran."""
        return self.root / "canary"

    @property
    def candidates_dir(self) -> Path:
        """Directory of candidate results, one file per rule content digest."""
        return self.root / "candidates"

    def content_path(self, content_id: str) -> Path:
        """Path of the stored copy of one content."""
        return self.contents_dir / content_id

    def snapshot_file(self, path: Path) -> Path:
        """Record file of one snapshot directory."""
        digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()
        return self.root / "snapshots" / f"{digest}.json"

    def native_file(self, content_id: str) -> Path:
        """Native-rule record file of one content."""
        return self.root / "natives" / f"{content_id}.json"

    def read_meta(self) -> dict[str, object] | None:
        """Return the store's metadata, or `None` when it has none yet."""
        meta = self.root / _META
        return json.loads(meta.read_text("utf-8")) if meta.is_file() else None

    def write_meta(self, meta: Mapping[str, object]) -> None:
        """Atomically replace the store's metadata."""
        write_json(self.root / _META, meta)

    def reset(self) -> None:
        """Delete everything this store wrote, keeping the directory."""
        for name in (
            "snapshots",
            "natives",
            "contents",
            "candidates",
            "canary",
            "locality",
        ):
            shutil.rmtree(self.root / name, ignore_errors=True)
        (self.root / _META).unlink(missing_ok=True)

    def has_snapshot(self, path: Path) -> bool:
        """Whether `path` has been analysed into this store."""
        return self.snapshot_file(path).is_file()

    def read_snapshot(self, path: Path) -> SnapshotRecord:
        """Load one snapshot record; it must exist."""
        data = json.loads(self.snapshot_file(path).read_text("utf-8"))
        return SnapshotRecord(
            path=Path(data["path"]),
            total_loc=int(data["total_loc"]),
            files=tuple((str(rel), str(cid)) for rel, cid in data["files"]),
        )

    def write_snapshot(self, record: SnapshotRecord) -> None:
        """Store one snapshot record."""
        write_json(
            self.snapshot_file(record.path),
            {
                "path": str(record.path),
                "total_loc": record.total_loc,
                "files": [list(item) for item in record.files],
            },
        )

    def read_content(self, content_id: str) -> ContentRecord:
        """Load one content's SLOC and native-rule lines; it must exist."""
        data = json.loads(self.native_file(content_id).read_text("utf-8"))
        return ContentRecord(
            sloc=frozenset(data["sloc"]),
            rules=MappingProxyType(
                {
                    rule: frozenset(lines)
                    for rule, lines in data["rules"].items()
                }
            ),
        )


def write_json(path: Path, data: object) -> None:
    """Write JSON through a temporary sibling and an atomic replacement."""
    write_bytes(path, json.dumps(data, sort_keys=True).encode("utf-8"))


def write_bytes(path: Path, data: bytes) -> None:
    """Write bytes through a temporary sibling and an atomic replacement."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
    ) as stream:
        stream.write(data)
        temporary = Path(stream.name)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def current_identity(config: Config) -> Identity:
    """Identify the configuration, native rules and tool versions in use."""
    rules = hashlib.sha256()
    for name, text in rule_texts():
        rules.update(
            name.encode("utf-8") + b"\0" + text.encode("utf-8") + b"\0"
        )
    return Identity(
        store_format=STORE_FORMAT,
        config_sha256=config_sha256(config),
        native_rules_sha256=rules.hexdigest(),
        scb_check_version=_package_version("scb-check"),
        ast_grep_version=_package_version("ast-grep-cli"),
    )


def _package_version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError as exc:
        raise StoreError(
            f"package {name!r} is not installed; run `uv sync`"
        ) from exc


def native_rule_ids() -> tuple[str, ...]:
    """Sorted ids of every bundled ast-grep rule."""
    with rules_file() as path:
        return tuple(sorted(load_rule_ids(path)))


def build(  # noqa: PLR0913 - the inputs of one build
    store_dir: Path,
    manifest_paths: tuple[Path, ...],
    config_path: Path,
    *,
    jobs: int = 0,
    locked: bool = False,
    role: str | None = None,
) -> BuildResult:
    """Analyse every snapshot of the manifests that the store does not hold yet.

    The store is reset first when its identity differs from the current one.
    Snapshots are analysed by scb-check with `include_all` (raw hits), up to
    `jobs` at once (0: every CPU, 1: in-process), and stored as they finish.
    Raises before analysis when ast-grep cannot run or rejects the bundled
    rules, and for any snapshot whose native scan fails, so that native rules
    are never stored as matching nothing.

    A `locked` store is refused by `load_corpus` unless it is unlocked
    explicitly. The lock is sticky: rebuilding never removes it. `role`
    records the data role (see `STORE_ROLES`); `test` and `final` are always
    locked, and a store's role never changes once recorded.

    Only one build of a store runs at a time; a second one raises at once.
    """
    _refuse_extra_rules()
    config_path = config_path.resolve()
    config = load_config(config_path, Path.cwd())
    manifests = load_manifests(
        tuple(path.absolute() for path in manifest_paths)
    )
    store = Store(store_dir)
    if role is not None and role not in STORE_ROLES:
        raise StoreError(f"unknown role {role!r}")
    with _exclusive_build(store):
        return _build(
            store,
            manifests,
            config_path,
            config,
            jobs,
            locked=locked or role in HELD_OUT_ROLES,
            role=role,
        )


@contextmanager
def _exclusive_build(store: Store) -> Iterator[None]:
    store.root.mkdir(parents=True, exist_ok=True)
    with (store.root / _BUILD_LOCK).open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise StoreError(
                f"another build of {store.root} is running"
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _build(  # noqa: PLR0913 - the inputs of one build
    store: Store,
    manifests: tuple[Manifest, ...],
    config_path: Path,
    config: Config,
    jobs: int,
    *,
    locked: bool,
    role: str | None,
) -> BuildResult:
    identity = current_identity(config)
    previous = store.read_meta() or {}
    locked = locked or bool(previous.get("locked"))
    recorded = previous.get("role")
    if role is not None and recorded is not None and recorded != role:
        raise StoreError(
            f"store at {store.root} was built for role {recorded!r}, "
            f"not {role!r}"
        )
    role = role or (str(recorded) if recorded is not None else None)
    reset = _prepare(store, identity)
    # Metadata first, so that a failed check leaves a store, not a directory
    # that the next build refuses as foreign. The lock and the final
    # evaluation's marker survive every rebuild, even a reset.
    store.write_meta(
        {
            "identity": asdict(identity),
            "config": str(config_path),
            "manifests": [str(manifest.path) for manifest in manifests],
            "locked": locked,
            "role": role,
            **(
                {SPENT_KEY: previous[SPENT_KEY]}
                if SPENT_KEY in previous
                else {}
            ),
        }
    )
    with rules_file() as native_rules:
        require_ast_grep(store.canary_dir, native_rules.read_text("utf-8"))
    paths = _snapshot_paths(manifests)
    pending = tuple(path for path in paths if not store.has_snapshot(path))
    analyse = partial(_analyse_snapshot, config=config, store_root=store.root)
    workers = min((os.cpu_count() or 1) if jobs == 0 else jobs, len(pending))
    if workers > 1:
        _analyse_in_parallel(store, pending, analyse, workers)
    else:
        for path in pending:
            store.write_snapshot(analyse(path))
    return BuildResult(analysed=len(pending), stored=len(paths), reset=reset)


def _refuse_extra_rules() -> None:
    if os.environ.get(_EXTRA_RULES_ENV, "").strip():
        raise StoreError(
            f"unset {_EXTRA_RULES_ENV}: native rules are the bundled rules only; "
            "score extra rules as candidates"
        )


def _prepare(store: Store, identity: Identity) -> bool:
    meta = store.read_meta()
    if meta is None:
        if store.root.exists() and any(
            item.name != _BUILD_LOCK for item in store.root.iterdir()
        ):
            raise StoreError(f"not a scorer store and not empty: {store.root}")
        store.root.mkdir(parents=True, exist_ok=True)
        return False
    if meta.get("identity") == asdict(identity):
        return False
    store.reset()
    return True


def _analyse_in_parallel(
    store: Store,
    pending: tuple[Path, ...],
    analyse: Callable[[Path], SnapshotRecord],
    workers: int,
) -> None:
    failures: dict[Path, Exception] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        mp_context=get_context("spawn"),
        initializer=configure_logging,
        initargs=(0,),
    ) as pool:
        futures: dict[Future[SnapshotRecord], Path] = {
            pool.submit(analyse, path): path for path in pending
        }
        for future in as_completed(futures):
            try:
                store.write_snapshot(future.result())
            except Exception as exc:  # noqa: BLE001 - report the earliest after storing the rest
                failures[futures[future]] = exc
    if failures:
        first = next(path for path in pending if path in failures)
        raise StoreError(
            f"{len(failures)} snapshot(s) failed; first: {first}: {failures[first]}"
        ) from failures[first]


def _analyse_snapshot(
    path: Path, *, config: Config, store_root: Path
) -> SnapshotRecord:
    """Analyse one snapshot with scb-check and store its Python contents."""
    store = Store(store_root)
    with checked_native_scans(store.canary_dir):
        result = analyze(path, config, include_all=True)
    ensure_files_parsed(result, path)
    lines_by_rule: defaultdict[Path, defaultdict[str, set[int]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for hit in result.flags.findings.ast_grep_hits:
        lines_by_rule[hit.file][hit.rule_id].update(
            range(hit.line, hit.end_line + 1)
        )
    files = []
    for module in sorted(
        result.project.modules, key=lambda item: str(item.file)
    ):
        if module.language is not Language.PYTHON:
            continue
        data = module.file.read_bytes()
        content_id = hashlib.sha256(data).hexdigest() + module.file.suffix
        _store_content(
            store,
            content_id,
            data,
            module.sloc_lines,
            lines_by_rule[module.file],
        )
        files.append((_relative(module.file, path), content_id))
    return SnapshotRecord(
        path=path,
        total_loc=sum(loc for _, loc in result.flags.lines.total_loc_by_file),
        files=tuple(files),
    )


def _store_content(
    store: Store,
    content_id: str,
    data: bytes,
    sloc: frozenset[int],
    rule_lines: Mapping[str, set[int]],
) -> None:
    if not store.content_path(content_id).is_file():
        write_bytes(store.content_path(content_id), data)
    if not store.native_file(content_id).is_file():
        covered = {
            rule: sorted(lines & sloc) for rule, lines in rule_lines.items()
        }
        write_json(
            store.native_file(content_id),
            {
                "sloc": sorted(sloc),
                "rules": {
                    rule: lines for rule, lines in covered.items() if lines
                },
            },
        )


def _relative(file: Path, root: Path) -> str:
    try:
        return file.relative_to(root).as_posix()
    except ValueError:
        return file.as_posix()


def load_corpus(store_dir: Path, *, unlock: bool = False) -> Corpus:
    """Load a built store, refusing one that is stale or incomplete.

    A locked store is refused unless `unlock` is set; only the final
    evaluation passes it.
    """
    store = Store(store_dir)
    meta = store.read_meta()
    if meta is None:
        raise StoreError(f"no scorer store at {store.root}; run build first")
    if meta.get("locked") and not unlock:
        raise StoreLockedError(
            f"store at {store.root} is locked: it is read only by the final "
            "evaluation"
        )
    if unlock and SPENT_KEY in meta:
        raise StoreSpentError(_spent_message(store, meta[SPENT_KEY]))
    _refuse_extra_rules()
    config_path = Path(str(meta["config"]))
    identity = current_identity(load_config(config_path, Path.cwd()))
    if meta.get("identity") != asdict(identity):
        raise StoreError(
            f"store at {store.root} is stale (configuration, native rules or "
            "tool versions changed); run build again"
        )
    manifest_paths = meta["manifests"]
    if not isinstance(manifest_paths, list):
        raise StoreError(f"malformed store metadata at {store.root}")
    manifests = load_manifests(
        tuple(Path(str(path)) for path in manifest_paths)
    )
    snapshots = {}
    for path in _snapshot_paths(manifests):
        if not store.has_snapshot(path):
            raise StoreError(f"snapshot not in store: {path}; run build again")
        snapshots[path] = store.read_snapshot(path)
    content_ids = sorted(
        {cid for record in snapshots.values() for _, cid in record.files}
    )
    return Corpus(
        store=store,
        identity=identity,
        manifests=manifests,
        native_rule_ids=native_rule_ids(),
        snapshots=MappingProxyType(snapshots),
        contents=MappingProxyType(
            {cid: store.read_content(cid) for cid in content_ids}
        ),
        role=None if meta.get("role") is None else str(meta["role"]),
        unlocked=unlock,
    )


def store_spent(store_dir: Path) -> bool:
    """Whether a final evaluation has claimed the store."""
    return SPENT_KEY in (Store(store_dir).read_meta() or {})


def claim_for_final(
    store_dirs: Iterable[Path], record: Mapping[str, str]
) -> None:
    """Mark stores as scored by a final evaluation, before it scores them.

    Raises `StoreSpentError` when any store already carries the mark, so no
    later final evaluation can open them, whatever its state directory. The
    check and the mark happen under one lock per store.
    """
    stores = [Store(path) for path in store_dirs]
    with ExitStack() as stack:
        for store in stores:
            handle = stack.enter_context((store.root / _FINAL_LOCK).open("a"))
            fcntl.flock(handle, fcntl.LOCK_EX)
        metas = [store.read_meta() for store in stores]
        for store, meta in zip(stores, metas, strict=True):
            if meta is None:
                raise StoreError(f"no scorer store at {store.root}")
            if SPENT_KEY in meta:
                raise StoreSpentError(_spent_message(store, meta[SPENT_KEY]))
        for store, meta in zip(stores, metas, strict=True):
            store.write_meta({**(meta or {}), SPENT_KEY: dict(record)})


def _spent_message(store: Store, record: object) -> str:
    return (
        f"store at {store.root} was already scored by a final evaluation "
        f"({record}); it can never be scored again"
    )


def _snapshot_paths(manifests: Iterable[Manifest]) -> tuple[Path, ...]:
    return tuple(
        dict.fromkeys(
            path
            for manifest in manifests
            for series in manifest.series
            for path in series.paths
            if path is not None
        )
    )
