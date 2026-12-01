r"""Find the subscription token in what comes back from a sandbox.

A proposer's tools inherit Claude Code's environment, so a proposer can read
the token and write it anywhere. Before anything from a run is kept, every
transcript line and every downloaded file is searched for the token:

- literally, and reversed;
- as lowercase or uppercase hex;
- as base64 and base64url, starting at any byte alignment;
- as base32 (upper or lower case), starting at any byte alignment;
- each of these also with whitespace or line breaks inserted anywhere
  (whitespace, and the JSON escapes `\n`, `\r`, `\t`, are removed before
  searching).

A find fails the increment (see `TokenLeakError`); nothing is redacted and
kept. Other transformations (compression, encryption, other encodings,
splitting across files) are not detected.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

REDACTED = "[redacted]"
# Whitespace, and the JSON escapes of whitespace that transcripts carry.
_WHITESPACE = re.compile(rb"\s+|\\[nrt]")
# Encodings at a shifted alignment differ in their first and last groups;
# the stable middle must stay long enough to mean the token.
_MIN_NEEDLE = 16


class TokenLeakError(RuntimeError):
    """The token, possibly encoded, came back from a sandbox."""


def _aligned(
    token: bytes, encode: Callable[[bytes], bytes], group: int, chars: int
) -> set[bytes]:
    """The part of `encode(prefix + token)` that depends on the token only."""
    needles = set()
    for shift in range(group):
        encoded = encode(b"\0" * shift + token)
        start = chars if shift else 0
        middle = encoded[start:-chars]
        if len(middle) >= _MIN_NEEDLE:
            needles.add(middle)
    return needles


def _needles(token: bytes) -> frozenset[bytes]:
    found = {
        token,
        token[::-1],
        token.hex().encode(),
        token.hex().upper().encode(),
    }
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        found |= _aligned(token, encode, 3, 4)
    base32 = _aligned(token, base64.b32encode, 5, 8)
    found |= base32 | {needle.lower() for needle in base32}
    return frozenset(needle for needle in found if needle)


@dataclass(frozen=True, slots=True)
class TokenGuard:
    """Searches bytes for the token in the encodings of the module doc."""

    token: str
    needles: frozenset[bytes] = field(init=False)

    def __post_init__(self) -> None:
        """Compute the encodings once."""
        if not self.token:
            raise ValueError("the subscription token is empty")
        object.__setattr__(self, "needles", _needles(self.token.encode()))

    def found(self, data: bytes) -> bool:
        """Whether `data` holds the token in any of the encodings."""
        compact = _WHITESPACE.sub(b"", data)
        return any(
            needle in data or needle in compact for needle in self.needles
        )

    def text(self, value: str) -> str:
        """`value` with literal occurrences replaced, for messages only."""
        return value.replace(self.token, REDACTED)

    def files_with_token(self, roots: Iterable[Path]) -> list[Path]:
        """Regular files below `roots` that hold the token."""
        return sorted(
            path
            for root in roots
            if root.exists()
            for path in ([root] if root.is_file() else root.rglob("*"))
            if path.is_file()
            and not path.is_symlink()
            and self.found(path.read_bytes())
        )
