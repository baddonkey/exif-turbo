from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

from exif_turbo.data.duplicate_review_repository import DuplicateReviewRepository, ReviewFile
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.recycle_bin_repository import RecycleBinRepository
from exif_turbo.indexing.duplicate_apply import DuplicateApplyGroup, DuplicateApplyService
from exif_turbo.indexing.recycle_bin_storage import RecycleBinStorage
from exif_turbo.tagging.sidecar_repository import FilesystemSidecarRepository


def _review_file(path: Path) -> ReviewFile:
    sidecar = FilesystemSidecarRepository.sidecar_path(path)
    return ReviewFile(
        str(path), hashlib.sha256(path.read_bytes()).hexdigest(),
        hashlib.sha256(sidecar.read_bytes()).hexdigest() if sidecar.exists() else None,
    )


def _review(
    reviews: DuplicateReviewRepository, keeper: Path, target: Path,
) -> DuplicateApplyGroup:
    members = [_review_file(keeper), _review_file(target)]
    group = reviews.get_or_create("exact", members, str(keeper))
    reviews.set_choice(group.key, str(keeper), "keep")
    reviews.set_choice(group.key, str(target), "bin")
    return DuplicateApplyGroup(group.key, tuple(members))


def test_apply_reviewed_duplicate_moves_target_and_keeps_reference(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    group = _review(reviews, keeper, target)
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    # Act
    result = service.apply([group], retention=None)

    # Assert
    assert not result.failures
    assert [path for _, path in result.moved] == [str(target)]
    assert keeper.read_bytes() == b"image"
    assert not target.exists()
    assert repository.get_entry(result.moved[0][0]).state == "binned"
    images.close()


def test_apply_changed_sidecar_skips_entire_group(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    sidecar = FilesystemSidecarRepository.sidecar_path(target)
    sidecar.write_bytes(b"tags")
    reviews = DuplicateReviewRepository(images)
    group = _review(reviews, keeper, target)
    sidecar.write_bytes(b"new!")
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    # Act
    result = service.apply([group], retention=None)

    # Assert
    assert not result.moved
    assert "Sidecar changed" in result.failures[0].message
    assert keeper.exists() and target.exists()
    assert repository.list_entries() == []
    images.close()


def test_apply_changed_review_choices_rejects_confirmed_summary(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    original = _review(reviews, keeper, target)
    confirmed = DuplicateApplyGroup(
        original.key, original.members, tuple(sorted(reviews.get(original.key).choices.items()))
    )
    reviews.set_choice(original.key, str(target), "keep")
    reviews.set_choice(original.key, str(keeper), "bin")
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    # Act
    result = service.apply([confirmed], retention=None)

    # Assert
    assert not result.moved
    assert "changed since confirmation" in result.failures[0].message
    assert keeper.exists() and target.exists()
    assert not repository.list_entries()
    images.close()


def test_apply_overlapping_groups_rejects_keeper_target_conflict(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    first, second, third = (tmp_path / f"{name}.jpg" for name in ("first", "second", "third"))
    images = ImageIndexRepository(db_path, key="")
    for path in (first, second, third):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    groups = [_review(reviews, first, second), _review(reviews, third, first)]
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    # Act
    result = service.apply(groups, retention=None)

    # Assert
    assert not result.moved
    assert len(result.failures) == 2
    assert all(path.exists() for path in (first, second, third))
    assert repository.list_entries() == []
    images.close()


def test_retry_partial_duplicate_move_rechecks_keeper_and_finishes(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    sidecar = FilesystemSidecarRepository.sidecar_path(target)
    sidecar.write_bytes(b"tags")
    reviews = DuplicateReviewRepository(images)
    group = _review(reviews, keeper, target)
    target_review = next(member for member in group.members if member.path == str(target))
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        target, batch_id="batch", source="duplicates", image_size=5, sidecar_size=4,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=target_review.content_sha256,
        expected_sidecar_sha256=target_review.sidecar_sha256,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    sidecar.unlink()
    service = DuplicateApplyService(reviews, repository, storage)

    # Act
    result = service.retry(group, entry.id)

    # Assert
    assert result.moved == ((entry.id, str(target)),)
    assert not result.failures
    assert keeper.read_bytes() == b"image"
    assert not target.exists()
    assert storage.read_stored(storage.sidecar_path(entry)) == b"tags"
    images.close()


def test_retry_partial_duplicate_move_missing_keeper_preserves_target(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    group = _review(reviews, keeper, target)
    target_review = next(member for member in group.members if member.path == str(target))
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        target, batch_id="batch", source="duplicates", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=target_review.content_sha256,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    keeper.unlink()

    # Act
    result = DuplicateApplyService(reviews, repository, storage).retry(group, entry.id)

    # Assert
    assert not result.moved
    assert result.failures[0].entry_id == entry.id
    assert target.read_bytes() == b"image"
    assert repository.get_entry(entry.id).state == "prepared"
    images.close()
