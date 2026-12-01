"""The locality gate (#42): cut each match out of its file, scan it alone, require it back.

A rule is local when its matches can be decided from a small piece of the
file. The gate checks that by behaviour, not by banning ast-grep keywords.
For every content of a store, it scans the whole file (the whole-file
matches), then scans the content's fragments, each on its own, and compares
matches by rule id, first line and last line:

- *survival*: whole-file matches found again in their own fragment, divided
  by whole-file matches;
- *extra*: matches the fragments have and the whole-file scan has not,
  divided by whole-file matches.

It passes when survival is at least `min_survival` and extra at most
`max_extra`. A rule without any whole-file match passes (it fails `support`).
At level `file` the gate is not applied.

**Level `function`.** A file's units are its outermost functions
(decorators included; a method is its own unit, not its class) and, outside
them, pieces that hold no function: every statement in the module or in a
class body (comments included), every class header (decorators to the
colon, wherever the class sits) and every class without a method. A
statement that holds a function (a module-level `if`, `try` or `with`
around definitions) is no unit: its header lines (`if ...:`, `else:`,
`except ...:`, each `case ...:` of a `match`) are units, and so are the
statements of its blocks; one
that holds classes but no function is a unit, and its parts are too. A unit's fragment is the file with every line
blanked except the unit's lines and the header lines of the classes around
it, so line numbers stay the same. A match's unit is the outermost function
holding it, else the smallest unit holding it. So no match can compare two
functions and survive: a match that spans a function other than its own
unit (a class with methods, a block of definitions, the whole module) has
no unit. A match on the header of a class outside any function never sees
the class body; a class defined inside a function has no header unit, its
unit is the function, body included. Every unit of every file is scanned
for the extra share.

A content that ast-grep does not read whole has no units at either level:
one that is not valid UTF-8 (ast-grep skips it; scb-check keeps it, read
with replacement characters); nor has one whose tree-sitter-python tree
has an error (scb-check leaves most of those out of a store, but it keeps
a file whose line breaks are lone carriage returns, which it reads as
universal newlines and tree-sitter does not). None of such a
content's matches survives and it adds no fragment, so a rule cannot pass
by matching mostly in such files.

**Level `line`.** A fragment is a window of the file's lines (at most
`max_match_lines`, starting and ending on a non-blank line, none of them
a line of a string that spans several lines, such as a docstring) with their common indentation
removed, so that an indented statement parses; fragment
lines map back to file lines. A match's fragment is its own lines; a match
longer than `max_match_lines` does not survive. Every window of every file
is scanned for the extra share. Out of context, a lone `elif`, `else` or
`except` clause, or a line from the middle of a multi-line expression,
parses into error nodes: rules that match the clause itself do not survive,
while patterns inside the line (a comparison in an `elif` condition) still
match.

Fragments depend only on the content, so they are written once per store,
under `locality/`, named by the SHA-256 of their bytes, and shared by every
rule; identical fragments are scanned once per rule. The cache folder is
keyed by `FRAGMENT_FORMAT`, the level, `max_match_lines` and the versions
of tree-sitter, tree-sitter-python and ast-grep, so other versions never
reuse fragments cut by these.
"""

from __future__ import annotations

import hashlib
import json
import textwrap
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any

import tree_sitter_python
from tree_sitter import Language
from tree_sitter import Node
from tree_sitter import Parser

from autoresearch.scorer.astgrep import AstGrepUnavailableError
from autoresearch.scorer.astgrep import require_ast_grep
from autoresearch.scorer.astgrep import scan
from autoresearch.scorer.settings import Locality
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.store import write_bytes
from autoresearch.scorer.store import write_json

FUNCTION = "function"
LINE = "line"
# Bump when the fragments of a level change, so cached ones are not reused.
FRAGMENT_FORMAT = 10
_PARSER = Parser(Language(tree_sitter_python.language()))
# The packages whose versions key the fragment cache.
_CUTTERS = ("tree-sitter", "tree-sitter-python", "ast-grep-cli")
_FUNCTION = "function_definition"
_CLASS = "class_definition"
_DECORATED = "decorated_definition"

