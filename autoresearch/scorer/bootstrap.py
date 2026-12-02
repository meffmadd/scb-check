"""Paired percentile bootstrap over problems for differences of flat-adjusted means.

Problems are resampled with replacement; every series of a drawn problem (one
per manifest) enters the resample with the problem's multiplicity, so series
of one problem always move together.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from numpy.typing import NDArray


@dataclass(frozen=True, slots=True)
class Interval:
    """Percentile interval of resampled differences (A minus B)."""

    low: float | None
    high: float | None
    share_positive: float | None
    resamples: int
    seed: int
    confidence: float


def resample_weights(
    problems: Sequence[str], *, resamples: int, seed: int
) -> NDArray[np.float64]:
    """Weight of each series in each resample: its problem's draw count.

    Returns a `resamples` by `len(problems)` matrix; `problems[i]` is the problem
    of series `i`.
    """
    if resamples < 1:
        raise ValueError("resamples must be at least 1")
    names = sorted(set(problems))
    index = {name: position for position, name in enumerate(names)}
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(names), size=(resamples, len(names)))
    counts = np.zeros((resamples, len(names)))
    np.add.at(
        counts, (np.repeat(np.arange(resamples), len(names)), draws.ravel()), 1
    )
    return counts[:, [index[name] for name in problems]]


def difference_interval(
    weights: NDArray[np.float64],
    a: Sequence[float | None],
    b: Sequence[float | None],
    *,
    seed: int,
    confidence: float,
) -> Interval:
    """Interval of mean(A) - mean(B) over resamples; `None` contributions are excluded.

    Resamples in which either mean has no contributors are dropped and not
    counted in `resamples`.
    """
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1")
    with np.errstate(invalid="ignore", divide="ignore"):
        differences = _means(weights, a) - _means(weights, b)
    finite = differences[np.isfinite(differences)]
    if finite.size == 0:
        return Interval(None, None, None, 0, seed, confidence)
    tail = (1 - confidence) / 2 * 100
    low, high = np.percentile(finite, [tail, 100 - tail])
    return Interval(
        low=float(low),
        high=float(high),
        share_positive=float(np.mean(finite > 0)),
        resamples=int(finite.size),
        seed=seed,
        confidence=confidence,
    )


def paired_bootstrap(  # noqa: PLR0913 - every input is an explicit statistical setting
    problems: Sequence[str],
    a: Sequence[float | None],
    b: Sequence[float | None],
    *,
    resamples: int,
    seed: int,
    confidence: float,
) -> Interval:
    """Resample problems and return the interval of mean(A) - mean(B)."""
    weights = resample_weights(problems, resamples=resamples, seed=seed)
    return difference_interval(weights, a, b, seed=seed, confidence=confidence)


def _means(
    weights: NDArray[np.float64], contributions: Sequence[float | None]
) -> NDArray[np.float64]:
    mask = np.array([value is not None for value in contributions], dtype=float)
    values = np.array([value or 0.0 for value in contributions], dtype=float)
    return (weights @ (values * mask)) / (weights @ mask)
