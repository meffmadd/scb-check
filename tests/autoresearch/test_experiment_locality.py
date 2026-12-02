"""The locality gate (#42), with the real ast-grep on small stores built here.

The rules are reduced versions of the two families the first proposer run
accepted (a copy of a node in an earlier function; a pattern after the n-th
definition of a module) and of rules that are local in one sense but not the
other. Native rules do not matter here, so the pipeline's scan is faked;
every candidate scan uses the real binary.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from experiment_support import Experiment
from experiment_support import Run
from experiment_support import build_experiment
from experiment_support import write_settings
from scorer_support import Bench
from scorer_support import FakeSg

from autoresearch.scorer.locality import FileUnits
from autoresearch.scorer.locality import Unit
from autoresearch.scorer.locality import UnitFinder
from autoresearch.scorer.locality import measure_locality
from autoresearch.scorer.settings import Locality
from autoresearch.scorer.state import ExperimentState
from autoresearch.scorer.store import Corpus
from autoresearch.scorer.store import build
from autoresearch.scorer.store import load_corpus

FUNCTION = Locality("function", 0.95, 0.05, 1)
LINE = Locality("line", 0.95, 0.05, 1)

APP = '''"""An agent-written module."""

import os


def load(path):
    if path is None:
        raise ValueError("a path is required here")
    items = []
    items.append(path)
    items.append(path.upper())
    return items


def save(path, data):
    if path is None:
        raise ValueError("a path is required here")
    print(data == None)
    return str(data)


class Store:
    def __init__(self, root):
        self.root = root

    def helper(self, value):
        return value + 1

    def size(self):
        return len(self.root)


def main():
    load("a")
    save("a", None)
    value = os.getpid()
    if value == None:
        pass
    elif value == None: pass
    else: pass
    try:
        main()
    except ValueError: pass
    return str(value)
'''

COPY_IN_EARLIER_FUNCTION = r"""
id: auto-copied-literal
language: python
severity: info
message: A string copied from an earlier function drifts; name it once.
rule:
  kind: string
  pattern: $S
  regex: "^[\"'][^\"']{12,}[\"']$"
  inside:
    kind: function_definition
    stopBy: end
    follows:
      stopBy: end
      any: [{kind: function_definition}, {kind: decorated_definition}]
      has: {stopBy: end, pattern: $S}
"""

AFTER_NTH_DEFINITION = """
id: auto-late-str
language: python
severity: info
message: A late str() coercion in a large module; convert once.
rule:
  pattern: str($X)
  inside:
    stopBy: end
    any: [{kind: function_definition}, {kind: class_definition}, {kind: decorated_definition}]
    inside: {kind: module}
    nthChild:
      position: n+2
      ofRule: {any: [{kind: function_definition}, {kind: class_definition}, {kind: decorated_definition}]}
"""

PLAIN = """
id: auto-none-equality
language: python
severity: info
message: Compare with None by identity.
rule:
  pattern: $A == None
"""

FOLLOWS_SIBLING = r"""
id: auto-append-run
language: python
severity: info
message: Consecutive appends; extend once.
rule:
  kind: expression_statement
  has: {kind: call, has: {kind: attribute, regex: '\.append$'}}
  follows:
    kind: expression_statement
    has: {kind: call, has: {kind: attribute, regex: '\.append$'}}
"""

METHOD_WITHOUT_SELF = """
id: auto-method-without-self
language: python
severity: info
message: A method that never uses self; make it a function.
rule:
  kind: function_definition
  inside: {kind: block, inside: {kind: class_definition}}
  has:
    field: parameters
    has: {kind: identifier, nthChild: 1, regex: '^self$'}
  not:
    has: {field: body, has: {stopBy: end, kind: identifier, regex: '^self$'}}
"""

NEVER_CALLED = """
id: auto-never-called
language: python
severity: info
message: A function nothing in the module calls.
rule:
  kind: identifier
  pattern: $F
  inside: {field: name, kind: function_definition}
  not:
    inside:
      kind: module
      stopBy: end
      has: {stopBy: end, kind: call, has: {field: function, pattern: $F}}
"""

BIG_CLASS_NAME = """
id: auto-big-class-name
language: python
severity: info
message: The name of a class with three or more members.
rule:
  kind: identifier
  inside:
    field: name
    kind: class_definition
    has: {field: body, has: {nthChild: 3}}
"""

WHOLE_MODULE = """
id: auto-module-with-class
language: python
severity: info
message: A module that holds a class.
rule:
  kind: module
  has: {kind: class_definition}
