from __future__ import annotations

import hashlib
import json
import math
import random
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol

import numpy as np

from ..models.duplicate_candidates import DuplicateCandidates, DuplicateSearchInfo
from .exact_duplicates import fingerprint_file

_MANIFEST_VERSION = 1
_LABELS = {"pending", "duplicate", "not_duplicate", "unsure"}
_SOURCES = {"ann", "oracle", "hard_negative"}
_STRATA = {
    "true_copy",
    "recompression",
    "resized_or_edited",
    "crop",
    "similar_subject_hard_negative",
    "sparse_scope",
    "dense_family",
    "other",
}
_TARGET_RETENTION = 0.99


class DuplicateEvaluationBackend(Protocol):
    def get_indexed_paths(self) -> set[str]: ...

    def get_view_vectors(self, image_path: str) -> Mapping[str, np.ndarray]: ...

    def search_filtered(
        self,
        query_vec: np.ndarray,
        allowed_paths: set[str],
        *,
        top_k: int | None = 800,
        threshold: float = 0.20,
    ) -> list[tuple[str, float]]: ...

    def prepare_duplicate_search(
        self,
        allowed_paths: set[str],
        *,
        nprobe: float = 0.08,
        cancel_check: Any = None,
        on_progress: Any = None,
    ) -> DuplicateSearchInfo: ...

    def duplicate_candidates(
        self,
        path: str,
        /,
        *,
        nearest_neighbors: int = 5,
        nprobe: float = 0.08,
        cancel_check: Any = None,
    ) -> DuplicateCandidates: ...

    def validate_duplicate_search(self) -> None: ...


@dataclass(frozen=True)
class EvaluationOptions:
    anchor_count: int = 100
    nearest_neighbors: int = 5
    hard_negatives_per_anchor: int = 5
    similarity_threshold: float = 0.90
    nprobe: float = 0.08
    seed: int = 20261204

    def validate(self) -> None:
        if self.anchor_count <= 0:
            raise ValueError("anchor_count must be positive")
        if not 1 <= self.nearest_neighbors <= 1000:
            raise ValueError("nearest_neighbors must be between 1 and 1000")
        if self.hard_negatives_per_anchor < 0:
            raise ValueError("hard_negatives_per_anchor cannot be negative")
        if not math.isfinite(self.similarity_threshold) or not -1 <= self.similarity_threshold <= 1:
            raise ValueError("similarity_threshold must be finite and between -1 and 1")
        if (
            isinstance(self.nprobe, bool) or not math.isfinite(self.nprobe)
            or not 0 < self.nprobe <= 1
        ):
            raise ValueError("nprobe must be a finite fraction between 0 and 1")


