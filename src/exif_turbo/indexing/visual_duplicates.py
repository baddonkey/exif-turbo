from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from ..data.ai_vector_backend import AiVectorBackend
from ..i18n import _
from .exact_duplicates import ScanIssue
from .image_utils import is_video_file


@dataclass(frozen=True)
class VisualDuplicate:
    first: str
    second: str
    similarity: float


@dataclass(frozen=True)
class VisualDuplicateScan:
    pairs: tuple[VisualDuplicate, ...]
    covered: int
    total: int
    issues: tuple[ScanIssue, ...]
    canceled: bool


def find_visual_duplicates(
    backend: AiVectorBackend,
    paths: Iterable[str],
    *,
    minimum_similarity: float,
    cancel_check: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_pair: Callable[[VisualDuplicate], None] | None = None,
) -> VisualDuplicateScan:
    """Compare stored image views directly, without generating new embeddings."""
    if not math.isfinite(minimum_similarity) or not -1.0 <= minimum_similarity <= 1.0:
        raise ValueError(_("Minimum similarity must be finite and between -1 and 1"))
    canceled = cancel_check or (lambda: False)
    scope = {path for path in paths if not is_video_file(Path(path))}
    indexed = sorted(scope.intersection(backend.get_indexed_paths()))
    pairs: list[VisualDuplicate] = []
    issues: list[ScanIssue] = []
    if on_progress is not None:
        on_progress(0, len(indexed))
    for index, path in enumerate(indexed):
        if canceled():
            return VisualDuplicateScan(tuple(pairs), len(indexed), len(scope), tuple(issues), True)
        views = backend.get_view_vectors(path)
        if not views:
            issues.append(ScanIssue(Path(path), _("Stored image vectors are unavailable")))
        elif index + 1 < len(indexed):
            remaining = set(indexed[index + 1 :])
            scores: dict[str, float] = {}
            for vector in views.values():
                if canceled():
                    return VisualDuplicateScan(
                        tuple(pairs), len(indexed), len(scope), tuple(issues), True
                    )
                for other, score in backend.search_filtered(
                    vector, remaining, top_k=None, threshold=minimum_similarity,
                ):
                    if other not in remaining or not math.isfinite(score) or not -1 <= score <= 1:
                        raise ValueError(_("AI vector search returned an invalid result"))
                    if other not in scores or score > scores[other]:
                        scores[other] = score
            for other, score in sorted(scores.items()):
                if canceled():
                    return VisualDuplicateScan(
                        tuple(pairs), len(indexed), len(scope), tuple(issues), True
                    )
                pair = VisualDuplicate(path, other, score)
                pairs.append(pair)
                if on_pair is not None:
                    on_pair(pair)
        if on_progress is not None:
            on_progress(index + 1, len(indexed))
    return VisualDuplicateScan(tuple(pairs), len(indexed), len(scope), tuple(issues), False)