"""

GUARD_RAISE = """
id: auto-guard-raise
language: python
severity: info
message: A guard that raises; validate at the boundary.
rule:
  kind: if_statement
  has: {kind: block, has: {kind: raise_statement}}
"""

NO_MATCH = """
id: auto-nothing
language: python
severity: info
message: Matches nothing here.
rule:
  pattern: never_called_anywhere($$$A)
"""


def _clause(kind: str) -> str:
    return f"""
id: auto-lone-{kind.replace("_", "-")}
language: python
severity: info
message: A one-line {kind}.
rule:
  kind: {kind}
"""


@pytest.fixture
def store_of(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Corpus]:
    """A validation store holding the given files, one snapshot."""
    monkeypatch.delenv("SCB_CHECK_EXTRA_SLOP_RULES", raising=False)
    monkeypatch.setattr("scb_check.pipeline.run_sg", FakeSg())

    def make(**files: str | bytes) -> Corpus:
        snapshot = bench.snapshot("s1", {f"{k}.py": "" for k in files})
        for name, data in files.items():
            path = bench.root / snapshot / f"{name}.py"
            if isinstance(data, bytes):
                path.write_bytes(data)
            else:
                path.write_text(data, encoding="utf-8")
        manifest = bench.manifest("m", ["1"], {"p": {"1": snapshot}})
        build(bench.store, (manifest,), bench.config, jobs=1, role="validation")
        return load_corpus(bench.store)

    return make


@pytest.fixture
def gate(
    store_of: Callable[..., Corpus], tmp_path: Path
) -> Callable[[str, Locality], dict[str, Any]]:
    """The gate's values for a rule text on the store of `APP`."""
    corpus = store_of(app=APP)

    def measure(rule: str, locality: Locality) -> dict[str, Any]:
        path = tmp_path / "rule.yml"
        path.write_text(rule.lstrip(), encoding="utf-8")
        return measure_locality(corpus, path, locality)

    return measure


@pytest.mark.parametrize(
    "rule", [COPY_IN_EARLIER_FUNCTION, AFTER_NTH_DEFINITION]
)
@pytest.mark.parametrize("locality", [FUNCTION, LINE])
def test_both_accepted_families_fail_at_function_and_line(
    gate: Callable[[str, Locality], dict[str, Any]],
    rule: str,
    locality: Locality,
) -> None:
    """A copy of an earlier function's node and a late-module pattern fail."""
    result = gate(rule, locality)

    assert result["matches"] > 0
    assert result["survived"] == 0
    assert result["pass"] is False


@pytest.mark.parametrize("locality", [FUNCTION, LINE])
def test_a_plain_one_statement_rule_passes(
    gate: Callable[[str, Locality], dict[str, Any]], locality: Locality
) -> None:
    """A pattern on one statement survives, also in an `if` or `elif` line."""
    result = gate(PLAIN, locality)

    assert result["matches"] == 3
    assert (result["survival"], result["extra"]) == (1.0, 0)
    assert result["pass"] is True


def test_a_rule_on_the_neighbouring_statement_passes_function_fails_line(
    gate: Callable[[str, Locality], dict[str, Any]],
) -> None:
    """A rule that reads the previous statement is local to its function only."""
    function = gate(FOLLOWS_SIBLING, FUNCTION)
    line = gate(FOLLOWS_SIBLING, LINE)

    assert (function["matches"], function["survived"]) == (1, 1)
    assert function["pass"] is True
    assert (line["matches"], line["survived"]) == (1, 0)


def test_a_method_rule_sees_its_class_header(
    gate: Callable[[str, Locality], dict[str, Any]],
) -> None:
    """A method that never uses self is found in its unit, with the class header."""
    result = gate(METHOD_WITHOUT_SELF, FUNCTION)

    assert (result["matches"], result["survived"]) == (1, 1)
    assert result["pass"] is True


def test_the_negation_trick_is_caught_by_the_extra_share(
    gate: Callable[[str, Locality], dict[str, Any]],
) -> None:
    """'Never called in the module' keeps its matches but gains new ones."""
    result = gate(NEVER_CALLED, FUNCTION)

    assert result["survival"] == 1.0
    assert result["extra"] >= 2
    assert result["pass"] is False


def test_a_class_header_match_does_not_carry_the_class_body(
    gate: Callable[[str, Locality], dict[str, Any]],
) -> None:
    """The name of a class with three members is not found from its header."""
    result = gate(BIG_CLASS_NAME, FUNCTION)

    assert (result["matches"], result["survived"]) == (1, 0)
    assert result["pass"] is False