class DuplicateEvaluation:
    """Create and evaluate local, fingerprinted duplicate-review samples."""

    def __init__(self, backend: DuplicateEvaluationBackend) -> None:
        self._backend = backend

    def export_manifest(
        self,
        output_path: Path,
        *,
        options: EvaluationOptions = EvaluationOptions(),
    ) -> dict[str, Any]:
        options.validate()
        scope = self._eligible_paths()
        if not scope:
            raise ValueError("The database has no indexed image vectors to evaluate")

        search_info = self._backend.prepare_duplicate_search(
            scope, nprobe=options.nprobe,
        )
        self._backend.validate_duplicate_search()
        anchors = sorted(scope)
        selected_anchors = random.Random(options.seed).sample(
            anchors, min(options.anchor_count, len(anchors)),
        )
        samples: list[dict[str, Any]] = []
        anchor_evidence: list[dict[str, Any]] = []
        fingerprints: dict[str, str] = {}

        def fingerprint(path: str) -> str:
            if path not in fingerprints:
                _identity, checksum = fingerprint_file(Path(path))
                fingerprints[path] = checksum
            return fingerprints[path]

        for anchor in selected_anchors:
            query_views = self._backend.get_view_vectors(anchor)
            if not query_views:
                raise ValueError(f"Stored image vectors are unavailable for {anchor}")

            ann = self._backend.duplicate_candidates(
                anchor,
                nearest_neighbors=options.nearest_neighbors,
                nprobe=options.nprobe,
            )
            ann_scores = self._validated_scores(
                ((item.path, item.similarity) for item in ann.neighbors),
                scope,
                anchor,
            )
            oracle_scores = self._exact_scores(
                query_views.values(),
                scope - {anchor},
                threshold=options.similarity_threshold,
            )
            hard_negative_scores = self._hard_negative_scores(
                query_views.values(),
                scope - {anchor},
                options.similarity_threshold,
                options.hard_negatives_per_anchor,
            )
            threshold_candidates = {
                path for path, score in ann_scores.items()
                if score >= options.similarity_threshold
            }
            oracle_paths = set(oracle_scores)
            anchor_evidence.append({
                "anchor_path": anchor,
                "oracle_matches": [
                    {"path": path, "similarity": oracle_scores[path]}
                    for path in sorted(oracle_paths)
                ],
                "ann_candidates": [
                    {"path": path, "similarity": ann_scores[path]}
                    for path in sorted(ann_scores)
                ],
                "ann_threshold_matches": sorted(threshold_candidates),
                "vector_candidates": ann.vector_candidates,
                "image_candidates": ann.image_candidates,
                "vector_limit": ann.vector_limit,
                "saturated": ann.saturated,
            })

            review_paths = set(ann_scores) | oracle_paths | set(hard_negative_scores)
            for candidate in sorted(review_paths):
                similarity = max(
                    ann_scores.get(candidate, -1.0),
                    oracle_scores.get(candidate, -1.0),
                    hard_negative_scores.get(candidate, -1.0),
                )
                sources = []
                if candidate in ann_scores:
                    sources.append("ann")
                if candidate in oracle_paths:
                    sources.append("oracle")
                if candidate in hard_negative_scores:
                    sources.append("hard_negative")
                samples.append({
                    "anchor_path": anchor,
                    "candidate_path": candidate,
                    "anchor_sha256": fingerprint(anchor),
                    "candidate_sha256": fingerprint(candidate),
                    "profile": search_info.profile,
                    "revision": search_info.revision,
                    "similarity": similarity,
                    "sources": sources,
                    "label": "pending",
                    "strata": [],
                })

        self._backend.validate_duplicate_search()
        manifest: dict[str, Any] = {
            "manifest_version": _MANIFEST_VERSION,
            "seed": options.seed,
            "parameters": asdict(options),
            "search_info": asdict(search_info),
            "scope_count": len(scope),
            "anchor_evidence": anchor_evidence,
            "samples": samples,
            "review_instructions": (
                "Set each sample label to duplicate, not_duplicate, or unsure. "
                "Optionally add applicable stratum tags: true_copy, recompression, "
                "resized_or_edited, crop, similar_subject_hard_negative, sparse_scope, "
                "dense_family, or other. "
                "Keep paths, fingerprints, profile, revision, and oracle evidence unchanged."
            ),
        }
        _write_json(output_path, manifest)
        return manifest

    def evaluate_manifest(
        self,
        manifest_path: Path,
        output_path: Path,
    ) -> dict[str, Any]:
        manifest = _read_json(manifest_path)
        scope = self._eligible_paths()
        self._validate_manifest(manifest, scope)

        parameters = EvaluationOptions(**manifest["parameters"])
        current_info = self._backend.prepare_duplicate_search(
            scope, nprobe=parameters.nprobe,
        )
        self._backend.validate_duplicate_search()
        saved_info = manifest["search_info"]
        if (
            current_info.profile != saved_info["profile"]
            or current_info.revision != saved_info["revision"]
            or current_info.scope_count != saved_info["scope_count"]
            or current_info.scope_count != manifest["scope_count"]
            or len(scope) != manifest["scope_count"]
        ):
            raise ValueError("The index profile, revision, or eligible scope changed since export")

        for sample in manifest["samples"]:
            if (
                sample["profile"] != current_info.profile
                or sample["revision"] != current_info.revision
            ):
                raise ValueError("A sample has mismatched profile or revision metadata")
            anchor = sample["anchor_path"]
            candidate = sample["candidate_path"]
            if anchor not in scope or candidate not in scope or anchor == candidate:
                raise ValueError("A sample path is outside the current eligible index")
            for path, key in ((anchor, "anchor_sha256"), (candidate, "candidate_sha256")):
                _identity, current_checksum = fingerprint_file(Path(path))
                if current_checksum != sample[key]:
                    raise ValueError(f"Sample file changed since export: {path}")
        self._backend.validate_duplicate_search()

        split_names, group_ids = _family_safe_splits(manifest["samples"], manifest["seed"])
        report: dict[str, Any] = {
            "manifest_version": _MANIFEST_VERSION,
            "profile": current_info.profile,
            "revision": current_info.revision,
            "threshold": parameters.similarity_threshold,
            "parameters": asdict(parameters),
            "search_info": asdict(current_info),
            "target_candidate_retention": _TARGET_RETENTION,
            "scope_count": len(scope),
            "anchor_count": len(manifest["anchor_evidence"]),
            "anchors_with_review_pairs": len({
                item["anchor_path"] for item in manifest["samples"]
            }),
            "sample_count": len(manifest["samples"]),
            "label_counts": _label_counts(manifest["samples"]),
            "strata_counts": _strata_counts(manifest["samples"]),
            "splits": {},
            "limitations": [
                "This is a local convenience sample, not a probability sample of the library.",
                "No library-wide accuracy or confidence claim is supported by these results.",
                "Human-labeled semantic metrics apply the threshold to exact pair scores; "
                "ANN discovery misses are measured separately as candidate retention.",
                "Candidate retention measures ANN coverage of exact threshold-qualified "
                "image matches; it is not human-labeled semantic accuracy.",
            ],
        }
        for split in ("calibration", "held_out"):
            sample_indices = [
                index for index, name in enumerate(split_names) if name == split
            ]
            samples = [manifest["samples"][index] for index in sample_indices]
            anchor_splits = {
                sample["anchor_path"]: name
                for sample, name in zip(manifest["samples"], split_names)
            }
            anchors = [
                anchor for anchor in manifest["anchor_evidence"]
                if anchor_splits.get(anchor["anchor_path"]) == split
            ]
            retention_numerator = 0
            retention_denominator = 0
            for anchor in anchors:
                oracle = {item["path"] for item in anchor["oracle_matches"]}
                retained = set(anchor["ann_threshold_matches"])
                retention_numerator += len(oracle & retained)
                retention_denominator += len(oracle)
            semantic = _semantic_metrics(samples, parameters.similarity_threshold)
            retention = (
                retention_numerator / retention_denominator
                if retention_denominator else None
            )
            report["splits"][split] = {
                "independent_groups": len({
                    group_ids[index]
                    for index in sample_indices
                }),
                "sample_count": len(samples),
                "candidate_retention": {
                    "retained_oracle_matches": retention_numerator,
                    "oracle_matches": retention_denominator,
                    "rate": retention,
                    "target_met": retention is not None and retention >= _TARGET_RETENTION,
                },
                "human_labeled_semantics": semantic,
                "strata": _strata_metrics(samples, parameters.similarity_threshold),
            }
        _write_json(output_path, report)
        return report

    def _eligible_paths(self) -> set[str]:
        from .image_utils import is_video_file

        return {
            path for path in self._backend.get_indexed_paths()
            if not is_video_file(Path(path))
        }

    @staticmethod
    def _validated_scores(
        pairs: Any,
        scope: set[str],
        anchor: str,
    ) -> dict[str, float]:
        scores: dict[str, float] = {}
        for path, raw_score in pairs:
            score = float(raw_score)
            if path not in scope or path == anchor:
                raise ValueError("Duplicate search returned an out-of-scope or self candidate")
            if not math.isfinite(score) or not -1 <= score <= 1:
                raise ValueError("Duplicate search returned an invalid cosine similarity")
            scores[path] = max(score, scores.get(path, -1.0))
        return scores

    def _exact_scores(
        self,
        query_views: Any,
        allowed_paths: set[str],
        *,
        threshold: float,
    ) -> dict[str, float]:
        scores: dict[str, float] = {}
        for vector in query_views:
            for path, score in self._backend.search_filtered(
                vector, allowed_paths, top_k=None, threshold=threshold,
            ):
                if path not in allowed_paths:
                    raise ValueError("Exact search returned a path outside the oracle scope")
                score_value = float(score)
                if not math.isfinite(score_value) or not -1 <= score_value <= 1:
                    raise ValueError("Exact search returned an invalid cosine similarity")
                scores[path] = max(score_value, scores.get(path, -1.0))
        return scores

    def _hard_negative_scores(
        self,
        query_views: Any,
        allowed_paths: set[str],
        threshold: float,
        limit: int,
    ) -> dict[str, float]:
        if not limit:
            return {}
        scores: dict[str, float] = {}
        for vector in query_views:
            for path, score in self._backend.search_filtered(
                vector, allowed_paths, top_k=max(limit * 4, limit), threshold=-1,
            ):
                value = float(score)
                if path not in allowed_paths:
                    raise ValueError(
                        "Hard-negative search returned a path outside the oracle scope"
                    )
                if not math.isfinite(value) or not -1 <= value <= 1:
                    raise ValueError("Hard-negative search returned an invalid similarity")
                scores[path] = max(value, scores.get(path, -1.0))
        negatives = [
            (path, score) for path, score in scores.items()
            if score < threshold
        ]
        return dict(sorted(negatives, key=lambda item: (-item[1], item[0]))[:limit])

    @staticmethod
    def _validate_manifest(manifest: Any, scope: set[str]) -> None:
        if not isinstance(manifest, dict) or manifest.get("manifest_version") != _MANIFEST_VERSION:
            raise ValueError("Unsupported or malformed evaluation manifest")
        try:
            options = EvaluationOptions(**manifest["parameters"])
            options.validate()
            if type(manifest["seed"]) is not int or manifest["seed"] != options.seed:
                raise TypeError
            info = manifest["search_info"]
            if (
                not isinstance(info["profile"], str)
                or type(info["revision"]) is not int
            ):
                raise TypeError
            if type(manifest["scope_count"]) is not int or manifest["scope_count"] < 0:
                raise TypeError
            samples = manifest["samples"]
            evidence = manifest["anchor_evidence"]
            if not isinstance(samples, list) or not isinstance(evidence, list):
                raise TypeError
            anchors = {item["anchor_path"] for item in evidence}
            if any(path not in scope for path in anchors):
                raise ValueError("Manifest anchor is no longer in the eligible index")
            seen: set[tuple[str, str]] = set()
            for sample in samples:
                if not isinstance(sample, dict):
                    raise TypeError
                if sample["label"] not in _LABELS:
                    raise ValueError("Labels must be pending, duplicate, not_duplicate, or unsure")
                if (
                    not isinstance(sample.get("strata"), list)
                    or any(tag not in _STRATA for tag in sample["strata"])
                    or len(sample["strata"]) != len(set(sample["strata"]))
                ):
                    raise ValueError("Sample strata contain an unsupported or duplicate tag")
                pair = sample["anchor_path"], sample["candidate_path"]
                if pair in seen or pair[0] not in anchors:
                    raise ValueError("Manifest contains duplicate or mismatched sample pairs")
                seen.add(pair)
                for key in ("anchor_sha256", "candidate_sha256", "profile", "revision", "sources"):
                    if key not in sample:
                        raise ValueError(f"Manifest sample is missing {key}")
                if (
                    not isinstance(sample["anchor_path"], str)
                    or not isinstance(sample["candidate_path"], str)
                    or not isinstance(sample["sources"], list)
                    or any(source not in _SOURCES for source in sample["sources"])
                    or len(sample["sources"]) != len(set(sample["sources"]))
                    or not isinstance(sample["similarity"], (int, float))
                    or isinstance(sample["similarity"], bool)
                    or not math.isfinite(sample["similarity"])
                    or not -1 <= sample["similarity"] <= 1
                    or not isinstance(sample["profile"], str)
                    or type(sample["revision"]) is not int
                    or any(
                        not isinstance(sample[key], str)
                        or len(sample[key]) != 64
                        or any(char not in "0123456789abcdef" for char in sample[key])
                        for key in ("anchor_sha256", "candidate_sha256")
                    )
                ):
                    raise ValueError("Manifest sample has invalid path, source, or score data")
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ValueError) and str(exc).startswith(("Labels", "Manifest", "A ")):
                raise
            raise ValueError("Malformed duplicate-evaluation manifest") from exc


