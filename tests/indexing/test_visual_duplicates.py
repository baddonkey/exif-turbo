from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest

from exif_turbo.data.ai_vector_backend import AiVectorBackend
from exif_turbo.indexing.visual_duplicates import find_visual_duplicates
from exif_turbo.models.duplicate_candidates import (
    DuplicateCandidates, DuplicateNeighbor, DuplicateSearchCanceled, DuplicateSearchInfo,
)
from exif_turbo.models.duplicate_settings import DuplicateSettings


class _VectorBackend(AiVectorBackend):
    def __init__(self) -> None:
        self.allowed: set[str] = set()
        self.discoveries: dict[str, list[str]] | None = None
        self.views = {
            "a.jpg": {
                "full": np.array([1.0, 0.0], dtype=np.float32),
                "crop": np.array([0.0, 1.0], dtype=np.float32),
            },
            "b.jpg": {"full": np.array([0.96, 0.28], dtype=np.float32)},
            "c.jpg": {"full": np.array([0.0, 1.0], dtype=np.float32)},
        }

    def get_indexed_paths(self) -> set[str]:
        return set(self.views)

    def get_view_vectors(self, image_path: str) -> dict[str, np.ndarray]:
        return self.views[image_path]

    def search_filtered(
        self, query_vec: np.ndarray, allowed_paths: set[str], *,
        top_k: int | None = 800, threshold: float = 0.20,
    ) -> list[tuple[str, float]]:
        raise AssertionError("Duplicate scans must not use exhaustive search")

    def prepare_duplicate_search(
        self, allowed_paths: set[str], *, nprobe: float = 0.08,
        cancel_check: Callable[[], bool] | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> DuplicateSearchInfo:
        self.allowed = allowed_paths.intersection(self.views)
        if cancel_check is not None and cancel_check():
            raise DuplicateSearchCanceled()
        return DuplicateSearchInfo("tiny-exact-v1", 4, 3, len(allowed_paths), 0, nprobe, 0, "test", 0)

    def duplicate_candidates(
        self, image_path: str, *, nearest_neighbors: int = 5, nprobe: float = 0.08,
        cancel_check: Callable[[], bool] | None = None,
    ) -> DuplicateCandidates:
        paths = (
            self.discoveries.get(image_path, []) if self.discoveries is not None
            else sorted(self.allowed - {image_path})
        )
        neighbors = []
        for path in paths:
            score, query_view, candidate_view = max(
                (float(np.dot(query, candidate)), query_view, candidate_view)
                for query_view, query in self.views[image_path].items()
                for candidate_view, candidate in self.views[path].items()
            )
            neighbors.append(DuplicateNeighbor(
                path, list(self.views).index(path) + 1, score, query_view, candidate_view,
            ))
        neighbors.sort(key=lambda item: (-item.similarity, item.path))
        return DuplicateCandidates(
            list(self.views).index(image_path) + 1, tuple(neighbors[:nearest_neighbors]),
            len(neighbors), len(neighbors), nearest_neighbors, len(neighbors) > nearest_neighbors,
        )

    def validate_duplicate_search(self) -> None:
        pass


def test_find_visual_duplicates_uses_direct_views_and_reports_coverage() -> None:
    # Arrange
    backend = _VectorBackend()
    scope = ["a.jpg", "b.jpg", "c.jpg", "missing.jpg", "video.mp4"]

    # Act
    result = find_visual_duplicates(backend, scope, minimum_similarity=0.95)

    # Assert
    assert result.covered == 3
    assert result.total == 4
    assert {
        (pair.first, pair.second): pair.similarity for pair in result.pairs
    } == pytest.approx({("a.jpg", "b.jpg"): 0.96, ("a.jpg", "c.jpg"): 1.0})


def test_find_visual_duplicates_invalid_threshold_is_rejected() -> None:
    # Arrange
    backend = _VectorBackend()

    # Act / Assert
    with pytest.raises(ValueError, match="Minimum similarity"):
        find_visual_duplicates(backend, ["a.jpg"], minimum_similarity=float("nan"))


@pytest.mark.parametrize(
    ("precision", "expected_paths"),
    [
        ("extreme_strict", {"b.jpg", "c.jpg"}),
        ("maximum_strict", {"c.jpg"}),
    ],
)
def test_find_visual_duplicates_stricter_presets_filter_near_matches(
    precision: str, expected_paths: set[str],
) -> None:
    # Arrange
    backend = _VectorBackend()
    scores = {"a.jpg": 1.0, "b.jpg": 0.9995, "c.jpg": 0.99995, "d.jpg": 0.99895}
    backend.views = {
        path: {"full": np.array([score, np.sqrt(1.0 - score * score)], dtype=np.float32)}
        for path, score in scores.items()
    }
    backend.discoveries = {"a.jpg": ["b.jpg", "c.jpg", "d.jpg"]}
    settings = DuplicateSettings.from_dict({"visualPrecision": precision})

    # Act
    result = find_visual_duplicates(
        backend, backend.views, minimum_similarity=settings.minimum_similarity,
    )

    # Assert
    assert {pair.second for pair in result.pairs} == expected_paths


def test_find_visual_duplicates_reverse_only_discovery_retains_original_edge() -> None:
    # Arrange
    backend = _VectorBackend()
    backend.discoveries = {"b.jpg": ["a.jpg"]}

    # Act
    result = find_visual_duplicates(backend, ["a.jpg", "b.jpg"], minimum_similarity=0.95)

    # Assert
    assert [(pair.first, pair.second) for pair in result.pairs] == [("b.jpg", "a.jpg")]


def test_find_visual_duplicates_streams_without_retaining_second_edge_collection() -> None:
    # Arrange
    backend = _VectorBackend()
    pairs = []

    # Act
    result = find_visual_duplicates(
        backend, backend.views, minimum_similarity=0.95, nearest_neighbors=1,
        on_pair=pairs.append,
    )

    # Assert
    assert not result.pairs
    assert len(pairs) == 3
    assert all(pair.second != pair.first for pair in pairs)
    assert result.saturated_images == 3
    assert result.candidate_images == 6


def test_find_visual_duplicates_canceled_before_training_returns_canceled() -> None:
    # Arrange
    backend = _VectorBackend()

    # Act
    result = find_visual_duplicates(
        backend, backend.views, minimum_similarity=0.95, cancel_check=lambda: True,
    )

    # Assert
    assert result.canceled
    assert result.search_info is None
    assert not result.pairs
