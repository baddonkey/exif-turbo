from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
import numpy as np
from PIL import Image

from exif_turbo.data.duplicate_review_repository import DuplicateReviewRepository, SavedReviewGroup
from exif_turbo.data.ai_vec1_repository import AiVec1IndexError, AiVec1Repository
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.indexing.duplicate_scan import DuplicateScanService
from exif_turbo.indexing import duplicate_scan
from exif_turbo.indexing.exact_duplicates import FileIdentity
from exif_turbo.indexing.exact_duplicates import fingerprint_file
from exif_turbo.indexing.perceptual_hash import (
    PERCEPTUAL_HASH_VERSION, PerceptualHash, perceptual_hash, perceptual_hash_image,
)
from exif_turbo.models.ai_model_profile import DEFAULT_AI_MODEL_PROFILE
from exif_turbo.utils.preview_cache import CachedPreviewReader, preview_cache_name_from_stamp, preview_dir
from exif_turbo.utils.thumb_cache import thumb_cache_name_from_stamp
from tests.conftest import seed_content_hashes


@pytest.fixture
def native_visual_library(tmp_path: Path) -> Iterator[
    tuple[Path, list[Path], AiVec1Repository, DuplicateReviewRepository, DuplicateScanService]
]:
    extension = os.environ.get("EXIF_TURBO_VEC1_EXTENSION")
    if not extension:
        pytest.skip("EXIF_TURBO_VEC1_EXTENSION is not configured")
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="duplicates-test-password")
    folders = IndexedFolderRepository(db_path, key="duplicates-test-password")
    folder = folders.add(str(tmp_path))
    paths = [tmp_path / f"{name}.jpg" for name in "abc"]
    for path in paths:
        path.write_bytes(path.stem.encode())
        images.upsert_image(str(path), path.name, 0, 1, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
    backend = AiVec1Repository(db_path, "duplicates-test-password", Path(extension))
    backend.load()
    vectors = np.zeros((3, DEFAULT_AI_MODEL_PROFILE.dimension), dtype=np.float32)
    angles = np.deg2rad([0, 20, 40])
    vectors[:, 0], vectors[:, 1] = np.cos(angles), np.sin(angles)
    backend.add_images(vectors, [str(path) for path in paths])
    reviews = DuplicateReviewRepository(images)
    try:
        yield db_path, paths, backend, reviews, DuplicateScanService(images, folders, reviews)
    finally:
        backend.close()
        folders.close()
        images.close()


def test_visual_scan_chain_persists_unique_edges_and_flags_representative_mismatch(
    native_visual_library: tuple[
        Path, list[Path], AiVec1Repository, DuplicateReviewRepository, DuplicateScanService
    ],
) -> None:
    # Arrange
    _db, paths, backend, reviews, service = native_visual_library

    # Act
    result = service.scan(
        exact=False, likely=False, visual_backend=backend, nearest_neighbors=1,
        minimum_similarity=0.90,
    )
    restored = service.reload(result.scan_id)
    cluster = result.groups[0].cluster_id

    # Assert
    assert len(result.groups) == len(restored.groups) == 2
    assert all(group.evidence is not None for group in restored.groups)
    assert len({group.cluster_id for group in restored.groups}) == 1
    assert cluster is not None
    summary = reviews.cluster_summary(result.scan_id, cluster)
    assert summary.representative == str(paths[0])
    assert (summary.failed, summary.unknown, summary.total) == (1, 0, 3)
    assert {audit.path: audit.status for audit in reviews.representative_audits(
        result.scan_id, cluster, [str(path) for path in paths],
    )} == {str(paths[0]): "pass", str(paths[1]): "pass", str(paths[2]): "fail"}
    assert all(set(group.review.choices.values()) == {"undecided"} for group in result.groups)
    metadata = reviews.scan_metadata(result.scan_id)
    assert metadata is not None and metadata["nearest_neighbors"] == 1
    assert metadata["algorithm"] == "tiny-exact-v1"


def test_visual_scan_adjacent_similarity_levels_change_acceptance_not_candidate_budget(
    native_visual_library: tuple[
        Path, list[Path], AiVec1Repository, DuplicateReviewRepository, DuplicateScanService
    ],
) -> None:
    # Arrange
    _db, _paths, backend, reviews, service = native_visual_library

    # Act
    lower = service.scan(
        exact=False, likely=False, visual_backend=backend, minimum_similarity=0.92,
    )
    higher = service.scan(
        exact=False, likely=False, visual_backend=backend, minimum_similarity=0.94,
    )

    # Assert
    assert len(lower.groups) == 2 and not higher.groups
    lower_meta, higher_meta = reviews.scan_metadata(lower.scan_id), reviews.scan_metadata(higher.scan_id)
    assert lower_meta is not None and higher_meta is not None
    assert lower_meta["candidate_images"] == higher_meta["candidate_images"]


def test_visual_scan_cancellation_preserves_edges_and_unknown_audits(
    native_visual_library: tuple[
        Path, list[Path], AiVec1Repository, DuplicateReviewRepository, DuplicateScanService
    ],
) -> None:
    # Arrange
    _db, _paths, backend, reviews, service = native_visual_library
    published: list[SavedReviewGroup] = []

    # Act
    result = service.scan(
        exact=False, likely=False, visual_backend=backend, on_group=published.append,
        cancel_check=lambda: bool(published),
    )

    # Assert
    assert result.canceled and len(result.groups) == 1
    assert result.groups[0].evidence is not None
    cluster = result.groups[0].cluster_id
    assert cluster is not None
    assert reviews.cluster_summary(result.scan_id, cluster).unknown == 2
    assert reviews.get_scan(result.scan_id).state == "canceled"


def test_visual_scan_generation_change_fails_and_reload_blocks_decisions(
    native_visual_library: tuple[
        Path, list[Path], AiVec1Repository, DuplicateReviewRepository, DuplicateScanService
    ],
) -> None:
    # Arrange
    _db, paths, backend, reviews, service = native_visual_library

    def change_index(_group: SavedReviewGroup) -> None:
        backend.delete_images({str(paths[-1])})

    # Act / Assert
    with pytest.raises(AiVec1IndexError, match="changed during duplicate search"):
        service.scan(
            exact=False, likely=False, visual_backend=backend, on_group=change_index,
        )
    scan = reviews.latest_saved_scan()
    assert scan is not None and scan.state == "failed"
    reloaded = service.reload(scan.scan_id)
    assert reloaded.groups and all(group.stale for group in reloaded.groups)
    assert "failed" in reloaded.issues[0].message


def test_scan_selected_folders_compares_across_scope_and_persists_groups(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder_records = []
    paths = []
    for name in ("Originals", "Exports", "Archive"):
        folder = tmp_path / name
        folder.mkdir()
        record = folders.add(str(folder))
        path = folder / f"{name}.jpg"
        path.write_bytes(b"identical")
        images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=record.id)
        seed_content_hashes(images, [path])
        folder_records.append(record)
        paths.append(path)
    reviews = DuplicateReviewRepository(images)
    published: list[SavedReviewGroup] = []
    service = DuplicateScanService(images, folders, reviews)

    # Act
    result = service.scan(
        folder_ids=[folder_records[0].id, folder_records[1].id],
        likely=False, on_group=published.append,
    )
    reviews.keep_all(result.groups[0].review.key)
    images.close()
    reopened = ImageIndexRepository(db_path, key="")
    saved = DuplicateReviewRepository(reopened).scan_groups(result.scan_id)

    # Assert
    assert len(published) == len(saved) == 1
    assert {member.path for member in saved[0].members} == {str(paths[0]), str(paths[1])}
    assert saved[0].review.status == "kept_all"
    reopened.close()
    folders.close()


def test_scan_all_folders_includes_remaining_folder(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    paths = []
    for name in ("Originals", "Exports", "Archive"):
        folder = tmp_path / name
        folder.mkdir()
        record = folders.add(str(folder))
        path = folder / "photo.jpg"
        path.write_bytes(b"identical")
        images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=record.id)
        seed_content_hashes(images, [path])
        paths.append(str(path))
    service = DuplicateScanService(images, folders, DuplicateReviewRepository(images))

    # Act
    result = service.scan(folder_ids=[], likely=False)

    # Assert
    assert len(result.groups) == 1
    assert {member.path for member in result.groups[0].members} == set(paths)
    images.close()
    folders.close()


def test_scan_set_filter_limits_scope_to_set_members_in_selected_folders(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    records = []
    paths: list[Path] = []
    for name in ("Originals", "Exports"):
        folder = tmp_path / name
        folder.mkdir()
        record = folders.add(str(folder))
        records.append(record)
        for stem in ("a", "b", "c"):
            path = folder / f"{stem}.jpg"
            path.write_bytes(b"identical")
            images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=record.id)
            seed_content_hashes(images, [path])
            paths.append(path)
    first = images.create_image_set("First")
    second = images.create_image_set("Second")
    images.add_images_to_set(first, [str(paths[0]), str(paths[3])])
    images.add_images_to_set(second, [str(paths[1])])
    service = DuplicateScanService(images, folders, DuplicateReviewRepository(images))

    # Act
    result = service.scan(folder_ids=[records[0].id], set_ids=[first, second], likely=False)

    # Assert
    assert len(result.groups) == 1
    assert {member.path for member in result.groups[0].members} == {str(paths[0]), str(paths[1])}
    assert json.loads(result.scope_key)["sets"] == sorted([first, second])
    images.close()
    folders.close()


def test_scan_unknown_set_raises_value_error(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folders.add(str(tmp_path))
    service = DuplicateScanService(images, folders, DuplicateReviewRepository(images))

    # Act / Assert
    with pytest.raises(ValueError, match="unknown image set"):
        service.scan(set_ids=[999], likely=False)
    images.close()
    folders.close()


def test_suggest_reference_prefers_resolution_then_name_without_copy_marker(tmp_path: Path) -> None:
    # Arrange
    def png(name: str, size: int) -> str:
        path = tmp_path / name
        Image.new("RGB", (size, size), "white").save(path)
        return str(path)

    small_original = png("photo.png", 10)
    large_copy = png("photo - Copy.png", 20)
    numbered = png("shot (1).png", 10)
    copied = png("shot - Kopie.png", 10)
    plain = png("shot.png", 10)

    # Act
    by_resolution = duplicate_scan.suggest_reference([small_original, large_copy])
    by_name = duplicate_scan.suggest_reference([numbered, copied, plain])

    # Assert
    assert by_resolution == large_copy
    assert by_name == plain


def test_scan_preferred_folder_suggests_reference_without_overriding_review(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    paths: list[Path] = []
    for name in ("Exports", "Originals"):
        folder = tmp_path / name
        folder.mkdir()
        record = folders.add(str(folder))
        path = folder / "photo.jpg"
        path.write_bytes(b"identical")
        images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=record.id)
        seed_content_hashes(images, [path])
        paths.append(path)
    reviews = DuplicateReviewRepository(images)
    service = DuplicateScanService(images, folders, reviews)

    # Act
    first = service.scan(likely=False, preferred_folder=str(paths[1].parent))
    reviews.pin_reference(first.groups[0].review.key, str(paths[0]))
    second = service.scan(likely=False, preferred_folder=str(paths[1].parent))

    # Assert
    assert first.groups[0].review.reference == str(paths[1])
    assert set(first.groups[0].review.choices.values()) == {"undecided"}
    assert second.groups[0].review.reference == str(paths[0])
    folders.close()
    images.close()


def test_scan_cancellation_persists_completed_groups_and_canceled_state(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    record = folders.add(str(tmp_path))
    for name in ("one.jpg", "two.jpg"):
        path = tmp_path / name
        path.write_bytes(b"same")
        images.upsert_image(str(path), path.name, 0, 4, {}, "", folder_id=record.id)
        seed_content_hashes(images, [path])
    reviews = DuplicateReviewRepository(images)
    groups: list[SavedReviewGroup] = []

    # Act
    result = DuplicateScanService(images, folders, reviews).scan(
        likely=False, on_group=groups.append, cancel_check=lambda: bool(groups),
    )

    # Assert
    assert result.canceled
    assert len(result.groups) == 1
    assert reviews.latest_scan(result.scope_key) == (result.scan_id, "canceled")
    images.close()
    folders.close()


def test_scan_perceptual_cache_reuses_unchanged_files_and_invalidates_rewrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    paths = [tmp_path / "first.jpg", tmp_path / "second.jpg"]
    for path in paths:
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
    calls: list[Path] = []

    def fake_hash(path: Path, **_kwargs: object) -> PerceptualHash:
        calls.append(path)
        return PerceptualHash(0, FileIdentity.from_stat(path.stat()))

    monkeypatch.setattr(duplicate_scan, "perceptual_hash", fake_hash)
    service = DuplicateScanService(images, folders, DuplicateReviewRepository(images))
    service.scan(exact=False)
    assert len(calls) == 2
    original = paths[1].stat()
    # A rewrite announces itself through the stat identity; content hidden
    # behind a restored mtime is intentionally trusted until apply re-reads.
    paths[1].write_bytes(b"other")
    os.utime(paths[1], ns=(original.st_atime_ns, original.st_mtime_ns + 1_000_000_000))
    seed_content_hashes(images, [paths[1]])
    calls.clear()

    # Act
    service.scan(exact=False)

    # Assert
    assert calls == [paths[1]]
    images.close()
    folders.close()


def test_reload_changed_review_marks_group_stale_after_restart(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    paths = [tmp_path / "first.jpg", tmp_path / "second.jpg"]
    for path in paths:
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
    reviews = DuplicateReviewRepository(images)
    service = DuplicateScanService(images, folders, reviews)
    result = service.scan(likely=False)
    reviews.keep_all(result.groups[0].review.key)
    images.close()
    folders.close()
    paths[1].write_bytes(b"other")

    # Act
    reopened = ImageIndexRepository(db_path, key="")
    reopened_folders = IndexedFolderRepository(db_path, key="")
    loaded = DuplicateScanService(
        reopened, reopened_folders, DuplicateReviewRepository(reopened),
    ).reload(result.scan_id)

    # Assert
    assert len(loaded.groups) == 1
    assert loaded.groups[0].stale
    assert loaded.groups[0].review.status == "kept_all"
    assert [issue.path for issue in loaded.issues] == [paths[1]]
    reopened.close()
    reopened_folders.close()


def test_reload_removed_index_row_marks_review_stale(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name in ("first.jpg", "second.jpg"):
        path = tmp_path / name
        path.write_bytes(b"image")
        images.upsert_image(str(path), name, 0, 5, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
    service = DuplicateScanService(images, folders, DuplicateReviewRepository(images))
    result = service.scan(likely=False)
    images.clear_all_rows()

    # Act
    loaded = service.reload(result.scan_id)

    # Assert
    assert loaded.groups[0].stale
    assert len(loaded.issues) == 2
    assert all("no longer indexed" in issue.message for issue in loaded.issues)
    folders.close()
    images.close()


def _gradient(size: tuple[int, int], *, flipped: bool = False) -> Image.Image:
    image = Image.linear_gradient("L").resize(size).convert("RGB")
    return image.transpose(Image.Transpose.FLIP_TOP_BOTTOM) if flipped else image


def test_scan_perceptual_hash_uses_cached_preview_only_while_indexed_stamp_matches(
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    cache_dir = tmp_path / "cache"
    preview_dir(cache_dir).mkdir(parents=True)
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    root = tmp_path / "photos"
    root.mkdir()
    folder = folders.add(str(root))
    current, outdated = root / "current.png", root / "outdated.png"
    for path in (current, outdated):
        _gradient((320, 240)).save(path)
    current_info = current.stat()
    images.upsert_image(str(current), current.name, current_info.st_mtime, current_info.st_size, {}, "",
                        folder_id=folder.id)
    images.upsert_image(str(outdated), outdated.name, 1.0, outdated.stat().st_size, {}, "", folder_id=folder.id)
    seed_content_hashes(images, [current, outdated])
    for path, mtime in ((current, current_info.st_mtime), (outdated, 1.0)):
        name = preview_cache_name_from_stamp(str(path), mtime, path.stat().st_size)
        _gradient((512, 384), flipped=True).save(preview_dir(cache_dir) / name, "JPEG", quality=95)
    reviews = DuplicateReviewRepository(images)
    service = DuplicateScanService(
        images, folders, reviews, preview_reader=CachedPreviewReader(cache_dir, ""),
    )

    # Act
    result = service.scan(exact=False)

    # Assert
    def saved(path: Path) -> int | None:
        return reviews.get_perceptual_hash(
            str(path), fingerprint_file(path)[1], PERCEPTUAL_HASH_VERSION,
        )

    original = perceptual_hash(outdated).value
    assert saved(outdated) is None
    assert saved(current) is not None and saved(current) != original
    assert [issue.path for issue in result.issues] == [outdated]
    images.close()
    folders.close()


@pytest.mark.parametrize("preview_state", ["present", "missing", "corrupt"])
def test_likely_scan_prefers_preview_then_thumbnail_without_decoding_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preview_state: str,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"original must not be decoded")
    info = path.stat()
    images.upsert_image(str(path), path.name, info.st_mtime, info.st_size, {}, "", folder_id=folder.id)
    seed_content_hashes(images, [path])
    cache_dir = tmp_path / "cache"
    preview_dir(cache_dir).mkdir(parents=True)
    preview_path = preview_dir(cache_dir) / preview_cache_name_from_stamp(
        str(path), info.st_mtime, info.st_size,
    )
    if preview_state == "present":
        _gradient((256, 192)).save(preview_path, "PNG")
    elif preview_state == "corrupt":
        preview_path.write_bytes(b"corrupt preview")
    _gradient((16, 16), flipped=True).save(
        cache_dir / thumb_cache_name_from_stamp(str(path), info.st_mtime, info.st_size),
    )
    expected_image = _gradient((256, 192)) if preview_state == "present" else _gradient((16, 16), flipped=True)
    with expected_image:
        expected = perceptual_hash_image(expected_image)
    real_open = Image.open

    def cached_only_open(fp: object, *args: object, **kwargs: object) -> Image.Image:
        assert fp != path and fp != str(path), "Original image was decoded"
        return real_open(fp, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Image, "open", cached_only_open)
    reviews = DuplicateReviewRepository(images)
    service = DuplicateScanService(
        images, folders, reviews, preview_reader=CachedPreviewReader(cache_dir, ""),
    )

    # Act
    result = service.scan(exact=False)

    # Assert
    assert not result.issues
    assert reviews.get_perceptual_hash(
        str(path), hashlib.sha256(b"original must not be decoded").hexdigest(),
        PERCEPTUAL_HASH_VERSION,
    ) == expected
    folders.close()
    images.close()


def test_exact_scan_missing_fingerprints_reports_skips_without_reading_or_writing_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name in ("first.jpg", "second.jpg"):
        path = tmp_path / name
        path.write_bytes(b"identical")
        images.upsert_image(str(path), name, 0, 9, {}, "", folder_id=folder.id)

    def reject_read(*args: object, **kwargs: object) -> None:
        pytest.fail("Duplicate scan read an original")

    monkeypatch.setattr(Path, "open", reject_read)
    reviews = DuplicateReviewRepository(images)

    # Act
    result = DuplicateScanService(images, folders, reviews).scan(likely=False)

    # Assert
    assert not result.groups and not result.canceled
    assert len(result.issues) == 1 and "2 file(s) skipped" in result.issues[0].message
    assert reviews.scan_metadata(result.scan_id)["unhashed_files"] == 2
    assert not images.get_content_hashes([str(tmp_path / name) for name in ("first.jpg", "second.jpg")])
    folders.close()
    images.close()


def test_scan_perceptual_hash_miss_never_fingerprints_originals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    paths = [tmp_path / "first.jpg", tmp_path / "second.jpg"]
    for path in paths:
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
    reads: list[Path] = []

    def counting_fingerprint(path: Path, **kwargs: object) -> tuple[FileIdentity, str]:
        reads.append(path)
        return fingerprint_file(path, **kwargs)  # type: ignore[arg-type]

    def distinct_hash(path: Path, **_kwargs: object) -> PerceptualHash:
        value = 0 if path == paths[0] else (1 << 63) - 1
        return PerceptualHash(value, FileIdentity.from_stat(path.stat()))

    monkeypatch.setattr(duplicate_scan, "fingerprint_file", counting_fingerprint)
    monkeypatch.setattr(duplicate_scan, "perceptual_hash", distinct_hash)
    service = DuplicateScanService(images, folders, DuplicateReviewRepository(images))

    # Act
    result = service.scan(exact=False)

    # Assert
    assert not reads
    assert not result.issues
    images.close()
    folders.close()


def test_scan_perceptual_hash_file_changed_during_hash_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"image")
    images.upsert_image(str(path), path.name, 0, 5, {}, "", folder_id=folder.id)
    seed_content_hashes(images, [path])
    reviews = DuplicateReviewRepository(images)

    def rewriting_hash(target: Path, **_kwargs: object) -> PerceptualHash:
        identity = FileIdentity.from_stat(target.stat())
        target.write_bytes(b"rewritten image")
        return PerceptualHash(0, identity)

    monkeypatch.setattr(duplicate_scan, "perceptual_hash", rewriting_hash)
    service = DuplicateScanService(images, folders, reviews)

    # Act
    result = service.scan(exact=False)

    # Assert
    assert ["changed while computing" in issue.message for issue in result.issues] == [True]
    assert reviews.get_perceptual_hash(
        str(path), fingerprint_file(path)[1], PERCEPTUAL_HASH_VERSION,
    ) is None
    images.close()
    folders.close()


def test_scan_likely_missing_derivative_is_reported_without_failing_scan(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    broken, good = tmp_path / "broken.jpg", tmp_path / "good.png"
    broken.write_bytes(b"not an image")
    _gradient((64, 48)).save(good)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    for path in (broken, good):
        info = path.stat()
        images.upsert_image(str(path), path.name, info.st_mtime, info.st_size, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
    info = good.stat()
    _gradient((64, 48)).save(cache_dir / thumb_cache_name_from_stamp(
        str(good), info.st_mtime, info.st_size,
    ))
    service = DuplicateScanService(
        images, folders, DuplicateReviewRepository(images),
        preview_reader=CachedPreviewReader(cache_dir, ""),
    )

    # Act
    result = service.scan(exact=False)

    # Assert
    assert not result.canceled
    assert [issue.path for issue in result.issues] == [broken]
    assert "No cached preview or thumbnail" in result.issues[0].message
    images.close()
    folders.close()


def test_exact_scan_uses_stored_hashes_and_skips_changed_files(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    first, second = tmp_path / "first.jpg", tmp_path / "second.jpg"
    for path in (first, second):
        path.write_bytes(b"identical")
        images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
    identity = FileIdentity.from_stat(first.lstat())
    service = DuplicateScanService(images, folders, DuplicateReviewRepository(images))

    # Act
    initial = service.scan(folder_ids=[], likely=False)
    stored = images.get_content_hashes([str(first), str(second)])
    # A stored digest with a matching identity is trusted without re-reading:
    # corrupting it makes the byte-identical pair invisible to the next scan.
    images.set_content_hashes([(str(first), "0" * 64, identity.size, identity.mtime_ns)])
    trusted = service.scan(folder_ids=[], likely=False)
    # Touching the file invalidates the stored identity without re-hashing.
    changed_ns = identity.mtime_ns + 1_000_000_000
    os.utime(first, ns=(changed_ns, changed_ns))
    changed = service.scan(folder_ids=[], likely=False)

    # Assert
    expected = hashlib.sha256(b"identical").hexdigest()
    assert len(initial.groups) == 1
    assert stored[str(first)] == (expected, identity.size, identity.mtime_ns)
    assert stored[str(second)][0] == expected
    assert trusted.groups == ()
    assert not changed.groups
    assert len(changed.issues) == 1 and "1 file(s) skipped" in changed.issues[0].message
    assert images.get_content_hashes([str(first)])[str(first)] == (
        "0" * 64, identity.size, identity.mtime_ns,
    )
    images.close()
    folders.close()


def test_likely_scan_trusts_stored_content_hash_for_cache_and_publish(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    paths = []
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    for name in ("one.jpg", "two.jpg"):
        path = tmp_path / name
        Image.new("RGB", (32, 32), "red").save(path, "JPEG")
        info = path.stat()
        images.upsert_image(str(path), name, info.st_mtime, info.st_size, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
        Image.new("RGB", (32, 32), "red").save(
            cache_dir / thumb_cache_name_from_stamp(str(path), info.st_mtime, info.st_size),
        )
        paths.append(path)
    reviews = DuplicateReviewRepository(images)
    service = DuplicateScanService(
        images, folders, reviews, preview_reader=CachedPreviewReader(cache_dir, ""),
    )

    # Act
    first = service.scan(exact=False, likely=True)
    stored = images.get_content_hashes([str(path) for path in paths])
    sentinel = "e" * 64
    identity = FileIdentity.from_stat(paths[0].lstat())
    images.set_content_hashes([(str(paths[0]), sentinel, identity.size, identity.mtime_ns)])
    second = service.scan(exact=False, likely=True)

    # Assert — the rescan trusted the sentinel digest without reading the file:
    # the perceptual cache is re-keyed under it and the published member records it.
    expected = hashlib.sha256(paths[0].read_bytes()).hexdigest()
    assert len(first.groups) == 1 and len(second.groups) == 1
    assert stored[str(paths[0])][0] == expected
    assert reviews.get_perceptual_hash(str(paths[0]), sentinel, PERCEPTUAL_HASH_VERSION) is not None
    members = {member.path: member.content_sha256 for member in second.groups[0].members}
    assert members[str(paths[0])] == sentinel
    assert members[str(paths[1])] == hashlib.sha256(paths[1].read_bytes()).hexdigest()
    images.close()
    folders.close()


def test_reload_trusts_stored_content_hash_and_stays_stale_after_identity_change(
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    first, second = tmp_path / "first.jpg", tmp_path / "second.jpg"
    for path in (first, second):
        path.write_bytes(b"identical")
        images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
    service = DuplicateScanService(images, folders, DuplicateReviewRepository(images))
    result = service.scan(folder_ids=[], likely=False)

    # Act
    baseline = service.reload(result.scan_id)
    sentinel = "d" * 64
    identity = FileIdentity.from_stat(first.lstat())
    images.set_content_hashes([(str(first), sentinel, identity.size, identity.mtime_ns)])
    trusted = service.reload(result.scan_id)
    bumped = identity.mtime_ns + 1_000_000_000
    os.utime(first, ns=(bumped, bumped))
    changed = service.reload(result.scan_id)

    # Assert
    assert [group.stale for group in baseline.groups] == [False]
    assert [group.stale for group in trusted.groups] == [True]
    assert [group.stale for group in changed.groups] == [True]
    assert "No current fingerprint" in changed.issues[0].message
    assert images.get_content_hashes([str(first)])[str(first)] == (
        sentinel, identity.size, identity.mtime_ns,
    )
    images.close()
    folders.close()
