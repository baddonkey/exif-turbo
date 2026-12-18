from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from ..data.ai_vector_backend import AiVectorBackend
from ..i18n import _
from ..models.duplicate_candidates import DuplicateSearchCanceled, DuplicateSearchInfo
from .exact_duplicates import ScanIssue
from .image_utils import is_video_file


@dataclass(frozen=True)
class VisualDuplicate:
    first: str
    second: str
    similarity: float
    first_image_id: int
    second_image_id: int
    first_view: str
    second_view: str


@dataclass(frozen=True)
class VisualDuplicateScan:
    pairs: tuple[VisualDuplicate, ...]
    covered: int
    total: int
    issues: tuple[ScanIssue, ...]
    canceled: bool
    search_info: DuplicateSearchInfo | None = None
    candidate_images: int = 0
    candidate_vectors: int = 0
    saturated_images: int = 0
    vector_limit: int = 0


def find_visual_duplicates(
    backend: AiVectorBackend,
    paths: Iterable[str],
    *,
    minimum_similarity: float,
    nearest_neighbors: int = 5,
    nprobe: float = 0.08,
    cancel_check: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_pair: Callable[[VisualDuplicate], None] | None = None,
    on_prepared: Callable[[DuplicateSearchInfo], None] | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> VisualDuplicateScan:
    """Stream bounded ANN discoveries; retain pairs only without a consumer."""
    if not math.isfinite(minimum_similarity) or not -1.0 <= minimum_similarity <= 1.0:
        raise ValueError(_("Minimum similarity must be finite and between -1 and 1"))
    if type(nearest_neighbors) is not int or not 1 <= nearest_neighbors <= 1000:
        raise ValueError(_("Nearest-neighbor candidates must be an integer between 1 and 1000"))
    if isinstance(nprobe, bool) or not math.isfinite(nprobe) or not 0 < nprobe <= 1:
        raise ValueError(_("ANN probe fraction must be between 0 and 1"))
    canceled = cancel_check or (lambda: False)
    scope = {path for path in paths if not is_video_file(Path(path))}
    indexed: list[str] = []
    pairs: list[VisualDuplicate] = []
    issues: list[ScanIssue] = []
    info: DuplicateSearchInfo | None = None
    candidate_images = candidate_vectors = saturated_images = vector_limit = 0
    stopped = False
    seen: set[tuple[int, int]] = set()
    try:
        if canceled():
            raise DuplicateSearchCanceled()
        info = backend.prepare_duplicate_search(
            scope, nprobe=nprobe, cancel_check=canceled, on_progress=on_stage,
        )
        indexed = sorted(scope.intersection(backend.get_indexed_paths()))
        eligible = set(indexed)
        if on_progress is not None:
            on_progress(0, len(indexed))
        if on_prepared is not None:
            on_prepared(info)
        if on_stage is not None:
            on_stage("comparing")
        for index, path in enumerate(indexed):
            if canceled():
                raise DuplicateSearchCanceled()
            result = backend.duplicate_candidates(
                path, nearest_neighbors=nearest_neighbors, nprobe=nprobe,
                cancel_check=canceled,
            )
            candidate_images += result.image_candidates
            candidate_vectors += result.vector_candidates
            saturated_images += int(result.saturated)
            vector_limit = max(vector_limit, result.vector_limit)
            if len(result.neighbors) > nearest_neighbors or result.query_image_id <= 0:
                raise ValueError(_("AI vector search returned an invalid result"))
            for neighbor in result.neighbors:
                if canceled():
                    raise DuplicateSearchCanceled()
                if (
                    neighbor.path not in eligible or neighbor.path == path
                    or neighbor.image_id <= 0 or neighbor.image_id == result.query_image_id
                    or not math.isfinite(neighbor.similarity)
                    or not -1 <= neighbor.similarity <= 1
                ):
                    raise ValueError(_("AI vector search returned an invalid result"))
                if neighbor.similarity < minimum_similarity:
                    continue
                pair = VisualDuplicate(
                    path, neighbor.path, neighbor.similarity, result.query_image_id,
                    neighbor.image_id, neighbor.query_view, neighbor.candidate_view,
                )
                if on_pair is not None:
                    on_pair(pair)
                else:
                    key = (
                        min(pair.first_image_id, pair.second_image_id),
                        max(pair.first_image_id, pair.second_image_id),
                    )
                    if key not in seen:
                        seen.add(key)
                        pairs.append(pair)
            if on_progress is not None:
                on_progress(index + 1, len(indexed))
    except DuplicateSearchCanceled:
        stopped = True
    finally:
        if info is not None:
            backend.validate_duplicate_search()
    return VisualDuplicateScan(
        tuple(pairs), len(indexed), len(scope), tuple(issues), stopped or canceled(),
        info, candidate_images, candidate_vectors, saturated_images, vector_limit,
    )
