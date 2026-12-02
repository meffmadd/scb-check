"""Thresholds of the candidate format, the gates and the final evaluation.

All of them live in one TOML file (`autoresearch/config.toml`); every key is
required, so the file is a complete record of a run's settings. Its SHA-256
is written to every ledger record.

The optional `[locality]` table sets the locality gate (#42). A file without
it runs at level `file`: the gate is not applied. The optional `[verdicts]`
table's `all_failed_gates` tells proposers every failed gate instead of the
first. The presets `config.function.toml` and `config.line.toml` are
`config.toml` plus both tables.
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import asdict
from dataclasses import dataclass
from dataclasses import fields
from pathlib import Path
from typing import Any

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.toml"
FILE_LEVEL = "file"
RESTRICTED_LEVELS = ("function", "line")
# The settings file of each restricted level: config.toml plus `[locality]`.
PRESETS = {
    level: DEFAULT_CONFIG.with_name(f"config.{level}.toml")
    for level in RESTRICTED_LEVELS
}


@dataclass(frozen=True, slots=True)
class Locality:
    """The locality gate's level and thresholds (see `locality.py`)."""

    level: str
    min_survival: float
    max_extra: float
    max_match_lines: int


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
    locality: Locality | None
    sha256: str
    all_failed_gates: bool = False

    @property
    def level(self) -> str:
        """The locality level: `file` when the gate is not applied."""
        return FILE_LEVEL if self.locality is None else self.locality.level


_LOCALITY: dict[str, type] = {
    "level": str,
    "min_survival": float,
    "max_extra": float,
    "max_match_lines": int,
}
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
    if unknown := sorted(
        set(data) - _SECTIONS.keys() - {"locality", "verdicts"}
    ):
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
    locality = _locality(path, data)
    all_failed = _all_failed_gates(path, data)
    settings = Settings(
        **values,  # ty: ignore[invalid-argument-type]
        locality=locality,
        all_failed_gates=all_failed,
    )
    _check(path, settings)
    return settings


def _all_failed_gates(path: Path, data: dict[str, Any]) -> bool:
    """`[verdicts] all_failed_gates`: tell proposers every failed gate.

    Off when the table is absent, so `config.toml` keeps its bytes and a
    proposer at level `file` is told the first failed gate only.
    """
    table = data.get("verdicts", {})
    if not isinstance(table, dict):
        raise ValueError(f"{path}: [verdicts] must be a table")  # noqa: TRY004 - a malformed file
    if unknown := sorted(set(table) - {"all_failed_gates"}):
        raise ValueError(f"{path}: unknown keys in [verdicts]: {unknown!r}")
    value = table.get("all_failed_gates", False)
    if not isinstance(value, bool):
        raise ValueError(  # noqa: TRY004 - a malformed file
            f"{path}: [verdicts] all_failed_gates must be true or false"
        )
    return value


def _locality(path: Path, data: dict[str, Any]) -> Locality | None:
    """The `[locality]` table; `None` (level `file`) when it is absent."""
    if "locality" not in data:
        return None
    table = data["locality"]
    if not isinstance(table, dict):
        raise ValueError(f"{path}: [locality] must be a table")  # noqa: TRY004 - a malformed file
    if unknown := sorted(set(table) - _LOCALITY.keys()):
        raise ValueError(f"{path}: unknown keys in [locality]: {unknown!r}")
    level = table.get("level")
    if level not in RESTRICTED_LEVELS:
        raise ValueError(
            f"{path}: [locality] level must be one of {RESTRICTED_LEVELS!r}; "
            f"leave the table out for level {FILE_LEVEL!r}"
        )
    values = {
        key: _value(path, "locality", key, table.get(key), kind)
        for key, kind in _LOCALITY.items()
        if kind is not str
    }
    locality = Locality(level=str(level), **values)  # ty: ignore[invalid-argument-type]
    if not 0 < locality.min_survival <= 1 or not 0 <= locality.max_extra < 1:
        raise ValueError(
            f"{path}: [locality] min_survival must lie in (0, 1] and "
            "max_extra in [0, 1)"
        )
    if locality.max_match_lines < 1:
        raise ValueError(
            f"{path}: [locality] max_match_lines must be at least 1"
        )
    return locality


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


def settings_record(settings: Settings) -> dict[str, object]:
    """The settings as a JSON-ready mapping, for reports.

    At level `file` it holds exactly the keys it held before the locality
    gate, so reports written then and now compare.
    """
    record: dict[str, object] = {
        field.name: getattr(settings, field.name)
        for field in fields(settings)
        if field.name not in {"locality", "all_failed_gates"}
    }
    if settings.locality is not None:
        record["locality"] = asdict(settings.locality)
    if settings.all_failed_gates:
        record["all_failed_gates"] = True
    return record