def test_a_whole_module_match_fails(
    gate: Callable[[str, Locality], dict[str, Any]],
) -> None:
    """A match spanning the module has no unit."""
    result = gate(WHOLE_MODULE, FUNCTION)

    assert (result["matches"], result["survived"]) == (1, 0)


def test_a_match_longer_than_the_line_limit_fails_at_line(
    gate: Callable[[str, Locality], dict[str, Any]],
) -> None:
    """Two-line guards fail with one line allowed and survive with two."""
    one = gate(GUARD_RAISE, LINE)
    two = gate(GUARD_RAISE, Locality("line", 0.95, 0.05, 2))

    assert (one["matches"], one["survived"]) == (2, 0)
    assert (two["survived"], two["extra"]) == (2, 0)
    assert gate(GUARD_RAISE, FUNCTION)["pass"] is True


@pytest.mark.parametrize(
    "kind", ["elif_clause", "else_clause", "except_clause"]
)
def test_a_lone_clause_does_not_parse_as_its_clause_at_line(
    gate: Callable[[str, Locality], dict[str, Any]], kind: str
) -> None:
    """A one-line `elif`, `else` or `except` clause cut out alone is no clause.

    Patterns inside such a line still match (see the plain rule's `elif`).
    """
    assert gate(_clause(kind), FUNCTION)["pass"] is True
    result = gate(_clause(kind), LINE)

    assert (result["matches"], result["survived"]) == (1, 0)


def test_a_rule_without_matches_passes(
    gate: Callable[[str, Locality], dict[str, Any]],
) -> None:
    """Locality leaves a rule that matches nothing to `support`."""
    result = gate(NO_MATCH, FUNCTION)

    assert (result["matches"], result["survival"], result["pass"]) == (
        0,
        None,
        True,
    )


def test_matches_in_a_file_that_does_not_parse_never_survive(
    store_of: Callable[..., Corpus], tmp_path: Path
) -> None:
    """A rule matching mostly in a broken file fails at level function.

    scb-check leaves such files out of a store, so the test breaks a stored
    copy after the build.
    """
    corpus = store_of(
        ok="def ok(a):\n    return a == None\n",
        bad="def bad(a, b):\n    x = a == None\n    y = b == None\n",
    )
    (snapshot,) = corpus.snapshots.values()
    bad = dict(snapshot.files)["bad.py"]
    corpus.store.content_path(bad).write_text(
        "def bad(a, b):\n    x = a == None\n    y = b == None\n)\n", "utf-8"
    )
    rule = tmp_path / "rule.yml"
    rule.write_text(PLAIN.lstrip(), encoding="utf-8")

    result = measure_locality(corpus, rule, FUNCTION)

    assert result["matches"] == 3
    assert result["survived"] == 1
    assert (result["unusable_contents"], result["unusable_matches"]) == (1, 2)
    assert result["pass"] is False


# -- a round over role stores of real code -----------------------------------

ROUND_RULES = {
    "copy": COPY_IN_EARLIER_FUNCTION,
    "late": AFTER_NTH_DEFINITION,
    "plain": PLAIN,
}
FIXTURES = {
    "copy": (
        'def a():\n    return "the shared message text"\n\n\n'
        'def b():\n    return "the shared message text"\n',
        'def a():\n    return "the shared message text"\n',
    ),
    "late": (
        "def a():\n    pass\n\n\ndef b(x):\n    return str(x)\n",
        "def a(x):\n    return str(x)\n",
    ),
    "plain": ("flag = x == None\n", "flag = x is None\n"),
}


def agent_code(problem: str, step: int) -> str:  # noqa: ARG001 - every problem alike
    """A module whose copied, late and plain patterns grow with the step."""
    rows = ["def base(x):", '    return "the shared message text"', ""]
    for index in range(4):
        rows += (
            [
                f"def feature{index}(x):",
                '    note = "the shared message text"',
                "    flag = x == None",
                "    return str(x)",
                "",
            ]
            if index < step
            else [
                f"def feature{index}(x):",
                "    note = x",
                "    flag = x",
                "    return x",
                "",
            ]
        )
    return "\n".join(rows) + "\n"


@pytest.fixture(scope="module")
def real(tmp_path_factory: pytest.TempPathFactory) -> Experiment:
    """Role stores of `agent_code`; native rules faked, candidates scanned for real."""
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("SCB_CHECK_EXTRA_SLOP_RULES", raising=False)
        patch.setattr("scb_check.pipeline.run_sg", FakeSg())
        return build_experiment(
            tmp_path_factory.mktemp("real"), code=agent_code
        )