def _family_safe_splits(
    samples: list[dict[str, Any]],
    seed: int,
) -> tuple[list[str], list[int]]:
    """Keep samples sharing an image or observed duplicate family together."""
    parent: dict[str, str] = {}

    def find(path: str) -> str:
        parent.setdefault(path, path)
        if parent[path] != path:
            parent[path] = find(parent[path])
        return parent[path]

    def union(first: str, second: str) -> None:
        root_first, root_second = find(first), find(second)
        if root_first != root_second:
            parent[max(root_first, root_second)] = min(root_first, root_second)

    for sample in samples:
        find(sample["anchor_path"])
        find(sample["candidate_path"])
        if sample["label"] == "duplicate" or "oracle" in sample.get("sources", []):
            union(sample["anchor_path"], sample["candidate_path"])

    paths_by_sample = [
        (find(item["anchor_path"]), find(item["candidate_path"]))
        for item in samples
    ]
    group_parent = list(range(len(samples)))

    def group_find(index: int) -> int:
        if group_parent[index] != index:
            group_parent[index] = group_find(group_parent[index])
        return group_parent[index]

    owner: dict[str, int] = {}
    for index, roots in enumerate(paths_by_sample):
        for root in roots:
            if root in owner:
                first, second = group_find(index), group_find(owner[root])
                group_parent[max(first, second)] = min(first, second)
            else:
                owner[root] = index
    members: dict[int, set[str]] = defaultdict(set)
    for index, sample in enumerate(samples):
        root = group_find(index)
        members[root].update((sample["anchor_path"], sample["candidate_path"]))

    split_by_group: dict[int, str] = {}
    splits = []
    group_ids = []
    for index in range(len(samples)):
        root = group_find(index)
        group_ids.append(root)
        if root in split_by_group:
            splits.append(split_by_group[root])
            continue
        key = f"{seed}\0" + "\0".join(sorted(members[root]))
        holdout = int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) % 5 == 0
        split_by_group[root] = "held_out" if holdout else "calibration"
        splits.append(split_by_group[root])
    if len(set(splits)) == 1 and len(members) > 1:
        # Deterministically reserve one whole independent group for held-out use.
        ordered = sorted(
            members,
            key=lambda root: hashlib.sha256(
                (str(seed) + "\0" + "\0".join(sorted(members[root]))).encode("utf-8")
            ).hexdigest(),
        )
        reserved = ordered[0]
        splits = [
            "held_out" if group_find(index) == reserved else "calibration"
            for index in range(len(samples))
        ]
    return splits, group_ids


