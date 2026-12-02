"""What a state's verdicts depend on, as digests: thresholds, split and role stores.

Every ledger record carries the binding of the run that wrote it. A round or
the final evaluation refuses to run when the current binding differs from
the one in the state's first record, so thresholds, data roles and stores
cannot change in the middle of an experiment.

A role store's digest covers its metadata (identity, role, lock; not the
final evaluation's mark), its generated manifests and every snapshot record
(analysed files and their content ids). Computing it reads those files only;
it opens no store and scores nothing, so locked stores are included.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from autoresearch.scorer.roles import ROLES
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.settings import Settings
from autoresearch.scorer.store import SPENT_KEY
from autoresearch.scorer.store import Store

KEYS = ("config_sha256", "split_sha256", "stores_sha256")


class BindingError(ValueError):
    """Raised when thresholds, split or stores differ from the state's first record."""


def store_digest(store_dir: Path) -> str:
    """Digest of a role store's metadata, manifests and snapshot records."""
    store = Store(store_dir)
    meta = store.read_meta()
    if meta is None:
        raise BindingError(f"no scorer store at {store.root}")
    digest = hashlib.sha256()
    kept = {key: value for key, value in meta.items() if key != SPENT_KEY}
    digest.update(json.dumps(kept, sort_keys=True).encode("utf-8") + b"\0")
    manifests = meta.get("manifests")
    if not isinstance(manifests, list):
        raise BindingError(f"malformed store metadata at {store.root}")
    for manifest in manifests:
        digest.update(Path(str(manifest)).read_bytes() + b"\0")
    snapshots = store.root / "snapshots"
    for record in sorted(snapshots.glob("*.json")):
        digest.update(record.name.encode("utf-8") + b"\0")
        digest.update(record.read_bytes() + b"\0")
    return digest.hexdigest()


def current_binding(
    layout: DataLayout, settings: Settings, split_file: Path
) -> dict[str, Any]:
    """The binding of a run over `layout` with `settings` and `split_file`."""
    return {
        "config_sha256": settings.sha256,
        "split_sha256": hashlib.sha256(split_file.read_bytes()).hexdigest(),
        "stores_sha256": {
            role: store_digest(layout.store(role)) for role in ROLES
        },
    }


def require_binding(
    records: tuple[Mapping[str, Any], ...], binding: Mapping[str, Any]
) -> None:
    """Raise `BindingError` unless `binding` matches the first record's."""
    if not records:
        return
    first = records[0]
    if missing := [key for key in KEYS if key not in first]:
        raise BindingError(
            f"the ledger's first record has no {', '.join(missing)}; it was "
            "written before runs were bound to their data; use a new state"
        )
    differ = []
    for key in KEYS:
        old, new = first[key], binding[key]
        if isinstance(new, Mapping):
            differ.extend(
                f"{key} ({role})"
                for role in sorted(set(old) | set(new))
                if old.get(role) != new.get(role)
            )
        elif old != new:
            differ.append(key)
    if differ:
        raise BindingError(
            "this state was started with other data or thresholds; changed: "
            f"{', '.join(differ)}. Restore them or use a new state"
        )