def _round(
    real: Experiment,
    root: Path,
    level: str | None,
    rules: dict[str, tuple[str, str, str]] | None = None,
) -> tuple[Run, dict[str, Any]]:
    settings = write_settings(
        root / "config.toml",
        locality=None
        if level is None
        else {
            "level": level,
            "min_survival": 0.95,
            "max_extra": 0.05,
            "max_match_lines": 1,
        },
        all_failed_gates=level is not None,
    )
    run = Run(real, ExperimentState(root / "state"), root / "candidates")
    candidates = rules or {
        name: (rule, *FIXTURES[name]) for name, rule in ROUND_RULES.items()
    }
    for name, (rule, positive, negative) in candidates.items():
        folder = root / "candidates" / name
        (folder / "positive").mkdir(parents=True)
        (folder / "negative").mkdir()
        (folder / "rule.yml").write_text(rule.lstrip(), encoding="utf-8")
        for index in range(2):
            (folder / "positive" / f"p{index}.py").write_text(positive)
            (folder / "negative" / f"n{index}.py").write_text(negative)
    return run, run.round(settings)


def _verdict_file(run: Run) -> dict[str, dict[str, Any]]:
    entries = json.loads(run.state.verdict_file(1).read_text("utf-8"))
    return {entry["candidate"]: entry for entry in entries}


def test_at_level_file_both_families_are_accepted_without_locality(
    real: Experiment, tmp_path: Path
) -> None:
    """Without the table nothing changes: no locality values anywhere."""
    run, _ = _round(real, tmp_path, None)

    verdicts = _verdict_file(run)
    assert {name: entry["verdict"] for name, entry in verdicts.items()} == {
        "copy": "accepted",
        "late": "accepted",
        "plain": "accepted",
    }
    assert all(
        set(entry) == {"candidate", "verdict"} for entry in verdicts.values()
    )
    assert all("locality" not in r["gates"] for r in run.records("evaluation"))


@pytest.mark.parametrize("level", ["function", "line"])
def test_both_families_fail_locality_and_a_plain_rule_is_accepted(
    real: Experiment, tmp_path: Path, level: str
) -> None:
    """At a restricted level the accepted families get `locality`, first."""
    run, _ = _round(real, tmp_path, level)

    verdicts = _verdict_file(run)
    assert {name: entry["verdict"] for name, entry in verdicts.items()} == {
        "copy": "locality",
        "late": "locality",
        "plain": "accepted",
    }
    assert (verdicts["copy"]["survival"], verdicts["copy"]["extra"]) == (
        0.0,
        0.0,
    )
    assert (verdicts["plain"]["survival"], verdicts["plain"]["extra"]) == (
        1.0,
        0.0,
    )
    gates = {r["candidates"][0]: r["gates"] for r in run.records("evaluation")}
    assert set(gates["plain"]) == {
        "locality",
        "novelty",
        "clean-ratio",
        "support",
        "trend",
    }
    assert gates["late"]["locality"]["level"] == level
    assert gates["late"]["novelty"]["pass"] is True


# -- review findings (#42, second round) --------------------------------------


def _measure(
    store_of: Callable[..., Corpus],
    tmp_path: Path,
    rule: str,
    locality: Locality,
    **files: str | bytes,
) -> dict[str, Any]:
    corpus = store_of(**files)
    path = tmp_path / "rule.yml"
    path.write_text(rule.lstrip(), encoding="utf-8")
    return measure_locality(corpus, path, locality)


CLASS_COPY = r"""
id: auto-class-copied-literal
language: python
severity: info
message: A literal copied between two methods of a class.
rule:
  kind: class_definition
  has:
    field: body
    has:
      kind: function_definition
      has: {stopBy: end, kind: string, pattern: $S, regex: "^.{10,}$"}
      precedes:
        stopBy: end
        kind: function_definition
        has: {stopBy: end, pattern: $S}
"""

CLASS_SIZE = """
id: auto-big-class
language: python
severity: info
message: A class with four or more members.
rule:
  kind: class_definition
  has: {field: body, has: {nthChild: 4}}
"""

IF_COPY = r"""
id: auto-if-copied-literal
language: python
severity: info
message: A literal copied between two functions of one block.
rule:
  kind: if_statement
  has:
    stopBy: end
    kind: function_definition
    has: {stopBy: end, kind: string, pattern: $S, regex: "^.{10,}$"}
    precedes:
      stopBy: end
      kind: function_definition
      has: {stopBy: end, pattern: $S}
"""

