from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from PIL import Image

from exif_turbo.data.duplicate_review_repository import DuplicateReviewRepository, SavedReviewGroup
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.indexing.duplicate_scan import DuplicateScanService
from exif_turbo.indexing import duplicate_scan
from exif_turbo.indexing.exact_duplicates import FileIdentity
from exif_turbo.indexing.perceptual_hash import PerceptualHash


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
    calls: list[Path] = []

    def fake_hash(path: Path) -> PerceptualHash:
        calls.append(path)
        return PerceptualHash(0, FileIdentity.from_stat(path.stat()))

    monkeypatch.setattr(duplicate_scan, "perceptual_hash", fake_hash)
    service = DuplicateScanService(images, folders, DuplicateReviewRepository(images))
    service.scan(exact=False)
    assert len(calls) == 2
    original = paths[1].stat()
    paths[1].write_bytes(b"other")
    os.utime(paths[1], ns=(original.st_atime_ns, original.st_mtime_ns))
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
