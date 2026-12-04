from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from exif_turbo.indexing.duplicate_evaluation import (
    DuplicateEvaluation,
    EvaluationOptions,
    _family_safe_splits,
)
from exif_turbo.models.duplicate_candidates import (
    DuplicateCandidates,
    DuplicateNeighbor,
    DuplicateSearchInfo,
)


class FakeDuplicateBackend:
    def __init__(
        self,
        paths: list[str],
        similarities: dict[tuple[str, str], float],
        *,
        ann_candidates: dict[str, list[str]] | None = None,
    ) -> None:
        self._paths = paths
        self._similarities = similarities
        self._ann_candidates = ann_candidates or {}
        self.path_by_id = {index + 1: path for index, path in enumerate(paths)}
        self.id_by_path = {path: image_id for image_id, path in self.path_by_id.items()}
        self.info = DuplicateSearchInfo(
            algorithm="fake", vector_count=len(paths), image_count=len(paths),
            scope_count=len(paths), nbucket=8, nprobe=0.08, probe_count=1,
            profile="test-profile", revision=3,
        )

    def get_indexed_paths(self) -> set[str]:
        return set(self._paths)

    def get_view_vectors(self, image_path: str) -> dict[str, np.ndarray]:
        return {"full": np.array([self.id_by_path[image_path]], dtype=np.float32)}

    def prepare_duplicate_search(
        self, allowed_paths: set[str], *, nprobe: float = 0.08,
        cancel_check=None, on_progress=None,
    ) -> DuplicateSearchInfo:
        assert allowed_paths == set(self._paths)
        return self.info

    def validate_duplicate_search(self) -> None:
        return None

    def duplicate_candidates(
        self, path: str, *, nearest_neighbors: int = 5, nprobe: float = 0.08,
        cancel_check=None,
    ) -> DuplicateCandidates:
        neighbors = tuple(
            DuplicateNeighbor(
                candidate, self.id_by_path[candidate],
                self._score(path, candidate), "full", "full",
            )
            for candidate in self._ann_candidates.get(path, [])[:nearest_neighbors]
        )
        return DuplicateCandidates(
            self.id_by_path[path], neighbors, len(neighbors), len(neighbors),
            nearest_neighbors, False,
        )

    def search_filtered(
        self, query_vec: np.ndarray, allowed_paths: set[str], *,
        top_k: int | None = 800, threshold: float = 0.20,
    ) -> list[tuple[str, float]]:
        anchor = self.path_by_id[int(query_vec[0])]
        hits = [
            (path, self._score(anchor, path))
            for path in allowed_paths
            if self._score(anchor, path) >= threshold
        ]
        hits.sort(key=lambda hit: (-hit[1], hit[0]))
        return hits if top_k is None else hits[:top_k]

    def _score(self, first: str, second: str) -> float:
        return self._similarities.get(
            (first, second), self._similarities.get((second, first), -0.5),
        )


