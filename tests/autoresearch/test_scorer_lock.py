"""Locked stores: refused by every scorer command unless explicitly unlocked."""

from pathlib import Path

import pytest
from scorer_support import RULE_A
from scorer_support import Bench
from scorer_support import Fakes
from scorer_support import trend_bench

from autoresearch.scorer.commands import score
from autoresearch.scorer.store import StoreError
from autoresearch.scorer.store import StoreLockedError
from autoresearch.scorer.store import build
from autoresearch.scorer.store import load_corpus


@pytest.fixture
def manifests(bench: Bench, fakes: Fakes) -> tuple[Path, Path]:  # noqa: ARG001 - activates the fake
    """The trend benchmark's manifests."""
    return trend_bench(bench)


def test_a_locked_store_cannot_be_scored(
    bench: Bench, manifests: tuple[Path, Path]
) -> None:
    """A locked store cannot be scored."""
    build(bench.store, manifests, bench.config, jobs=1, locked=True)

    with pytest.raises(StoreLockedError):
        score(bench.store, "native")


def test_unlocking_opens_a_locked_store(
    bench: Bench, manifests: tuple[Path, Path]
) -> None:
    """Unlocking opens a locked store."""
    build(bench.store, manifests, bench.config, jobs=1, locked=True)

    corpus = load_corpus(bench.store, unlock=True)

    assert len(corpus.series) == 3


def test_rebuilding_never_removes_the_lock(
    bench: Bench, manifests: tuple[Path, Path]
) -> None:
    """Rebuilding never removes the lock."""
    build(bench.store, manifests, bench.config, jobs=1, locked=True)
    bench.config.write_text('exclude = ["**/other/**"]\n', encoding="utf-8")

    build(bench.store, manifests, bench.config, jobs=1)

    with pytest.raises(StoreLockedError):
        load_corpus(bench.store)


def test_an_unlocked_store_scores_as_before(
    bench: Bench, manifests: tuple[Path, Path]
) -> None:
    """An unlocked store scores as before."""
    build(bench.store, manifests, bench.config, jobs=1)

    result = score(bench.store, "native")

    assert result["summary"]["series"] == 3


def test_a_store_without_a_role_scores_native_rules_only(
    bench: Bench, manifests: tuple[Path, Path]
) -> None:
    """A store without a role scores native rules only."""
    build(bench.store, manifests, bench.config, jobs=1)
    candidate = bench.candidate("cand", RULE_A)

    assert score(bench.store, "native")["summary"]["series"] == 3
    with pytest.raises(StoreError, match="candidate rules"):
        score(bench.store, f"native,{candidate}")
    with pytest.raises(StoreError, match="candidate rules"):
        score(bench.store, str(candidate), ["first:alpha"])


@pytest.mark.parametrize("role", ["train", "validation", "visible", "gate"])
def test_round_and_visible_role_stores_score_candidates(
    bench: Bench, manifests: tuple[Path, Path], role: str
) -> None:
    """Round and visible role stores score candidates."""
    build(bench.store, manifests, bench.config, jobs=1, role=role)

    result = score(bench.store, str(bench.candidate("cand", RULE_A)))

    assert result["summary"]["series"] == 3


@pytest.mark.parametrize("role", ["test", "final"])
def test_a_held_out_role_store_is_always_locked(
    bench: Bench, manifests: tuple[Path, Path], role: str
) -> None:
    """A held-out role store is always locked."""
    build(bench.store, manifests, bench.config, jobs=1, role=role)

    with pytest.raises(StoreLockedError):
        score(bench.store, str(bench.candidate("cand", RULE_A)))


def test_a_stores_role_never_changes(
    bench: Bench, manifests: tuple[Path, Path]
) -> None:
    """A store's role never changes."""
    build(bench.store, manifests, bench.config, jobs=1, role="test")

    with pytest.raises(StoreError, match="built for role 'test'"):
        build(bench.store, manifests, bench.config, jobs=1, role="validation")
    build(bench.store, manifests, bench.config, jobs=1)
    with pytest.raises(StoreLockedError):
        load_corpus(bench.store)