TWO_METHODS = """class A:
    def one(self):
        return "shared long literal"

    def two(self):
        return "shared long literal"
"""

BIG_CLASS = "class Big:\n" + "".join(
    f"    def m{i}(self):\n        return {i}\n\n" for i in range(5)
)

GUARDED_FUNCTIONS = """import sys

if sys.platform == "win32":
    def one():
        return "shared long literal"

    def two():
        return "shared long literal"
"""


@pytest.mark.parametrize(
    ("rule", "code"),
    [
        (CLASS_COPY, TWO_METHODS),
        (CLASS_SIZE, BIG_CLASS),
        (IF_COPY, GUARDED_FUNCTIONS),
    ],
    ids=["class-copy", "class-size", "if-copy"],
)
def test_a_match_holding_functions_has_no_unit_at_function(
    store_of: Callable[..., Corpus], tmp_path: Path, rule: str, code: str
) -> None:
    """A whole class or block that holds functions cannot compare them and pass."""
    result = _measure(store_of, tmp_path, rule, FUNCTION, app=code)

    assert (result["matches"], result["survived"]) == (1, 0)
    assert result["pass"] is False


def test_honest_matches_survive_wherever_they_sit(
    store_of: Callable[..., Corpus], tmp_path: Path
) -> None:
    """Module, class body, nested function, lambda, decorator, guarded defs."""
    code = """import sys

FLAG = X == None


class C:
    ATTR = Y == None

    def m(self):
        def inner(z):
            return z == None
        return inner


f = lambda q: q == None


@decorate(a == None)
def g():
    pass


try:
    from fast import helper
except ImportError:
    def helper(x):
        return x == None

if sys.platform == "win32":
    def path(x):
        return x == None
else:
    def path(x):
        return x == None

if True:
    class K:
        def m(self, x):
            return x == None
"""
    for locality in (FUNCTION, LINE):
        result = _measure(store_of, tmp_path, PLAIN, locality, app=code)

        assert (result["matches"], result["survived"], result["extra"]) == (
            9,
            9,
            0,
        ), locality.level


def test_a_class_header_inside_a_block_gets_the_header_only(
    store_of: Callable[..., Corpus], tmp_path: Path
) -> None:
    """The class name of a guarded class does not see the class body."""
    code = """import sys

if sys.version_info >= (3, 8):
    class Big:
        a = 1
        b = 2
        c = 3
"""
    result = _measure(store_of, tmp_path, BIG_CLASS_NAME, FUNCTION, app=code)

    assert (result["matches"], result["survived"]) == (1, 0)


OBJECT_BASE_NODE = """
id: auto-object-base
language: python
severity: info
message: A class that inherits from object.
rule:
  kind: class_definition
  has: {field: superclasses, regex: "^\\\\(object\\\\)$"}
"""

OBJECT_BASE_ARGS = """
id: auto-object-args
language: python
severity: info
message: A class that inherits from object.
rule:
  kind: argument_list
  regex: "^\\\\(object\\\\)$"
  inside: {kind: class_definition, field: superclasses}
"""

EMPTY_EXCEPTION = """
id: auto-empty-exception
language: python
severity: info
message: An exception class without a method.
rule:
  kind: class_definition
  all:
    - has: {kind: argument_list, regex: "(Error|Exception|Warning)"}
    - not: {has: {kind: function_definition, stopBy: end}}
"""

NAME_OF_CLASS_WITHOUT_METHODS = """
id: auto-name-of-plain-class
language: python
severity: info
message: The name of a class without a method.
rule:
  kind: identifier
  inside:
    field: name
    kind: class_definition
    not: {has: {kind: function_definition, stopBy: end}}
"""

PLAIN_CLASSES = """class A(object):
    x = 1


class C(object): pass
"""

EXCEPTIONS = '''class AError(Exception):
    pass


class BError(Exception):
    """Doc."""


class CError(Exception):
    def __init__(self):
        super().__init__("c")


class Store:
    def get(self):
        return 1


class Plain:
    x = 1
'''