def _duplicate_pair_fixture(tmp_path: Path) -> tuple[list[str], FakeDuplicateBackend]:
    paths = []
    for name in ("a1.jpg", "a2.jpg", "b1.jpg", "b2.jpg"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        paths.append(str(path))
    similarities = {
        (paths[0], paths[1]): 0.98,
        (paths[2], paths[3]): 0.96,
    }
    return paths, FakeDuplicateBackend(paths, similarities)


def test_duplicate_evaluation_reports_oracle_misses_separately_from_labels(
    tmp_path: Path,
) -> None:
    paths, backend = _duplicate_pair_fixture(tmp_path)
    manifest_path = tmp_path / "review.json"
    report_path = tmp_path / "report.json"
    evaluation = DuplicateEvaluation(backend)

    manifest = evaluation.export_manifest(
        manifest_path,
        options=EvaluationOptions(
            anchor_count=4, hard_negatives_per_anchor=0, seed=7,
        ),
    )
    for index, sample in enumerate(manifest["samples"]):
        sample["label"] = "unsure" if index == 0 else "duplicate"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    report = evaluation.evaluate_manifest(manifest_path, report_path)

    retention = [
        item["candidate_retention"] for item in report["splits"].values()
    ]
    assert sum(item["oracle_matches"] for item in retention) == 4
    assert sum(item["retained_oracle_matches"] for item in retention) == 0
    assert all(item["target_met"] is False for item in retention if item["oracle_matches"])
    assert report["label_counts"]["duplicate"] == 3
    assert report["label_counts"]["unsure"] == 1
    assert report["parameters"]["nearest_neighbors"] == 5
    assert report["parameters"]["nprobe"] == 0.08
    semantic = [
        split["human_labeled_semantics"]
        for split in report["splits"].values()
    ]
    assert sum(item["labeled_pairs"] for item in semantic) == 3
    assert sum(item["unsure_pairs"] for item in semantic) == 1
    assert all(
        item["precision"] == pytest.approx(1.0)
        and item["recall"] == pytest.approx(1.0)
        for item in semantic if item["labeled_pairs"]
    )
    assert report_path.is_file()
    assert len(paths) == report["scope_count"]


def test_duplicate_evaluation_marks_ninety_nine_percent_target_met(
    tmp_path: Path,
) -> None:
    paths, backend = _duplicate_pair_fixture(tmp_path)
    backend._ann_candidates = {
        paths[0]: [paths[1]],
        paths[1]: [paths[0]],
        paths[2]: [paths[3]],
        paths[3]: [paths[2]],
    }
    manifest_path = tmp_path / "review.json"
    evaluation = DuplicateEvaluation(backend)
    manifest = evaluation.export_manifest(
        manifest_path,
        options=EvaluationOptions(anchor_count=4, hard_negatives_per_anchor=0),
    )
    for sample in manifest["samples"]:
        sample["label"] = "duplicate"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    report = evaluation.evaluate_manifest(manifest_path, tmp_path / "report.json")

    splits = report["splits"].values()
    assert sum(
        split["candidate_retention"]["retained_oracle_matches"] for split in splits
    ) == 4
    assert all(
        split["candidate_retention"]["target_met"]
        for split in report["splits"].values()
        if split["candidate_retention"]["oracle_matches"]
    )


def test_duplicate_evaluation_samples_exact_hard_negatives_without_ann_hits(
    tmp_path: Path,
) -> None:
    paths = []
    for name in ("one.jpg", "two.jpg", "three.jpg"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        paths.append(str(path))
    backend = FakeDuplicateBackend(paths, {})

    manifest = DuplicateEvaluation(backend).export_manifest(
        tmp_path / "review.json",
        options=EvaluationOptions(
            anchor_count=1,
            hard_negatives_per_anchor=1,
            seed=2,
        ),
    )

    assert len(manifest["samples"]) == 1
    assert manifest["samples"][0]["sources"] == ["hard_negative"]
    assert manifest["samples"][0]["similarity"] < 0.90


def test_duplicate_evaluation_rejects_stale_sample_fingerprint(tmp_path: Path) -> None:
    _paths, backend = _duplicate_pair_fixture(tmp_path)
    manifest_path = tmp_path / "review.json"
    evaluation = DuplicateEvaluation(backend)
    manifest = evaluation.export_manifest(
        manifest_path,
        options=EvaluationOptions(anchor_count=4, hard_negatives_per_anchor=0),
    )
    manifest["samples"][0]["anchor_sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="changed since export"):
        evaluation.evaluate_manifest(manifest_path, tmp_path / "report.json")


def test_duplicate_evaluation_rejects_changed_index_revision(tmp_path: Path) -> None:
    _paths, backend = _duplicate_pair_fixture(tmp_path)
    manifest_path = tmp_path / "review.json"
    evaluation = DuplicateEvaluation(backend)
    evaluation.export_manifest(
        manifest_path,
        options=EvaluationOptions(anchor_count=4, hard_negatives_per_anchor=0),
    )
    backend.info = DuplicateSearchInfo(
        algorithm="fake", vector_count=4, image_count=4, scope_count=4,
        nbucket=8, nprobe=0.08, probe_count=1,
        profile="test-profile", revision=4,
    )

    with pytest.raises(ValueError, match="revision"):
        evaluation.evaluate_manifest(manifest_path, tmp_path / "report.json")


def test_family_safe_split_keeps_duplicate_pairs_together() -> None:
    samples = [
        {"anchor_path": "a1", "candidate_path": "a2", "label": "duplicate"},
        {"anchor_path": "a2", "candidate_path": "a1", "label": "duplicate"},
        {"anchor_path": "b1", "candidate_path": "b2", "label": "duplicate"},
        {"anchor_path": "b2", "candidate_path": "b1", "label": "duplicate"},
    ]

    splits, groups = _family_safe_splits(samples, seed=1)

    assert splits[0] == splits[1]
    assert splits[2] == splits[3]
    assert groups[0] == groups[1]
    assert groups[2] == groups[3]
    assert splits[0] != splits[2]