type Match = tuple[str, int, int]
"""Rule id, first line and last line (1-based) of one match."""


@dataclass(frozen=True, slots=True)
class Unit:
    """One fragment of a content and the file lines it stands for.

    `kind` is `function`, `statement`, `header` or `window`. `first` and
    `last` bound the unit's own lines; `anchor` is the line of the `class`
    keyword of a class header (else `first`); a fragment line plus `offset`
    is the file line; `fragment` names the fragment's bytes. `cuts` are
    the (line, column) points where the node the gate cut down to this
    header starts: a class, its decorated definition, or a block statement.
    """

    kind: str
    first: int
    last: int
    anchor: int
    offset: int
    fragment: str
    cuts: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class FileUnits:
    """The units of one content, and whether its syntax tree had no error."""

    parsed: bool
    units: tuple[Unit, ...]


def measure_locality(
    corpus: Corpus, rule_file: Path, locality: Locality
) -> dict[str, Any]:
    """The `locality` gate's values and outcome for one rule on `corpus`.

    A rule that makes ast-grep fail on its fragments (while ast-grep itself
    works) fails the gate; a broken ast-grep raises.
    """
    corpus.require_candidate_scans()
    text = rule_file.read_text("utf-8")
    ids = sorted(corpus.contents)
    units = {cid: content_units(corpus, cid, locality) for cid in ids}
    try:
        whole = _whole_matches(corpus, text, ids)
        found = _fragment_matches(
            corpus, _cache_dir(corpus, locality), text, units
        )
    except AstGrepUnavailableError:
        require_ast_grep(corpus.store.canary_dir)
        return {
            **_values(locality, total=0, survived=0, extra=0),
            "error": "ast-grep failed on the rule's fragments",
            "pass": False,
        }
    total = sum(len(matches) for matches in whole.values())
    survived = 0
    for cid, matches in whole.items():
        finder = UnitFinder(units[cid], locality)
        survived += sum(
            1
            for match in matches
            if (index := finder.unit_of(match)) is not None
            and match in found[cid][index]
        )
    extra = sum(
        len(frozenset().union(*found[cid]) - whole.get(cid, frozenset()))
        for cid in ids
    )
    values = _values(locality, total=total, survived=survived, extra=extra)
    values["unusable_contents"] = sum(1 for cid in ids if not units[cid].parsed)
    values["unusable_matches"] = sum(
        len(whole.get(cid, ())) for cid in ids if not units[cid].parsed
    )
    values["pass"] = total == 0 or (
        survived >= locality.min_survival * total
        and extra <= locality.max_extra * total
    )
    return values


def _values(
    locality: Locality, *, total: int, survived: int, extra: int
) -> dict[str, Any]:
    return {
        "level": locality.level,
        "matches": total,
        "survived": survived,
        "extra": extra,
        "survival": survived / total if total else None,
        "extra_share": extra / total if total else None,
        "min_survival": locality.min_survival,
        "max_extra": locality.max_extra,
        "max_match_lines": locality.max_match_lines,
    }


class UnitFinder:
    """Finds the unit of a match in one content, in time linear in its units.

    At level `line` a match's unit is the window of exactly its lines. At
    level `function` it is the function unit holding it, else the smallest
    unit holding it (a statement before a header of the same size); units
    other than functions never hold a function, so no unit lets a match
    compare two functions.
    """

    def __init__(self, units: FileUnits, locality: Locality) -> None:
        """Index the units of one content."""
        self.locality = locality
        self.units = units.units
        self.windows: dict[tuple[int, int], int] = {}
        # Every line, with the units covering it (nesting is shallow).
        self.covering: dict[int, list[int]] = {}
        for index, unit in enumerate(units.units):
            if locality.level == LINE:
                self.windows.setdefault((unit.first, unit.last), index)
                continue
            for line in range(unit.first, unit.last + 1):
                self.covering.setdefault(line, []).append(index)

    def unit_of(self, match: Match) -> int | None:
        """Index of the unit whose fragment must hold `match`, or `None`."""
        _, first, last = match
        if self.locality.level == LINE:
            if last - first + 1 > self.locality.max_match_lines:
                return None
            return self.windows.get((first, last))
        found = [
            index
            for index in self.covering.get(first, ())
            if last <= self.units[index].last
        ]
        if function := [i for i in found if self.units[i].kind == "function"]:
            return function[0]
        return min(
            found,
            key=lambda i: (
                self.units[i].last - self.units[i].first,
                self.units[i].kind == "header",
            ),
            default=None,
        )