def _semantic_metrics(
    samples: list[dict[str, Any]],
    threshold: float,
) -> dict[str, Any]:
    labeled = [item for item in samples if item["label"] in {"duplicate", "not_duplicate"}]
    true_positive = sum(
        item["label"] == "duplicate" and item["similarity"] >= threshold for item in labeled
    )
    false_positive = sum(
        item["label"] == "not_duplicate" and item["similarity"] >= threshold for item in labeled
    )
    false_negative = sum(
        item["label"] == "duplicate" and item["similarity"] < threshold for item in labeled
    )
    predicted_positive = true_positive + false_positive
    actual_positive = true_positive + false_negative
    return {
        "labeled_pairs": len(labeled),
        "unsure_pairs": sum(item["label"] == "unsure" for item in samples),
        "pending_pairs": sum(item["label"] == "pending" for item in samples),
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "precision": true_positive / predicted_positive if predicted_positive else None,
        "recall": true_positive / actual_positive if actual_positive else None,
    }


def _label_counts(samples: list[dict[str, Any]]) -> dict[str, int]:
    return {label: sum(item["label"] == label for item in samples) for label in sorted(_LABELS)}


def _strata_counts(samples: list[dict[str, Any]]) -> dict[str, int]:
    return {
        tag: sum(tag in item["strata"] for item in samples)
        for tag in sorted(_STRATA)
    } | {"unclassified": sum(not item["strata"] for item in samples)}


def _strata_metrics(samples: list[dict[str, Any]], threshold: float) -> dict[str, Any]:
    return {
        tag: {
            "sample_count": sum(tag in item["strata"] for item in samples),
            "human_labeled_semantics": _semantic_metrics(
                [item for item in samples if tag in item["strata"]], threshold,
            ),
        }
        for tag in sorted(_STRATA)
    } | {
        "unclassified": {
            "sample_count": sum(not item["strata"] for item in samples),
            "human_labeled_semantics": _semantic_metrics(
                [item for item in samples if not item["strata"]], threshold,
            ),
        },
    }


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