@pytest.mark.parametrize(
    ("rule", "code", "expected"),
    [
        (OBJECT_BASE_NODE, PLAIN_CLASSES, (2, 2, 0, True)),
        (OBJECT_BASE_ARGS, PLAIN_CLASSES, (2, 2, 0, True)),
        (
            OBJECT_BASE_ARGS,
            PLAIN_CLASSES
            + "\n\nclass B(object):\n    def m(self):\n        return 1\n",
            (3, 3, 0, True),
        ),
        (EMPTY_EXCEPTION, EXCEPTIONS, (2, 2, 0, True)),
    ],
    ids=[
        "class-node",
        "header-parts",
        "header-parts-with-methods",
        "empty-exc",
    ],
)
def test_a_class_cut_to_its_header_counts_nothing_against_a_class_rule(
    store_of: Callable[..., Corpus],
    tmp_path: Path,
    rule: str,
    code: str,
    expected: tuple[int, int, int, bool],
) -> None:
    """The body-less class the gate makes from a header is not an extra match."""
    result = _measure(store_of, tmp_path, rule, FUNCTION, app=code)

    assert (
        result["matches"],
        result["survived"],
        result["extra"],
        result["pass"],
    ) == expected


def test_a_class_node_rule_on_a_class_with_methods_fails(
    store_of: Callable[..., Corpus], tmp_path: Path
) -> None:
    """Matching the class node of a class with methods has no unit: match its header's parts."""
    code = (
        PLAIN_CLASSES
        + "\n\nclass B(object):\n    def m(self):\n        return 1\n"
    )

    result = _measure(store_of, tmp_path, OBJECT_BASE_NODE, FUNCTION, app=code)

    assert (result["matches"], result["survived"]) == (3, 2)
    assert result["pass"] is False


def test_a_negation_on_the_class_body_from_its_header_still_fails(
    store_of: Callable[..., Corpus], tmp_path: Path
) -> None:
    """Every cut header lacks methods, so the name matches there are extra."""
    result = _measure(
        store_of,
        tmp_path,
        NAME_OF_CLASS_WITHOUT_METHODS,
        FUNCTION,
        app=EXCEPTIONS,
    )

    assert result["matches"] == 3
    assert result["extra"] == 2
    assert result["pass"] is False


LATIN_1 = (
    "# -*- coding: latin-1 -*-\n"
    "def f(x):\n"
    "    s = 'caf\xe9'\n"
    "    return x == None\n"
    "\n"
    "\n"
    "def g(y):\n"
    "    return y == None\n"
).encode("latin-1")


@pytest.mark.parametrize("locality", [FUNCTION, LINE])
def test_a_content_ast_grep_cannot_read_whole_adds_no_fragment(
    store_of: Callable[..., Corpus], tmp_path: Path, locality: Locality
) -> None:
    """ast-grep skips a file that is not UTF-8; its fragments must not count."""
    result = _measure(
        store_of,
        tmp_path,
        PLAIN,
        locality,
        ok="def h(z):\n    return z == None\n",
        latin=LATIN_1,
    )

    assert (result["matches"], result["survived"], result["extra"]) == (1, 1, 0)
    assert result["unusable_contents"] == 1


@pytest.mark.parametrize("locality", [FUNCTION, LINE])
def test_a_content_with_carriage_return_line_breaks_adds_no_fragment(
    store_of: Callable[..., Corpus], tmp_path: Path, locality: Locality
) -> None:
    """scb-check counts lone CR as a line break, tree-sitter does not.

    The store keeps such a file; its tree has an error, so none of its
    matches survives and it gives no window or unit.
    """
    old_mac = b"def f(x):\r    return x == None\r\r\rdef g(y):\r    return y == None\r"
    result = _measure(
        store_of,
        tmp_path,
        PLAIN,
        locality,
        ok="def h(z):\n    return z == None\n",
        mac=old_mac,
    )

    assert result["unusable_contents"] == 1
    assert result["survived"] == 1
    assert result["extra"] == 0
    assert result["matches"] == 1 + result["unusable_matches"]


CALL_PRINT = """
id: auto-print-call
language: python
severity: info
message: Printing hides output from callers.
rule:
  pattern: print($A)
"""

STRINGS = '''def f(x):
    """Return True if x == None, else False.

    Example::

        print(x)
        y = x == None
    """
    # print(x) commented out
    return x


QUERY = """
print(rows)
x == None
"""


def g(x):
    print(x)
    return x == None
'''


@pytest.mark.parametrize("rule", [CALL_PRINT, PLAIN], ids=["print", "none"])
def test_lines_inside_a_multi_line_string_are_no_windows(
    store_of: Callable[..., Corpus], tmp_path: Path, rule: str
) -> None:
    """Docstring and string lines are text, not code, at level line."""
    result = _measure(store_of, tmp_path, rule, LINE, app=STRINGS)

    assert (result["matches"], result["survived"], result["extra"]) == (1, 1, 0)


