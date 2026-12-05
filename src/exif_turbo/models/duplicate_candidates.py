from __future__ import annotations

from dataclasses import dataclass


class DuplicateSearchCanceled(Exception):
    """Preparation or candidate retrieval was canceled."""


@dataclass(frozen=True)
class DuplicateSearchInfo:
    algorithm: str
    vector_count: int
    image_count: int
    scope_count: int
    nbucket: int
    nprobe: float
    probe_count: int
    profile: str
    revision: int
    training_vector_count: int | None = None
    training_revision: int | None = None
    codesize: int | None = None
    quantizer: str | None = None


@dataclass(frozen=True)
class DuplicateNeighbor:
    path: str
    image_id: int
    similarity: float
    query_view: str
    candidate_view: str


@dataclass(frozen=True)
class DuplicateCandidates:
    query_image_id: int
    neighbors: tuple[DuplicateNeighbor, ...]
    vector_candidates: int
    image_candidates: int
    vector_limit: int
    saturated: bool
