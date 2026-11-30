"""Thresholds of the candidate format, the gates and the final evaluation.

All of them live in one TOML file (`autoresearch/config.toml`); every key is
required, so the file is a complete record of a run's settings. Its SHA-256
is written to every ledger record.
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from dataclasses import fields
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


@dataclass(frozen=True, slots=True)
class Settings:
    """Every threshold, plus the digest of the file it was read from."""

    max_rule_lines: int
    min_positive: int
    min_negative: int
    novelty_share: float
    clean_ratio: float
    min_series: int
    trend_share: float
    resamples: int
    seed: int
    final_confidence: float
    final_reported_confidence: float
    final_clean_ratio: float
    sha256: str


_SECTIONS: dict[str, dict[str, tuple[str, type]]] = {
    "candidate": {
        "max_rule_lines": ("max_rule_lines", int),
        "min_positive": ("min_positive", int),
        "min_negative": ("min_negative", int),
    },
    "gates": {
        "novelty_share": ("novelty_share", float),
        "clean_ratio": ("clean_ratio", float),
        "min_series": ("min_series", int),
        "trend_share": ("trend_share", float),
    },
    "bootstrap": {
        "resamples": ("resamples", int),
        "seed": ("seed", int),
    },
    "final": {
        "confidence": ("final_confidence", float),
        "reported_confidence": ("final_reported_confidence", float),
        "clean_ratio": ("final_clean_ratio", float),
    },
}


def load_settings(path: Path = DEFAULT_CONFIG) -> Settings:
    """Read every threshold from `path`; unknown or missing keys are errors."""
    raw = path.read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    if unknown := sorted(set(data) - _SECTIONS.keys()):
        raise ValueError(f"{path}: unknown sections {unknown!r}")
    values: dict[str, int | float | str] = {}
    for section, keys in _SECTIONS.items():
        table = data.get(section)
        if not isinstance(table, dict):
            raise ValueError(f"{path}: missing section [{section}]")  # noqa: TRY004 - a malformed file
        if unknown := sorted(set(table) - keys.keys()):
            raise ValueError(
                f"{path}: unknown keys in [{section}]: {unknown!r}"
            )
        for key, (name, kind) in keys.items():
            values[name] = _value(path, section, key, table.get(key), kind)
    values["sha256"] = hashlib.sha256(raw).hexdigest()
    settings = Settings(**values)  # ty: ignore[invalid-argument-type]
    _check(path, settings)
    return settings


def _value(
    path: Path, section: str, key: str, value: object, kind: type
) -> int | float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{path}: [{section}] {key} must be a number")  # noqa: TRY004 - a malformed file
    if kind is int and not isinstance(value, int):
        raise ValueError(f"{path}: [{section}] {key} must be an integer")
    return kind(value)


def _check(path: Path, settings: Settings) -> None:
    shares = (
        settings.novelty_share,
        settings.trend_share,
        settings.final_confidence,
        settings.final_reported_confidence,
    )
    if not all(0 < share < 1 for share in shares):
        raise ValueError(f"{path}: shares and confidences must lie in (0, 1)")
    counts = (
        settings.max_rule_lines,
        settings.min_positive,
        settings.min_negative,
        settings.min_series,
        settings.resamples,
    )
    if not all(count >= 1 for count in counts):
        raise ValueError(f"{path}: counts must be at least 1")


def settings_record(settings: Settings) -> dict[str, int | float | str]:
    """The settings as a JSON-ready mapping, for reports."""
    return {
        field.name: getattr(settings, field.name) for field in fields(settings)
    }
