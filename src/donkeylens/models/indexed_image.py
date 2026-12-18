from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict


@dataclass
class IndexedImage:
    path: str
    filename: str
    mtime: float
    size: int
    metadata: Dict[str, str]
    metadata_text: str
    captured_at: float | None = field(default=None)
    # Whole-file SHA-256 as (digest, size, mtime_ns), bound to the stat
    # identity verified during the hashing read; None if hashing failed.
    content_hash: tuple[str, int, int] | None = field(default=None)
