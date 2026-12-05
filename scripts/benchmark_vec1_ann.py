"""Benchmark synthetic duplicate candidates through the production Vec1 API."""
from __future__ import annotations

import argparse
import cProfile
import json
import math
import os
import platform
import pstats
import random
import stat
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping

import numpy as np
from PIL import Image

from exif_turbo.data.ai_vec1_repository import AiVec1Repository
from exif_turbo.data.duplicate_review_repository import DuplicateReviewRepository
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.indexing.duplicate_scan import DuplicateScanService
from exif_turbo.models.ai_model_profile import DEFAULT_AI_MODEL_PROFILE

_DATABASE_KEY = "synthetic-vec1-benchmark-only"
_DEFAULT_NEIGHBORS = (5, 20, 100)
_DEFAULT_NPROBES = (0.02, 0.08, 0.25, 1.0)
_DEFAULT_THRESHOLDS = (0.90, 0.95)


def candidate_retention(
    oracle_by_anchor: Mapping[str, set[str]],
    candidate_scores_by_anchor: Mapping[str, Mapping[str, float]],
    *,
    threshold: float,
) -> dict[str, int | float | None | bool]:
    """Measure returned threshold matches over every exact oracle match."""
    oracle_count = sum(len(paths) for paths in oracle_by_anchor.values())
    retained_count = 0
    for anchor, expected in oracle_by_anchor.items():
        candidates = candidate_scores_by_anchor.get(anchor, {})
        retained = {
            path for path, similarity in candidates.items()
            if similarity >= threshold
        }
        retained_count += len(expected & retained)
    rate = retained_count / oracle_count if oracle_count else None
    return {
        "retained_oracle_matches": retained_count,
        "oracle_matches": oracle_count,
        "rate": rate,
        "target_99_percent_met": rate is not None and rate >= 0.99,
    }