def usable(data: bytes) -> bool:
    """Whether ast-grep reads the content whole.

    ast-grep skips a file that is not valid UTF-8 (scb-check reads it with
    replacement characters and keeps it), so the whole-file scan has no
    match there while fragments avoiding the bad bytes would. A carriage
    return without a line feed needs no check: inside a comment or string
    ast-grep's lines are the gate's (both count line feeds), and as a line
    break it gives the tree an error, so the content has no units anyway.
    """
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def function_units(data: bytes) -> tuple[FileUnits, dict[str, bytes]]:
    """The units of one content at level `function`, and their fragments."""
    root = _PARSER.parse(data).root_node
    if root.has_error:
        return FileUnits(parsed=False, units=()), {}
    builder = _Units(data.split(b"\n"))
    for function in _outermost_functions(root):
        wrapper = _wrapper(function)
        builder.add("function", _rows(wrapper), _enclosing_headers(wrapper))
    builder.visit(root.named_children, frozenset())
    units = sorted(
        builder.units, key=lambda unit: (unit.first, unit.last, unit.kind)
    )
    return FileUnits(parsed=True, units=tuple(units)), builder.fragments


class _Units:
    """Collects the units of one content outside its functions."""

    def __init__(self, lines: list[bytes]) -> None:
        self.lines = lines
        self.units: list[Unit] = []
        self.fragments: dict[str, bytes] = {}

    def add(
        self,
        kind: str,
        rows: tuple[int, int],
        headers: frozenset[int],
        anchor: int = 0,
    ) -> None:
        """A unit of `rows`, masked in place with the class `headers` kept."""
        first, last = rows
        keep = headers | frozenset(range(first, last + 1))
        fragment = b"\n".join(
            line if number in keep else b""
            for number, line in enumerate(self.lines[:last], start=1)
        )
        digest = _digest(fragment)
        self.fragments[digest] = fragment
        anchor = anchor or first
        cuts = (
            tuple(
                (row, _indent(self.lines[row - 1]))
                for row in sorted({first, anchor})
            )
            if kind == "header"
            else ()
        )
        self.units.append(Unit(kind, first, last, anchor, 0, digest, cuts))

    def visit(self, children: list[Node], headers: frozenset[int]) -> None:
        """Statements of the module, a class body or a block."""
        for node in children:
            inner = _definition(node)
            if inner.type == _FUNCTION:
                continue
            if inner.type == _CLASS:
                self.klass(node, inner, headers)
            elif _holds(node, _FUNCTION) or node.type == "case_clause":
                # A `case` clause cut out alone misparses: cut it like a
                # block statement, into its header and its statements.
                self.compound(node, headers)
            elif _holds(node, _CLASS):
                # A block of classes stays a unit, and the classes in it get
                # their header units like any other class.
                self.add("statement", _rows(node), headers)
                self.compound(node, headers)
            else:
                self.add("statement", _rows(node), headers)

    def klass(self, node: Node, inner: Node, headers: frozenset[int]) -> None:
        """A class: its header, itself if it has no method, its body."""
        own = _header_rows(node, inner)
        self.add(
            "header", (min(own), max(own)), headers, inner.start_point.row + 1
        )
        if not _holds(inner, _FUNCTION):
            self.add("statement", _rows(node), headers)
        body = inner.child_by_field_name("body")
        if body is not None:
            self.visit(body.named_children, headers | own)

    def compound(self, node: Node, headers: frozenset[int]) -> None:
        """A statement holding definitions: its header lines and its blocks."""
        blocks = [child for child in node.children if child.type == "block"]
        first = node.start_point.row + 1
        last = blocks[0].start_point.row if blocks else first
        self.add("header", (first, max(first, last)), headers)
        for child in node.named_children:
            if child.type == "block":
                self.visit(child.named_children, headers)
            elif child.type == "comment":
                self.add("statement", _rows(child), headers)
            elif any(part.type == "block" for part in child.children):
                self.compound(child, headers)


