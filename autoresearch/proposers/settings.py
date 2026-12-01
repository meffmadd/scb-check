"""Settings of the proposer increments, from `autoresearch/proposers.toml`.

Every key is required. The file's SHA-256 goes into the run record.
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PROPOSERS_CONFIG = (
    Path(__file__).resolve().parent.parent / "proposers.toml"
)


@dataclass(frozen=True, slots=True)
class ProposerSettings:
    """What an increment runs, and the image it runs in."""

    proposers: int
    candidates_per_proposer: int
    run_minutes: float
    model: str
    effort: str
    image_tag: str
    claude_code_version: str
    claude_code_sha512_arm64: str
    claude_code_sha512_x64: str
    scb_check_commit: str
    ast_grep_docs_commit: str
    sandbox_prefix: str
    sha256: str

    @property
    def names(self) -> tuple[str, ...]:
        """Proposer names: `p1`, `p2`, ..."""
        return tuple(f"p{index}" for index in range(1, self.proposers + 1))

    def sandbox(self, state: Path, proposer: str) -> str:
        """Sandbox name of one proposer of the state at `state`.

        The name holds a digest of the state's absolute path, so two states
        (the experiment and a pilot) never share a sandbox.
        """
        digest = hashlib.sha256(str(state.absolute()).encode()).hexdigest()
        return f"{self.sandbox_prefix}-{digest[:8]}-{proposer}"


_KEYS: dict[str, dict[str, tuple[str, type]]] = {
    "run": {
        "proposers": ("proposers", int),
        "candidates_per_proposer": ("candidates_per_proposer", int),
        "run_minutes": ("run_minutes", float),
        "model": ("model", str),
        "effort": ("effort", str),
    },
    "image": {
        "tag": ("image_tag", str),
        "claude_code_version": ("claude_code_version", str),
        "claude_code_sha512_arm64": ("claude_code_sha512_arm64", str),
        "claude_code_sha512_x64": ("claude_code_sha512_x64", str),
        "scb_check_commit": ("scb_check_commit", str),
        "ast_grep_docs_commit": ("ast_grep_docs_commit", str),
    },
    "sandbox": {"prefix": ("sandbox_prefix", str)},
}


def load_proposer_settings(
    path: Path = DEFAULT_PROPOSERS_CONFIG,
) -> ProposerSettings:
    """Read every key from `path`; unknown or missing keys are errors."""
    raw = path.read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    if unknown := sorted(set(data) - _KEYS.keys()):
        raise ValueError(f"{path}: unknown sections {unknown!r}")
    values: dict[str, Any] = {}
    for section, keys in _KEYS.items():
        table = data.get(section)
        if not isinstance(table, dict):
            raise ValueError(f"{path}: missing section [{section}]")  # noqa: TRY004 - a malformed file
        if unknown := sorted(set(table) - keys.keys()):
            raise ValueError(
                f"{path}: unknown keys in [{section}]: {unknown!r}"
            )
        for key, (name, kind) in keys.items():
            value = table.get(key)
            if (
                kind is float
                and isinstance(value, int)
                and not isinstance(value, bool)
            ):
                value = float(value)
            if not isinstance(value, kind) or isinstance(value, bool):
                raise ValueError(  # noqa: TRY004 - a malformed file
                    f"{path}: [{section}] {key} must be a {kind.__name__}"
                )
            values[name] = value
    values["sha256"] = hashlib.sha256(raw).hexdigest()
    settings = ProposerSettings(**values)
    if settings.proposers < 1 or settings.candidates_per_proposer < 1:
        raise ValueError(f"{path}: proposers and candidates must be at least 1")
    if settings.run_minutes <= 0:
        raise ValueError(f"{path}: run_minutes must be positive")
    return settings