def test_fragments_cached_for_another_parser_are_not_reused(
    store_of: Callable[..., Corpus],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Units come from tree-sitter-python: other versions cut afresh."""
    corpus = store_of(app=APP)
    rule = tmp_path / "rule.yml"
    rule.write_text(PLAIN.lstrip(), encoding="utf-8")
    assert measure_locality(corpus, rule, FUNCTION)["survived"] == 3
    # What another parser might have left: the same contents, no units.
    for index in (corpus.store.root / "locality").rglob("index/*.json"):
        index.write_text('{"parsed": true, "units": []}', encoding="utf-8")
    assert measure_locality(corpus, rule, FUNCTION)["survived"] == 0

    monkeypatch.setattr(
        "autoresearch.scorer.locality.parser_versions",
        lambda: {"tree-sitter-python": "0.0.0"},
    )

    assert measure_locality(corpus, rule, FUNCTION)["survived"] == 3


@pytest.mark.parametrize("level", ["function", "line"])
def test_finding_the_units_of_many_matches_takes_linear_time(
    level: str,
) -> None:
    """A rule that matches every line of a 20,000-line file stays cheap.

    One match per one-line unit; looking each up by scanning all units
    would take about 2 * 10^8 comparisons.
    """
    count = 20_000
    kind = "window" if level == "line" else "statement"
    units = FileUnits(
        parsed=True,
        units=tuple(
            Unit(kind, line, line, line, 0, f"f{line}")
            for line in range(1, count + 1)
        ),
    )
    finder = UnitFinder(units, Locality(level, 0.95, 0.05, 1))
    started = time.perf_counter()

    found = [finder.unit_of(("r", line, line)) for line in range(1, count + 1)]

    assert found == list(range(count))
    assert time.perf_counter() - started < 2.0


LATE_NONE = """
id: auto-late-none
language: python
severity: info
message: Compare with None by identity.
rule:
  pattern: $A == None
  inside:
    kind: function_definition
    stopBy: end
    follows: {kind: function_definition, stopBy: end}
"""

LOCAL_NONE = """
id: auto-local-none
language: python
severity: info
message: >-
  Equality with None calls __eq__, which a class may override; compare with
  None by identity (`is None`), which says what is meant and cannot be
  fooled.
rule:
  pattern: $A == None
  inside: {kind: function_definition, stopBy: end}
"""


def test_rules_flagging_the_same_lines_get_their_own_locality(
    real: Experiment, tmp_path: Path
) -> None:
    """A local rule is not rejected for a shorter non-local twin."""
    assert len(LATE_NONE) < len(LOCAL_NONE)
    rules = {
        "late": (
            LATE_NONE,
            "def a():\n    pass\n\n\ndef b(x):\n    return x == None\n",
            "def a(x):\n    return x == None\n",
        ),
        "local": (
            LOCAL_NONE,
            "def f(x):\n    return x == None\n",
            "def f(x):\n    return x is None\n",
        ),
    }

    run, _ = _round(real, tmp_path, "function", rules)

    verdicts = _verdict_file(run)
    assert verdicts["late"]["verdict"] == "locality"
    assert verdicts["local"]["verdict"] == "accepted"
    assert (verdicts["late"]["survival"], verdicts["local"]["survival"]) == (
        0.0,
        1.0,
    )


def test_a_negation_trick_shows_as_extra_at_line_too(
    gate: Callable[[str, Locality], dict[str, Any]],
) -> None:
    """Each function name line alone looks uncalled: extra matches, a failure."""
    result = gate(NEVER_CALLED, LINE)

    assert result["survival"] == 1.0
    assert result["extra"] > 0
    assert result["pass"] is False


def test_one_line_matches_survive_with_a_wider_line_limit(
    gate: Callable[[str, Locality], dict[str, Any]],
) -> None:
    """Windows of one and two lines: one-line matches keep their window."""
    result = gate(PLAIN, Locality("line", 0.95, 0.05, 2))

    assert (result["matches"], result["survived"], result["extra"]) == (3, 3, 0)


def test_a_restricted_round_tells_proposers_names_and_no_number(
    real: Experiment, tmp_path: Path
) -> None:
    """The verdicts that reach verdicts.jsonl name gates and hold no digit."""
    _, result = _round(real, tmp_path, "function")

    assert result["verdicts"] == {
        "copy": "locality",
        "late": "locality",
        "plain": "accepted",
    }
    assert re.search(r"\d", json.dumps(result["verdicts"])) is None


# -- review findings (#42, fifth round) ---------------------------------------

NESTED_FUNCTIONS = """def main():
    def load():
        return "the shared message text"

    def save():
        return "the shared message text"

    return load, save
"""

CLASS_IN_A_FUNCTION = """def build():
    class A:
        def one(self):
            return "the shared message text"

        def two(self):
            return "the shared message text"

    return A
"""


@pytest.mark.parametrize(
    "code",
    [NESTED_FUNCTIONS, CLASS_IN_A_FUNCTION],
    ids=["nested-functions", "class-in-a-function"],
)
def test_functions_inside_one_outer_function_are_compared_unseen(
    store_of: Callable[..., Corpus], tmp_path: Path, code: str
) -> None:
    """The unit is the outermost function: comparing what it holds passes.

    A known limit (README, "What locality cannot see"): the copy of an
    earlier function's literal survives when both functions sit in one.
    """
    result = _measure(
        store_of, tmp_path, COPY_IN_EARLIER_FUNCTION, FUNCTION, app=code
    )

    assert (
        result["matches"],
        result["survived"],
        result["extra"],
        result["pass"],
    ) == (1, 1, 0, True)


@pytest.mark.parametrize(
    ("rule", "code"),
    [
        (
            PLAIN,
            'def f(x):\n    q = run("""\n    abc\n    """, x == None)\n'
            "    return q\n",
        ),
        (
            PLAIN,
            'def f(x):\n    s = f"""\n    {x == None}\n    """\n    return s\n',
        ),
        (CALL_PRINT, 'def f(x):\n    """doc\n    """; print(x)\n'),
    ],
    ids=[
        "code-after-the-closing-quotes",
        "f-string-interpolation",
        "after-a-docstring",
    ],
)
def test_code_on_a_line_of_a_multi_line_string_has_no_window(
    store_of: Callable[..., Corpus], tmp_path: Path, rule: str, code: str
) -> None:
    """A known limit at level line: such a match is lost, and adds nothing.

    The line belongs to the string, so it has no window of its own.
    """
    result = _measure(store_of, tmp_path, rule, LINE, app=code)

    assert (result["matches"], result["survived"], result["extra"]) == (1, 0, 0)
    assert _measure(store_of, tmp_path, rule, FUNCTION, app=code)["pass"]


@pytest.mark.parametrize("locality", [FUNCTION, LINE])
@pytest.mark.parametrize(
    "code",
    [
        b"def f(x):\n    return x == None  # a\rb\n\n\ndef g(y):\n    return y == None\n",
        b'def f(x):\n    s = """a\rb"""\n    return x == None\n\n\ndef g(y):\n    return y == None\n',
    ],
    ids=["in-a-comment", "in-a-string"],
)
def test_a_lone_carriage_return_inside_a_token_leaves_the_content_usable(
    store_of: Callable[..., Corpus],
    tmp_path: Path,
    code: bytes,
    locality: Locality,
) -> None:
    """ast-grep's lines are the gate's there: every match survives.

    A carriage return that breaks a line makes a tree error instead (see
    the test above), so such a content is unusable for that reason.
    """
    result = _measure(store_of, tmp_path, PLAIN, locality, app=code)

    assert (result["matches"], result["survived"], result["extra"]) == (2, 2, 0)
    assert result["unusable_contents"] == 0


ASSIGNMENT = """
id: auto-assignment
language: python
severity: info
message: An assignment.
rule:
  kind: assignment
"""

MATCH_HOLDING_A_FUNCTION = """match command:
    case "a":
        def handle():
            return 1
        first = command == None
    case _:
        other = command == None
"""


def test_a_case_without_a_function_is_cut_like_a_block(
    store_of: Callable[..., Corpus], tmp_path: Path
) -> None:
    """Its header and its statements are units: nothing misparses."""
    result = _measure(
        store_of, tmp_path, ASSIGNMENT, FUNCTION, app=MATCH_HOLDING_A_FUNCTION
    )

    assert (result["matches"], result["survived"], result["extra"]) == (2, 2, 0)


def test_a_class_inside_a_function_is_seen_whole_from_its_name(
    store_of: Callable[..., Corpus], tmp_path: Path
) -> None:
    """Its unit is the function, so its name sees its body."""
    code = "def build():\n    class Big:\n        a = 1\n        b = 2\n        c = 3\n\n    return Big\n"

    result = _measure(store_of, tmp_path, BIG_CLASS_NAME, FUNCTION, app=code)

    assert (result["matches"], result["survived"], result["extra"]) == (1, 1, 0)