def line_units(
    data: bytes, max_match_lines: int
) -> tuple[FileUnits, dict[str, bytes]]:
    """The windows of one content at level `line`, and their fragments.

    A line inside a string that spans several lines (a docstring, a SQL
    text) is text, not code: no window holds it.
    """
    root = _PARSER.parse(data).root_node
    if root.has_error:
        return FileUnits(parsed=False, units=()), {}
    lines = data.split(b"\n")
    text = _string_rows(root, lines)
    filled = [
        number
        for number, line in enumerate(lines, 1)
        if line.strip() and number not in text
    ]
    nonblank = frozenset(filled)
    units = []
    fragments: dict[str, bytes] = {}
    for first in filled:
        for last in range(first, first + max_match_lines):
            if last not in nonblank:
                continue
            fragment = _dedent(lines[first - 1 : last])
            digest = _digest(fragment)
            fragments[digest] = fragment
            units.append(Unit("window", first, last, first, first - 1, digest))
    return FileUnits(parsed=True, units=tuple(units)), fragments


def content_units(corpus: Corpus, cid: str, locality: Locality) -> FileUnits:
    """The units of one stored content, written to the store's cache once."""
    cache = _cache_dir(corpus, locality)
    index = cache / "index" / f"{cid}.json"
    if index.is_file():
        data = json.loads(index.read_text("utf-8"))
        cached = FileUnits(
            parsed=data["parsed"],
            units=tuple(
                Unit(
                    kind=row[0],
                    first=row[1],
                    last=row[2],
                    anchor=row[3],
                    offset=row[4],
                    fragment=row[5],
                    cuts=tuple((line, column) for line, column in row[6]),
                )
                for row in data["units"]
            ),
        )
        # ast-grep skips a missing file silently, which would read as a
        # fragment without matches: rebuild instead.
        if all(
            _fragment_path(cache, unit.fragment).is_file()
            for unit in cached.units
        ):
            return cached
    source = corpus.store.content_path(cid).read_bytes()
    if not usable(source):
        units, fragments = FileUnits(parsed=False, units=()), {}
    elif locality.level == LINE:
        units, fragments = line_units(source, locality.max_match_lines)
    else:
        units, fragments = function_units(source)
    for digest, fragment in fragments.items():
        path = _fragment_path(cache, digest)
        if not path.is_file():
            write_bytes(path, fragment)
    write_json(
        index,
        {
            "parsed": units.parsed,
            "units": [
                [
                    u.kind,
                    u.first,
                    u.last,
                    u.anchor,
                    u.offset,
                    u.fragment,
                    [list(cut) for cut in u.cuts],
                ]
                for u in units.units
            ],
        },
    )
    return units


def parser_versions() -> dict[str, str]:
    """Versions of what cuts the fragments and of what scans them."""
    return {name: version(name) for name in _CUTTERS}


