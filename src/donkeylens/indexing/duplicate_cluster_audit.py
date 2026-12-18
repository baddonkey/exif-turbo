from __future__ import annotations

from typing import Callable, Sequence

from ..data.ai_vector_backend import AiVectorBackend
from ..data.duplicate_review_repository import DuplicateReviewRepository, SavedReviewGroup
from ..models.duplicate_evidence import RepresentativeAudit
from ..models.duplicate_family import DuplicateFamilyIndex


class DuplicateClusterAudit:
    """Persist connected review families without treating them as cliques."""

    def __init__(self, reviews: DuplicateReviewRepository) -> None:
        self._reviews = reviews

    def run(
        self, scan_id: str, groups: Sequence[SavedReviewGroup], *,
        backend: AiVectorBackend | None, minimum_similarity: float,
        cancel_check: Callable[[], bool],
        on_progress: Callable[[int, int], None] | None = None,
    ) -> None:
        index = DuplicateFamilyIndex()
        ai_groups: set[str] = set()
        for group in groups:
            if group.review.match_type == "exact":
                continue
            index.add(
                group.review.key, (member.path for member in group.members),
                pending=group.stale or group.review.status in ("pending", "skipped"),
                stale=group.stale,
            )
            if group.evidence is not None:
                ai_groups.add(group.review.key)
        families = {
            index.family(group.review.key).key: index.family(group.review.key)
            for group in groups if group.review.match_type != "exact"
        }
        indexed = backend.get_indexed_paths() if backend is not None else set()
        representatives: dict[str, str | None] = {}
        for key, family in families.items():
            available = family.paths.intersection(indexed)
            representative = (
                min(available) if available and family.group_keys.intersection(ai_groups) else None
            )
            representatives[key] = representative
            self._reviews.save_cluster(
                scan_id, key, representative, sorted(family.group_keys), sorted(family.paths),
            )
        total = sum(len(family.paths) for family in families.values())
        done = 0
        if on_progress is not None:
            on_progress(done, total)
        for key, family in families.items():
            representative = representatives[key]
            for path in sorted(family.paths):
                if cancel_check():
                    return
                if backend is not None and representative is not None:
                    neighbor = backend.exact_duplicate_similarity(representative, path)
                    if neighbor is not None:
                        self._reviews.save_representative_audit(
                            scan_id, key, RepresentativeAudit(
                                path, 1.0 - neighbor.similarity,
                                "pass" if neighbor.similarity >= minimum_similarity else "fail",
                            ),
                        )
                done += 1
                if on_progress is not None:
                    on_progress(done, total)