def _csv_ints(value: str) -> tuple[int, ...]:
    try:
        values = tuple(int(part.strip()) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected comma-separated integers") from exc
    if not values or any(item <= 0 or item > 1000 for item in values):
        raise argparse.ArgumentTypeError("neighbor counts must be between 1 and 1000")
    if len(set(values)) != len(values):
        raise argparse.ArgumentTypeError("neighbor counts must not contain duplicates")
    return values


def _csv_floats(value: str) -> tuple[float, ...]:
    try:
        values = tuple(float(part.strip()) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected comma-separated numbers") from exc
    if not values or any(not math.isfinite(item) for item in values):
        raise argparse.ArgumentTypeError("values must be finite")
    if len(set(values)) != len(values):
        raise argparse.ArgumentTypeError("values must not contain duplicates")
    return values


def _memory_snapshot() -> dict[str, int | None]:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        kernel = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
        process_handle = kernel.GetCurrentProcess
        process_handle.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("Psapi.dll", use_last_error=True)
        get_memory_info = psapi.GetProcessMemoryInfo
        get_memory_info.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(ProcessMemoryCounters),
            wintypes.DWORD,
        )
        get_memory_info.restype = wintypes.BOOL
        if not get_memory_info(
            process_handle(), ctypes.byref(counters), ctypes.sizeof(counters),
        ):
            return {"rss_bytes": None, "peak_rss_bytes": None}
        return {
            "rss_bytes": int(counters.WorkingSetSize),
            "peak_rss_bytes": int(counters.PeakWorkingSetSize),
        }

    try:
        values = {}
        for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
            if line.startswith(("VmRSS:", "VmHWM:")):
                key, raw_value, _unit = line.split()
                values[key.rstrip(":")] = int(raw_value) * 1024
        return {
            "rss_bytes": values.get("VmRSS"),
            "peak_rss_bytes": values.get("VmHWM"),
        }
    except (OSError, ValueError):
        return {"rss_bytes": None, "peak_rss_bytes": None}


def _database_bytes(db_path: Path) -> int:
    return sum(
        path.stat().st_size
        for path in db_path.parent.glob(f"{db_path.name}*")
        if path.is_file()
    )


def _stat_identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _create_owned_media(
    media_dir: Path,
    image_paths: list[str],
    created_files: list[tuple[Path, tuple[int, int]]],
) -> None:
    for index, raw_path in enumerate(image_paths):
        image_path = Path(raw_path)
        color = (index % 256, (index * 17) % 256, (index * 47) % 256)
        with image_path.open("xb") as stream:
            created_files.append((image_path, _stat_identity(os.fstat(stream.fileno()))))
            with Image.new("RGB", (16, 16), color) as image:
                image.save(stream, format="JPEG", quality=75)


def _cleanup_owned_media(
    media_dir: Path | None,
    directory_identity: tuple[int, int] | None,
    created_files: list[tuple[Path, tuple[int, int]]],
) -> None:
    for path, identity in created_files:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and _stat_identity(info) == identity:
            try:
                path.unlink()
            except OSError:
                pass
    if media_dir is not None and directory_identity is not None:
        try:
            info = media_dir.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISDIR(info.st_mode) and _stat_identity(info) == directory_identity:
            try:
                media_dir.rmdir()
            except OSError:
                pass


def _scan_profile_summary(profiler: cProfile.Profile) -> dict[str, Any]:
    stats = pstats.Stats(profiler).stats  # pyright: ignore[reportAttributeAccessIssue]  # CPython profiling data
    fingerprint_calls = 0
    fingerprint_seconds = 0.0
    repository_calls: dict[str, dict[str, float | int]] = defaultdict(
        lambda: {"calls": 0, "cumulative_seconds": 0.0},
    )
    cluster_calls: dict[str, dict[str, float | int]] = defaultdict(
        lambda: {"calls": 0, "cumulative_seconds": 0.0},
    )
    persistence_functions = {
        "get_or_create",
        "save_visual_pair",
        "add_scan_group",
        "save_scan_metadata",
        "save_cluster",
        "save_representative_audit",
        "finish_scan",
        "find_family_review",
        "get_or_create_family_review",
        "set_family_keeper",
        "set_reference_choice",
        "set_kept_reference",
    }
    for (filename, _line, function), (
        _primitive, calls, _self_time, cumulative, _callers,
    ) in stats.items():
        if function == "fingerprint_file":
            fingerprint_calls += calls
            fingerprint_seconds += cumulative
        if (
            filename.endswith("duplicate_review_repository.py")
            and function in persistence_functions
        ):
            record = repository_calls[function]
            record["calls"] += calls
            record["cumulative_seconds"] += cumulative
        if filename.endswith("duplicate_cluster_audit.py"):
            record = cluster_calls[function]
            record["calls"] += calls
            record["cumulative_seconds"] += cumulative
    return {
        "fingerprint_file": {
            "calls": fingerprint_calls,
            "cumulative_seconds": fingerprint_seconds,
        },
        "duplicate_review_repository": dict(repository_calls),
        "duplicate_cluster_audit": dict(cluster_calls),
    }


def _synthetic_vectors(
    backend: AiVec1Repository,
    image_paths: list[str],
    *,
    views_per_image: int,
    family_size: int,
    batch_images: int,
    seed: int,
) -> tuple[float, float]:
    population_started = time.perf_counter()
    vector_insert_seconds = 0.0
    rng = np.random.default_rng(seed)
    dimension = DEFAULT_AI_MODEL_PROFILE.dimension
    family_count = (len(image_paths) + family_size - 1) // family_size
    family_vectors = rng.standard_normal((family_count, dimension), dtype=np.float32)

    for start in range(0, len(image_paths), batch_images):
        batch_paths = image_paths[start:start + batch_images]
        image_numbers = np.arange(start, start + len(batch_paths), dtype=np.int64)
        family_numbers = image_numbers // family_size
        repeated_families = np.repeat(family_numbers, views_per_image)
        embeddings = family_vectors[repeated_families] + rng.normal(
            0.0,
            0.04,
            size=(len(repeated_families), dimension),
        ).astype(np.float32)
        embeddings /= np.linalg.norm(embeddings, axis=1, keepdims=True)
        paths = [path for path in batch_paths for _ in range(views_per_image)]
        view_ids = [
            f"view-{view_index}"
            for _image in batch_paths
            for view_index in range(views_per_image)
        ]
        insert_started = time.perf_counter()
        backend.add_images(embeddings, paths, view_ids=view_ids)
        vector_insert_seconds += time.perf_counter() - insert_started
    generation_seconds = time.perf_counter() - population_started - vector_insert_seconds
    return generation_seconds, vector_insert_seconds


def _exact_oracle(
    backend: AiVec1Repository,
    anchors: list[str],
    scope: set[str],
    thresholds: tuple[float, ...],
) -> tuple[dict[float, dict[str, set[str]]], dict[float, dict[str, float | int]]]:
    oracle: dict[float, dict[str, set[str]]] = {}
    timings: dict[float, dict[str, float | int]] = {}
    for threshold in thresholds:
        by_anchor: dict[str, set[str]] = {}
        query_durations_ms: list[float] = []
        exact_count = 0
        for anchor in anchors:
            started = time.perf_counter()
            scores: dict[str, float] = {}
            for vector in backend.get_view_vectors(anchor).values():
                for path, score in backend.search_filtered(
                    vector, scope - {anchor}, top_k=None, threshold=threshold,
                ):
                    scores[path] = max(score, scores.get(path, -1.0))
            query_durations_ms.append((time.perf_counter() - started) * 1000)
            matches = {
                path for path, score in scores.items()
                if score >= threshold
            }
            by_anchor[anchor] = matches
            exact_count += len(matches)
        oracle[threshold] = by_anchor
        timings[threshold] = {
            "sampled_anchors": len(anchors),
            "oracle_matches": exact_count,
            "total_seconds": sum(query_durations_ms) / 1000,
            "p50_anchor_ms": float(np.percentile(query_durations_ms, 50)),
            "p95_anchor_ms": float(np.percentile(query_durations_ms, 95)),
        }
    return oracle, timings


def run_benchmark(
    *,
    extension: Path,
    work_dir: Path,
    vector_count: int,
    views_per_image: int,
    anchors_count: int,
    neighbor_counts: tuple[int, ...],
    nprobes: tuple[float, ...],
    thresholds: tuple[float, ...],
    family_size: int,
    batch_images: int,
    scan_images: int,
    seed: int,
    keep_database: bool,
) -> dict[str, Any]:
    if not extension.is_file():
        raise FileNotFoundError(f"Vec1 extension does not exist: {extension}")
    if vector_count <= 0 or views_per_image <= 0 or vector_count % views_per_image:
        raise ValueError("vectors must be positive and divisible by views per image")
    if vector_count < 128:
        training_expected = False
    else:
        training_expected = True
    if anchors_count <= 0 or family_size <= 0 or batch_images <= 0:
        raise ValueError("anchors, family size, and batch size must be positive")
    if not 0 <= scan_images <= 2048:
        raise ValueError("scan_images must be between 0 and 2048")
    if any(not 0 < value <= 1 for value in nprobes):
        raise ValueError("nprobe values must be fractions between 0 and 1")
    if any(not -1 <= value <= 1 for value in thresholds):
        raise ValueError("similarity thresholds must be between -1 and 1")
    resolved_cwd = Path.cwd().resolve()
    work_dir = work_dir.resolve()
    if not work_dir.is_relative_to(resolved_cwd):
        raise ValueError("--work-dir must be inside the current project directory")
    work_dir.mkdir(parents=True, exist_ok=True)
    db_path = work_dir / f".duplicate-ann-benchmark-{os.getpid()}.db"
    if db_path.exists():
        raise FileExistsError(f"Benchmark database already exists: {db_path}")

    total_started = time.perf_counter()
    memory: dict[str, Any] = {"start": _memory_snapshot()}
    image_count = vector_count // views_per_image
    effective_scan_images = min(scan_images, image_count)
    media_dir = work_dir / f"{os.getpid()}-duplicate-ann-benchmark-media"
    image_root = media_dir
    image_paths = [
        str(image_root / f"image-{index:08d}.jpg")
        for index in range(image_count)
    ]
    created_media_files: list[tuple[Path, tuple[int, int]]] = []
    media_dir_identity: tuple[int, int] | None = None
    metadata: ImageIndexRepository | None = None
    backend: AiVec1Repository | None = None
    folders: IndexedFolderRepository | None = None
    report: dict[str, Any] = {}
    try:
        media_folder_id: int | None = None
        image_set_id: int | None = None
        if effective_scan_images:
            media_dir.mkdir()
            media_dir_identity = _stat_identity(media_dir.lstat())
            _create_owned_media(
                media_dir,
                image_paths[:effective_scan_images],
                created_media_files,
            )

        metadata_started = time.perf_counter()
        metadata = ImageIndexRepository(db_path, key=_DATABASE_KEY)
        if effective_scan_images:
            folders = IndexedFolderRepository(db_path, key=_DATABASE_KEY)
            media_folder_id = folders.add(str(media_dir)).id
        for start in range(0, image_count, batch_images):
            items = [
                (
                    path,
                    Path(path).name,
                    1.0,
                    Path(path).stat().st_size if index < effective_scan_images else 1,
                    {},
                    "",
                    media_folder_id,
                    None,
                )
                for index, path in enumerate(
                    image_paths[start:start + batch_images], start=start,
                )
            ]
            metadata.upsert_images_batch(items)
        metadata_insert_seconds = time.perf_counter() - metadata_started
        reviews = DuplicateReviewRepository(metadata)
        if effective_scan_images:
            image_set_id = metadata.create_image_set(
                f"benchmark scan {os.getpid()}",
            )
            added_to_set = metadata.add_images_to_set(
                image_set_id, image_paths[:effective_scan_images],
            )
            if added_to_set != effective_scan_images:
                raise RuntimeError("The temporary image-set scope did not include every scan image")

        backend = AiVec1Repository(db_path, _DATABASE_KEY, extension)
        backend.load()
        vector_generation_seconds, vector_insert_seconds = _synthetic_vectors(
            backend,
            image_paths,
            views_per_image=views_per_image,
            family_size=family_size,
            batch_images=batch_images,
            seed=seed,
        )
        memory["after_vector_insert"] = _memory_snapshot()

        training_seconds: float | None = None
        training_phases: dict[str, float] = {}
        if training_expected:
            training_started = time.perf_counter()

            def on_training_progress(stage: str) -> None:
                now = time.perf_counter()
                if stage == "training":
                    training_phases["training_started_at"] = now
                elif stage == "rebuilding":
                    training_started_at = training_phases.pop("training_started_at", now)
                    training_phases["vec1_training_seconds"] = now - training_started_at
                    training_phases["rebuild_started_at"] = now
                elif stage == "rebuilt":
                    rebuild_started_at = training_phases.pop("rebuild_started_at", now)
                    training_phases["vec1_rebuild_seconds"] = now - rebuild_started_at

            backend.train_index(on_progress=on_training_progress)
            training_seconds = time.perf_counter() - training_started
            training_phases = {
                name: duration for name, duration in training_phases.items()
                if name.endswith("_seconds")
            }
            training_phases["train_index_total_seconds"] = training_seconds
            training_phases["transaction_and_validation_seconds"] = max(
                0.0,
                training_seconds
                - training_phases.get("vec1_training_seconds", 0.0)
                - training_phases.get("vec1_rebuild_seconds", 0.0),
            )
        memory["after_training"] = _memory_snapshot()

        rng = random.Random(seed)
        anchors = sorted(rng.sample(image_paths, min(anchors_count, image_count)))
        scope = set(image_paths)
        oracle, exact_timings = _exact_oracle(
            backend, anchors, scope, thresholds,
        )
        result_rows: list[dict[str, Any]] = []
        training_info = None
        for nprobe in nprobes:
            prepare_started = time.perf_counter()
            search_info = backend.prepare_duplicate_search(scope, nprobe=nprobe)
            backend.validate_duplicate_search()
            prepare_seconds = time.perf_counter() - prepare_started
            if training_info is None:
                training_info = search_info

            for neighbor_count in neighbor_counts:
                candidate_scores: dict[str, dict[str, float]] = {}
                anchor_durations_ms: list[float] = []
                vector_candidate_total = 0
                image_candidate_total = 0
                vector_limit_max = 0
                saturated_queries = 0
                candidate_total = 0
                rerank_durations_ms: list[float] = []
                max_score_difference = 0.0
                for anchor in anchors:
                    query_started = time.perf_counter()
                    result = backend.duplicate_candidates(
                        anchor,
                        nearest_neighbors=neighbor_count,
                        nprobe=nprobe,
                    )
                    anchor_durations_ms.append((time.perf_counter() - query_started) * 1000)
                    candidate_scores[anchor] = {
                        item.path: item.similarity for item in result.neighbors
                    }
                    for item in result.neighbors:
                        rerank_started = time.perf_counter()
                        exact = backend.exact_duplicate_similarity(anchor, item.path)
                        rerank_durations_ms.append(
                            (time.perf_counter() - rerank_started) * 1000
                        )
                        if exact is None:
                            raise RuntimeError(
                                "Exact pair reranking lost a returned candidate"
                            )
                        score_difference = abs(exact.similarity - item.similarity)
                        if not math.isclose(
                            exact.similarity, item.similarity, rel_tol=0, abs_tol=1e-5,
                        ):
                            raise RuntimeError(
                                "Candidate and exact pair similarities do not agree"
                            )
                        max_score_difference = max(
                            max_score_difference,
                            score_difference,
                        )
                    candidate_total += len(result.neighbors)
                    vector_candidate_total += result.vector_candidates
                    image_candidate_total += result.image_candidates
                    vector_limit_max = max(vector_limit_max, result.vector_limit)
                    saturated_queries += int(result.saturated)

                retentions = {
                    str(threshold): candidate_retention(
                        oracle[threshold],
                        candidate_scores,
                        threshold=threshold,
                    )
                    for threshold in thresholds
                }
                result_rows.append({
                    "nprobe": nprobe,
                    "probe_count": search_info.probe_count,
                    "nearest_neighbors": neighbor_count,
                    "prepare_seconds": prepare_seconds,
                    "candidate_discovery_seconds": sum(anchor_durations_ms) / 1000,
                    "candidate_p50_anchor_ms": float(np.percentile(anchor_durations_ms, 50)),
                    "candidate_p95_anchor_ms": float(np.percentile(anchor_durations_ms, 95)),
                    "standalone_exact_pair_rerank_seconds": (
                        sum(rerank_durations_ms) / 1000
                    ),
                    "exact_pair_p50_ms": (
                        float(np.percentile(rerank_durations_ms, 50))
                        if rerank_durations_ms else None
                    ),
                    "exact_pair_p95_ms": (
                        float(np.percentile(rerank_durations_ms, 95))
                        if rerank_durations_ms else None
                    ),
                    "max_api_rerank_score_difference": max_score_difference,
                    "candidate_results": candidate_total,
                    "mean_candidates_per_anchor": candidate_total / len(anchors),
                    "mean_vector_candidates": vector_candidate_total / len(anchors),
                    "mean_image_candidates": image_candidate_total / len(anchors),
                    "maximum_vector_limit": vector_limit_max,
                    "saturated_queries": saturated_queries,
                    "retention_by_threshold": retentions,
                })
        backend.validate_duplicate_search()
        save_started = time.perf_counter()
        backend.save()
        final_save_seconds = time.perf_counter() - save_started
        memory["after_evaluation"] = _memory_snapshot()
        harness_end_to_end_seconds = time.perf_counter() - total_started

        full_scan: dict[str, Any]
        if effective_scan_images:
            if (
                folders is None or metadata is None or image_set_id is None
                or media_folder_id is None
            ):
                raise RuntimeError("The bounded scan scope was not initialized")
            progress_by_stage: dict[str, dict[str, int]] = {}

            def on_scan_progress(stage: str, done: int, total: int) -> None:
                progress = progress_by_stage.setdefault(
                    stage, {"updates": 0, "last_done": 0, "last_total": 0},
                )
                progress["updates"] += 1
                progress["last_done"] = done
                progress["last_total"] = total

            service = DuplicateScanService(
                metadata,
                folders,
                reviews,
            )
            profiler = cProfile.Profile()
            scan_started = time.perf_counter()
            profiler.enable()
            try:
                scan_result = service.scan(
                    folder_ids=[media_folder_id],
                    set_ids=[image_set_id],
                    exact=False,
                    likely=False,
                    visual_backend=backend,
                    minimum_similarity=thresholds[0],
                    nearest_neighbors=neighbor_counts[0],
                    on_progress=on_scan_progress,
                )
            finally:
                profiler.disable()
            full_scan_seconds = time.perf_counter() - scan_started
            cluster_ids = {
                group.cluster_id for group in scan_result.groups
                if group.cluster_id is not None
            }
            summaries = [
                reviews.cluster_summary(scan_result.scan_id, cluster_id)
                for cluster_id in cluster_ids
            ]
            failed_audits = sum(item.failed for item in summaries)
            unknown_audits = sum(item.unknown for item in summaries)
            total_audits = sum(item.total for item in summaries)
            metadata_commit_started = time.perf_counter()
            metadata.conn.commit()
            backend.save()
            post_scan_persistence_seconds = time.perf_counter() - metadata_commit_started
            full_scan = {
                "status": "canceled" if scan_result.canceled else "completed",
                "scan_images_requested": scan_images,
                "scan_images_effective": effective_scan_images,
                "selected_set_members": effective_scan_images,
                "processed_images": scan_result.ai_covered,
                "eligible_images": scan_result.ai_total,
                "group_count": len(scan_result.groups),
                "pair_evidence_groups": sum(
                    group.evidence is not None for group in scan_result.groups
                ),
                "cluster_count": len(cluster_ids),
                "representative_audits": {
                    "total": total_audits,
                    "pass": total_audits - failed_audits - unknown_audits,
                    "fail": failed_audits,
                    "unknown": unknown_audits,
                },
                "issue_count": len(scan_result.issues),
                "scan_id": scan_result.scan_id,
                "parameters": {
                    "nearest_neighbors": neighbor_counts[0],
                    "similarity_threshold": thresholds[0],
                    "nprobe": 0.08,
                    "nprobe_source": "DuplicateScanService default",
                    "first_sweep_nprobe": nprobes[0],
                },
                "duration_seconds": full_scan_seconds,
                "progress_phases": progress_by_stage,
                "profiled_calls": _scan_profile_summary(profiler),
                "post_scan_persistence_seconds": post_scan_persistence_seconds,
                "cprofile_disclosure": (
                    "The full-scan duration includes cProfile overhead; per-function "
                    "cumulative times are diagnostic and not additive."
                ),
            }
        else:
            full_scan = {
                "status": "skipped_scan_images_zero",
                "scan_images_requested": 0,
                "scan_images_effective": 0,
                "duration_seconds": 0.0,
                "progress_phases": {},
                "profiled_calls": None,
                "parameters": None,
            }
        memory["after_full_scan"] = _memory_snapshot()

        report = {
            "benchmark": "production duplicate candidate API",
            "platform": platform.platform(),
            "python": platform.python_version(),
            "seed": seed,
            "synthetic_data": {
                "images": image_count,
                "vectors": vector_count,
                "views_per_image": views_per_image,
                "family_size": family_size,
                "family_noise_stddev": 0.04,
                "dimensions": DEFAULT_AI_MODEL_PROFILE.dimension,
                "sampled_anchors": len(anchors),
                "scope_images": len(scope),
            },
            "index": {
                "algorithm": training_info.algorithm if training_info else None,
                "profile": training_info.profile if training_info else None,
                "nbucket": training_info.nbucket if training_info else None,
                "training_parameters": {
                    "codesize": training_info.codesize if training_info else None,
                    "distance": "cosine",
                    "quantizer": training_info.quantizer if training_info else None,
                    "training_vector_count": (
                        training_info.training_vector_count if training_info else None
                    ),
                    "training_revision": (
                        training_info.training_revision if training_info else None
                    ),
                },
                "training_phase_seconds": training_phases,
                "bucket_comparison": (
                    "not performed; bucket count is selected by the existing "
                    "train_index API and has no override"
                ),
            },
            "timings": {
                "metadata_insert_seconds": metadata_insert_seconds,
                "synthetic_vector_generation_seconds": vector_generation_seconds,
                "vector_insert_persistence_seconds": vector_insert_seconds,
                "training_seconds": training_seconds,
                "exact_oracle_by_threshold": {
                    str(threshold): exact_timings[threshold]
                    for threshold in thresholds
                },
                "final_save_seconds": final_save_seconds,
                "configurations": result_rows,
                "end_to_end_seconds": harness_end_to_end_seconds,
            },
            "timing_notes": [
                "end_to_end_seconds is the benchmark harness through parameter sweeps "
                "and excludes full_duplicate_scan.",
                "candidate_discovery_seconds measures duplicate_candidates end to end, "
                "including its built-in exact image-level rerank.",
                "standalone_exact_pair_rerank_seconds separately times "
                "exact_duplicate_similarity over the same returned pairs.",
                "exact_oracle_by_threshold times exhaustive full-eligible-scope "
                "search_filtered queries for sampled anchors.",
            ],
            "memory": memory,
            "full_duplicate_scan": full_scan,
            "limitations": [
                "Synthetic family-plus-noise vectors validate the pipeline and scaling, "
                "not real-image ANN recall or duplicate semantics.",
                "Candidate retention is measured against exact stored-vector matches "
                "for sampled anchors only.",
            ],
        }
    finally:
        close_started = time.perf_counter()
        if folders is not None:
            folders.close()
        if metadata is not None:
            metadata.close()
        if backend is not None:
            backend.close()
        close_seconds = time.perf_counter() - close_started
        memory["after_close"] = _memory_snapshot()
        database_bytes = _database_bytes(db_path) if db_path.exists() else 0
        if not keep_database:
            for suffix in ("", "-wal", "-shm"):
                db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
        _cleanup_owned_media(
            media_dir if effective_scan_images else None,
            media_dir_identity,
            created_media_files,
        )

    report["timings"]["close_seconds"] = close_seconds
    report["database_bytes_before_cleanup"] = database_bytes
    report["database_path"] = str(db_path) if keep_database else None
    report["database_retained"] = keep_database
    report["memory"] = memory
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extension", type=Path, required=True)
    parser.add_argument(
        "--work-dir", type=Path, default=Path("build") / "duplicate-ann-benchmark",
        help="Scratch directory inside the project (default: build/duplicate-ann-benchmark)",
    )
    parser.add_argument(
        "--vectors",
        type=int,
        default=4096,
        help="Synthetic vector count (use 200000 for the intended-scale run)",
    )
    parser.add_argument("--views", type=int, default=2, help="Vectors per synthetic image")
    parser.add_argument("--anchors", type=int, default=16, help="Maximum sampled anchors")
    parser.add_argument(
        "--scan-images",
        type=int,
        default=64,
        help="Bounded full-scan subset (0 disables; maximum 2048)",
    )
    parser.add_argument("--neighbors", type=_csv_ints, default=_DEFAULT_NEIGHBORS)
    parser.add_argument("--nprobes", type=_csv_floats, default=_DEFAULT_NPROBES)
    parser.add_argument("--thresholds", type=_csv_floats, default=_DEFAULT_THRESHOLDS)
    parser.add_argument("--family-size", type=int, default=4)
    parser.add_argument("--batch-images", type=int, default=500)
    parser.add_argument("--seed", type=int, default=20261204)
    parser.add_argument("--keep-database", action="store_true")
    args = parser.parse_args()

    if not args.extension.is_file():
        parser.error("--extension must name a Vec1 library")
    if args.vectors <= 0 or args.views <= 0 or args.vectors % args.views:
        parser.error("--vectors must be positive and divisible by --views")
    if not 0 <= args.scan_images <= 2048:
        parser.error("--scan-images must be between 0 and 2048")
    if any(not 0 < nprobe <= 1 for nprobe in args.nprobes):
        parser.error("--nprobes values must be fractions between 0 and 1")
    if any(not -1 <= threshold <= 1 for threshold in args.thresholds):
        parser.error("--thresholds values must be between -1 and 1")
    try:
        report = run_benchmark(
            extension=args.extension,
            work_dir=args.work_dir,
            vector_count=args.vectors,
            views_per_image=args.views,
            anchors_count=args.anchors,
            scan_images=args.scan_images,
            neighbor_counts=args.neighbors,
            nprobes=args.nprobes,
            thresholds=args.thresholds,
            family_size=args.family_size,
            batch_images=args.batch_images,
            seed=args.seed,
            keep_database=args.keep_database,
        )
    except (FileExistsError, FileNotFoundError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
