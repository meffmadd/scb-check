"""Scan candidate rule files over the content store, once per distinct content.

Results are stored by the SHA-256 of the rule file's bytes, so scoring the
same rule again, or combining stored rules, needs no new scan; a later build
that adds contents only scans those.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from autoresearch.scorer.astgrep import CANARY_ID
from autoresearch.scorer.astgrep import scan
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.store import StoreError
from autoresearch.scorer.store import write_json


def candidate_lines(
    corpus: Corpus, rule_file: Path, content_ids: Iterable[str]
) -> Mapping[str, frozenset[int]]:
    """SLOC lines the rules in `rule_file` cover, per content id (empty omitted).

    Contents not yet scanned for this rule content are scanned with one
    ast-grep invocation; a failed scan raises instead of matching nothing.
    """
    text = rule_file.read_text(encoding="utf-8")
    if CANARY_ID in text:
        raise ValueError(f"{rule_file}: rule id {CANARY_ID!r} is reserved")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    cache_file = corpus.store.candidates_dir / f"{digest}.json"
    scanned: set[str] = set()
    lines: dict[str, frozenset[int]] = {}
    if cache_file.is_file():
        data = json.loads(cache_file.read_text("utf-8"))
        scanned = set(data["scanned"])
        lines = {cid: frozenset(found) for cid, found in data["lines"].items()}
    wanted = set(content_ids)
    if missing := sorted(wanted - scanned):
        lines |= _scan(corpus, text, missing)
        scanned |= set(missing)
        write_json(
            cache_file,
            {
                "rule_file": str(rule_file.resolve()),
                "scanned": sorted(scanned),
                "lines": {cid: sorted(found) for cid, found in lines.items()},
            },
        )
    return MappingProxyType(
        {cid: found for cid, found in lines.items() if cid in wanted}
    )


def _scan(
    corpus: Corpus, text: str, content_ids: list[str]
) -> dict[str, frozenset[int]]:
    store = corpus.store
    paths = tuple(store.content_path(cid) for cid in content_ids)
    # ast-grep skips a missing path and still exits 0, which would cache the
    # content as scanned without lines.
    if missing := [path for path in paths if not path.is_file()]:
        raise StoreError(
            f"{len(missing)} content copies missing from {store.contents_dir} "
            f"(first: {missing[0].name}); delete the store and build again"
        )
    hits = scan(text, paths, store.canary_dir)
    wanted = set(content_ids)
    covered: defaultdict[str, set[int]] = defaultdict(set)
    for hit in hits:
        if (cid := hit.file.name) in wanted:
            covered[cid].update(range(hit.line, hit.end_line + 1))
    return {
        cid: found
        for cid, lines in covered.items()
        if (found := frozenset(lines & corpus.contents[cid].sloc))
    }
