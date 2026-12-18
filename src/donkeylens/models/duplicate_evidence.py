from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class VisualPairEvidence:
    first_image_id: int
    second_image_id: int
    distance: float
    first_view: str
    second_view: str
    profile: str
    revision: int


@dataclass(frozen=True)
class RepresentativeAudit:
    path: str
    distance: float | None
    status: Literal["pass", "fail", "unknown"]


@dataclass(frozen=True)
class ClusterSummary:
    representative: str | None
    failed: int
    unknown: int
    total: int
