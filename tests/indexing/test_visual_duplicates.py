from __future__ import annotations

import numpy as np
import pytest

from exif_turbo.data.ai_vector_backend import AiVectorBackend
from exif_turbo.indexing.visual_duplicates import find_visual_duplicates


class _VectorBackend(AiVectorBackend):
    def __init__(self) -> None:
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
        return [
            (path, score)
            for path in sorted(allowed_paths)
            if (score := max(float(np.dot(query_vec, vector))
                             for vector in self.views[path].values())) >= threshold
        ]


def test_find_visual_duplicates_uses_direct_views_and_reports_coverage() -> None:
    # Arrange
    backend = _VectorBackend()
    scope = ["a.jpg", "b.jpg", "c.jpg", "missing.jpg", "video.mp4"]

    # Act
    result = find_visual_duplicates(backend, scope, minimum_similarity=0.95)

    # Assert
    assert result.covered == 3
    assert result.total == 4
    assert [(pair.first, pair.second) for pair in result.pairs] == [
        ("a.jpg", "b.jpg"), ("a.jpg", "c.jpg"),
    ]
    assert result.pairs[0].similarity == pytest.approx(0.96)
    assert result.pairs[1].similarity == pytest.approx(1.0)


def test_find_visual_duplicates_invalid_threshold_is_rejected() -> None:
    # Arrange
    backend = _VectorBackend()

    # Act / Assert
    with pytest.raises(ValueError, match="Minimum similarity"):
        find_visual_duplicates(backend, ["a.jpg"], minimum_similarity=float("nan"))