def _cache_dir(corpus: Corpus, locality: Locality) -> Path:
    """The cache of one level, keyed by everything its fragments depend on."""
    key = json.dumps(
        {
            "format": FRAGMENT_FORMAT,
            "level": locality.level,
            "max_match_lines": locality.max_match_lines
            if locality.level == LINE
            else None,
            "versions": parser_versions(),
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return corpus.store.root / "locality" / f"{locality.level}-{digest}"


def _fragment_path(cache: Path, digest: str) -> Path:
    """Where a fragment lives: sharded by the first two hex digits."""
    return cache / "fragments" / digest[:2] / f"{digest}.py"


def _whole_matches(
    corpus: Corpus, text: str, ids: list[str]
) -> dict[str, frozenset[Match]]:
    """Matches of the rule on every whole content, by content id."""
    paths = tuple(corpus.store.content_path(cid) for cid in ids)
    found: dict[str, set[Match]] = {}
    for hit in scan(text, paths, corpus.store.canary_dir):
        found.setdefault(hit.file.name, set()).add(
            (hit.rule_id, hit.line, hit.end_line)
        )
    return {cid: frozenset(matches) for cid, matches in found.items()}


def _fragment_matches(
    corpus: Corpus, cache: Path, text: str, units: Mapping[str, FileUnits]
) -> dict[str, list[frozenset[Match]]]:
    """Per content and unit, the matches its fragment has inside the unit's lines."""
    digests = sorted(
        {unit.fragment for item in units.values() for unit in item.units}
    )
    by_fragment: dict[str, set[tuple[str, int, int, int]]] = {}
    if digests:
        paths = tuple(_fragment_path(cache, d) for d in digests)
        for hit in scan(text, paths, corpus.store.canary_dir):
            by_fragment.setdefault(hit.file.stem, set()).add(
                (hit.rule_id, hit.line, hit.end_line, hit.col)
            )
    return {
        cid: [
            frozenset(
                (rule, line + unit.offset, end + unit.offset)
                for rule, line, end, column in by_fragment.get(
                    unit.fragment, ()
                )
                if unit.first <= line + unit.offset
                and end + unit.offset <= unit.last
                and not _is_cut(unit, line + unit.offset, column, end)
            )
            for unit in item.units
        ]
        for cid, item in units.items()
    }


def _is_cut(unit: Unit, line: int, column: int, end: int) -> bool:
    """Whether a header fragment's match is the node the gate cut down.

    A class cut to its header has no body, so a rule on the class node
    ("an exception class without methods") matches every header; such a
    match is the gate's own artefact, not context the rule reads.
    """
    return end + unit.offset == unit.last and (line, column) in unit.cuts


def _outermost_functions(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == _FUNCTION:
            yield node
        else:
            stack.extend(node.children)


def _string_rows(root: Node, lines: list[bytes]) -> frozenset[int]:
    """Lines (1-based) of strings that span several lines, code lines aside.

    A line where such a string opens belongs to it when the string is all
    the line starts with (a docstring); an assignment that opens one stays a
    code line.
    """
    rows: set[int] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "string" and node.end_point.row > node.start_point.row:
            first, last = _rows(node)
            opens = node.start_point.column == _indent(lines[first - 1])
            rows.update(range(first if opens else first + 1, last + 1))
        else:
            stack.extend(node.children)
    return frozenset(rows)


def _holds(node: Node, kind: str) -> bool:
    """Whether a node of `kind` lies anywhere inside `node`."""
    stack = list(node.children)
    while stack:
        child = stack.pop()
        if child.type == kind:
            return True
        stack.extend(child.children)
    return False


def _wrapper(node: Node) -> Node:
    """The decorated definition around `node`, or `node` itself."""
    parent = node.parent
    return parent if parent is not None and parent.type == _DECORATED else node


def _definition(node: Node) -> Node:
    """The definition inside a decorated definition, or `node` itself."""
    if node.type == _DECORATED:
        inner = node.child_by_field_name("definition")
        if inner is not None:
            return inner
    return node


def _rows(node: Node) -> tuple[int, int]:
    return node.start_point.row + 1, node.end_point.row + 1


def _header_rows(wrapper: Node, inner: Node) -> frozenset[int]:
    """Lines from a class's first decorator to the colon of its header."""
    colon = next(
        (child for child in inner.children if child.type == ":"), inner
    )
    return frozenset(
        range(wrapper.start_point.row + 1, colon.end_point.row + 2)
    )


def _enclosing_headers(node: Node) -> frozenset[int]:
    rows: frozenset[int] = frozenset()
    parent = node.parent
    while parent is not None:
        if parent.type == _CLASS:
            rows |= _header_rows(_wrapper(parent), parent)
        parent = parent.parent
    return rows


def _indent(line: bytes) -> int:
    return len(line) - len(line.lstrip(b" \t\f"))


def _dedent(lines: list[bytes]) -> bytes:
    text = b"\n".join(lines).decode("utf-8", "surrogateescape")
    return textwrap.dedent(text).encode("utf-8", "surrogateescape")


def _digest(fragment: bytes) -> str:
    return hashlib.sha256(fragment).hexdigest()
