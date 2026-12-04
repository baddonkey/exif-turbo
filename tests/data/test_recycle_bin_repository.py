from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.recycle_bin_repository import RecycleBinRepository


def _record_image(images: ImageIndexRepository, path: Path) -> None:
    images.upsert_image(str(path), path.name, 0.0, 5, {}, "")


def test_create_entry_persists_retention_and_membership(
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    path = tmp_path / "photo.jpg"
    images = ImageIndexRepository(db_path, key="")
    _record_image(images, path)
    set_id = images.create_image_set("Family")
    images.add_images_to_set(set_id, [str(path)])
    bin_repo = RecycleBinRepository(images)
    removed = datetime(2026, 1, 1, tzinfo=timezone.utc)

    # Act
    entry = bin_repo.create_entry(
        path, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=removed, retention=timedelta(days=30),
    )
    images.close()
    reopened = ImageIndexRepository(db_path, key="")
    try:
        restored_repo = RecycleBinRepository(reopened)
        persisted = restored_repo.get_entry(entry.id)

        # Assert
        assert persisted.expires_at == "2026-01-31T00:00:00.000000+00:00"
        assert persisted.state == "staging"
        assert restored_repo.surviving_set_ids(entry.id) == (set_id,)
    finally:
        reopened.close()


def test_create_entry_protected_database_keeps_recovery_metadata_encrypted(
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    password = "test password 123"
    path = tmp_path / "private-photo.jpg"
    images = ImageIndexRepository(db_path, key=password)
    _record_image(images, path)
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        path, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    images.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    images.close()

    # Act
    reopened = ImageIndexRepository(db_path, key=password)
    saved = RecycleBinRepository(reopened).get_entry(entry.id)

    # Assert
    assert saved.original_path == str(path)
    assert b"private-photo.jpg" not in db_path.read_bytes()
    reopened.close()


def test_surviving_sets_deleted_and_recreated_set_is_not_restored(
    tmp_path: Path,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    path = tmp_path / "photo.jpg"
    _record_image(images, path)
    set_id = images.create_image_set("Family")
    images.add_images_to_set(set_id, [str(path)])
    bin_repo = RecycleBinRepository(images)
    entry = bin_repo.create_entry(
        path, batch_id="batch", source="duplicates", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )

    # Act
    images.delete_image_set(set_id)
    replacement_id = images.create_image_set("Family")

    # Assert
    assert replacement_id == set_id
    assert bin_repo.surviving_set_ids(entry.id) == ()
    images.close()


def test_mark_prepared_missing_sidecar_hash_keeps_staging(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    path = tmp_path / "photo.jpg"
    _record_image(images, path)
    bin_repo = RecycleBinRepository(images)
    entry = bin_repo.create_entry(
        path, batch_id="batch", source="marked", image_size=5,
        sidecar_size=3, removed_at=datetime.now(timezone.utc), retention=None,
    )

    # Act
    with pytest.raises(ValueError, match="Sidecar digest"):
        bin_repo.mark_prepared(entry.id, "a" * 64, None)

    # Assert
    assert bin_repo.get_entry(entry.id).state == "staging"
    images.close()


def test_transition_stale_state_preserves_entry(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    path = tmp_path / "photo.jpg"
    _record_image(images, path)
    bin_repo = RecycleBinRepository(images)
    entry = bin_repo.create_entry(
        path, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    bin_repo.mark_prepared(entry.id, "a" * 64, None)

    # Act
    with pytest.raises(ValueError, match="not in the binned state"):
        bin_repo.transition(entry.id, "binned", "purging")

    # Assert
    assert bin_repo.get_entry(entry.id).state == "prepared"
    images.close()


def test_finish_move_then_restore_memberships_only_surviving_sets(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    original = tmp_path / "photo.jpg"
    restored = tmp_path / "renamed.jpg"
    _record_image(images, original)
    survivor = images.create_image_set("Survivor")
    deleted = images.create_image_set("Deleted")
    images.add_images_to_set(survivor, [str(original)])
    images.add_images_to_set(deleted, [str(original)])
    bin_repo = RecycleBinRepository(images)
    entry = bin_repo.create_entry(
        original, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    bin_repo.mark_prepared(entry.id, "a" * 64, None)

    # Act
    bin_repo.finish_move(entry.id)
    images.delete_image_set(deleted)
    replacement = images.create_image_set("Replacement")
    _record_image(images, restored)
    bin_repo.transition(entry.id, "binned", "restoring", destination=restored)
    bin_repo.mark_restored_indexed(entry.id, restored)

    # Assert
    assert replacement == deleted
    assert images.image_set_contains_path(survivor, str(restored))
    assert not images.image_set_contains_path(replacement, str(restored))
    assert bin_repo.get_entry(entry.id).state == "restored_cleanup"
    assert images.get_indexed_image_path(1) != str(original)
    images.close()


def test_finish_move_snapshots_latest_set_membership(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    original = tmp_path / "photo.jpg"
    _record_image(images, original)
    first = images.create_image_set("First")
    second = images.create_image_set("Second")
    images.add_images_to_set(first, [str(original)])
    bin_repo = RecycleBinRepository(images)
    entry = bin_repo.create_entry(
        original, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    bin_repo.mark_prepared(entry.id, "a" * 64, None)
    images.remove_images_from_set(first, [str(original)])
    images.add_images_to_set(second, [str(original)])

    # Act
    bin_repo.finish_move(entry.id)

    # Assert
    assert bin_repo.surviving_set_ids(entry.id) == (second,)
    images.close()


def test_list_expired_uses_fixed_expiry_and_excludes_manual_items(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    bin_repo = RecycleBinRepository(images)
    removed = datetime(2026, 1, 1, tzinfo=timezone.utc)
    entries = []
    for name, retention in (
        ("expired.jpg", timedelta(days=7)),
        ("later.jpg", timedelta(days=30)),
        ("manual.jpg", None),
    ):
        path = tmp_path / name
        _record_image(images, path)
        entry = bin_repo.create_entry(
            path, batch_id="batch", source="marked", image_size=5,
            sidecar_size=None, removed_at=removed, retention=retention,
        )
        bin_repo.mark_prepared(entry.id, "a" * 64, None)
        bin_repo.finish_move(entry.id, completed_at=removed)
        entries.append(entry)

    # Act
    expired = bin_repo.list_expired(removed + timedelta(days=7))

    # Assert
    assert [entry.id for entry in expired] == [entries[0].id]
    images.close()


def test_finish_move_delayed_completion_starts_retention_at_completion(
    tmp_path: Path,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    path = tmp_path / "photo.jpg"
    _record_image(images, path)
    bin_repo = RecycleBinRepository(images)
    requested = datetime(2026, 1, 1, tzinfo=timezone.utc)
    entry = bin_repo.create_entry(
        path, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=requested, retention=timedelta(days=7),
    )
    bin_repo.mark_prepared(entry.id, "a" * 64, None)

    # Act
    bin_repo.finish_move(entry.id, completed_at=requested + timedelta(days=2))

    # Assert
    completed = bin_repo.get_entry(entry.id)
    assert completed.removed_at == "2026-01-03T00:00:00.000000+00:00"
    assert completed.expires_at == "2026-01-10T00:00:00.000000+00:00"
    images.close()
